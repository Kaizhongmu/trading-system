"""Outbox for one public lifecycle brief per transition. Fixture transports only."""
from __future__ import annotations

from copy import deepcopy
import re
import sqlite3
from threading import Lock

from ..core import canonical, check, decode, digest, instant
from . import project_report
from .lifecycle import AGENTS, TOPIC

_ATTEMPT, _ACK = "project_attempt", "project_receipt"
_ACTIVE, _LOCK = set(), Lock()
_PUBLIC = {"id", "version", "binding", "sender", "title", "public_summary"}


def _hash(value):
    return digest(canonical(value))


def _token(value):
    return type(value) is str and bool(re.fullmatch("[0-9a-f]{64}", value))


def _route(route, role):
    """Pin startup, approved workspace/channel and one distinct application per role."""
    try:
        if type(route) is not tuple or len(route) != 2:
            return None
        bridge, instance = route
        if (not re.fullmatch("[0-9a-f]{32}", instance) or bridge.channel != "test"
                or not callable(bridge.send)):
            return None
        target, approved = bridge.target, bridge.approved
        if type(target) is not dict or type(approved) is not dict or target is approved:
            return None
        target, approved = deepcopy(target), deepcopy(approved)
        fields = {"workspace", "conversation", "revision"}
        if (set(target) != fields | {"kind", "name", "verified", "bots"} or approved != target
                or target["kind"] != "public_channel" or target["name"] != "general"
                or target["verified"] is not True or approved["verified"] is not True
                or not all(_token(target[k]) for k in fields)):
            return None
        bots = target["bots"]
        if type(bots) is not dict or role not in bots or not bots.keys() <= AGENTS.keys():
            return None
        used = set()
        for pair in bots.values():
            if type(pair) is not dict or set(pair) != {"app", "bot"}:
                return None
            for key in pair.values():
                if not _token(key) or key in used:
                    return None
                used.add(key)
        pin = _hash(["project-general/test/1", instance, target, role])
        return dict(binding=pin, role=role, **bots[role])
    except Exception:
        return None


def binding(route, role):
    sender = _route(route, role)
    return sender["binding"] if sender else None


def _record(book, topic, key, at):
    row = book.conn.execute(
        "SELECT at,body,version FROM messages WHERE topic=? AND id=? AND at<=?",
        (topic, key, instant(at).isoformat(timespec="microseconds")),
    ).fetchone()
    if row:
        stamp, raw, version = row
        body = decode(raw)
        check(version == _hash([topic, key, stamp, body]), "PROJECT_RECORD")
        return stamp, body, version


def _public(book, key, at):
    report = project_report.read(book, key, at, public=True)
    if (type(report) is not dict or set(report) != _PUBLIC or report["id"] != key
            or not all(_token(report[k]) for k in ("id", "version", "binding"))
            or not all(type(report[k]) is str and report[k].strip() for k in ("title", "public_summary"))):
        return None
    source = _record(book, TOPIC, key, at)
    notice = _record(book, project_report.REPORT, key, at)
    if not source or not notice:
        return None
    event = source[1]
    if (event["id"] != key or instant(event["at"]) > instant(at)
            or notice[1]["event"] != source[2]):
        return None
    # Even an approved field name cannot carry free text from a private report.
    safe = dict(project_report.public_fields(event), id=key,
                version=notice[1]["version"], binding=notice[1]["binding"])
    return safe if safe == report else None


def _packet(report):
    text = report["title"] + "\n" + report["public_summary"]
    claim = dict(version=report["version"], binding=report["binding"], role=report["sender"],
                 content=_hash(text))
    return text, claim


def status(book, report, at):
    """Revalidate only the public projection. No adapter invocation from a read."""
    if book.mode != "local" or book.job or type(report) is not dict or report.get("binding") is None:
        return "unavailable"
    try:
        key = report["id"]
        attempt = _record(book, _ATTEMPT, key, at)
        public = _public(book, key, attempt[0] if attempt else at)
        if not public or any(public[k] != report.get(k) for k in _PUBLIC):
            return "blocked"
        receipt = _record(book, _ACK, key, at)
        if not attempt:
            return "blocked" if receipt else "queued"
        if attempt[1] != _packet(public)[1]:
            return "blocked"
        if not receipt:
            with _LOCK:
                return "sending" if (book.root.resolve(), key) in _ACTIVE else "uncertain"
        stamp, ack, _ = receipt
        check(instant(stamp) >= instant(attempt[0]) and ack.get("attempt") == attempt[2]
              and ack.get("state") in ("failed", "uncertain", "blocked", "accepted"), "PROJECT_ACK")
        return ack["state"]
    except (ValueError, KeyError, TypeError, sqlite3.Error):
        return "blocked"


def _send(book, route, report, clock, cancelled, verified_at):
    key = report["id"]
    at = clock()
    if instant(at) < instant(verified_at):
        return  # Do not consume the only claim while the clock has moved backwards.
    text, claim = _packet(report)

    def reserve():
        nonlocal attempt
        check(not book.read(_ACK, key), "PROJECT_ALREADY_ACKED")
        attempt = book.send(_ATTEMPT, key, claim)

    attempt = None
    if not book.once(_ATTEMPT + "/" + key, at, reserve):
        return
    active = book.root.resolve(), key
    with _LOCK:
        _ACTIVE.add(active)
    try:
        state = "blocked"
        # Never hold a write lock across a call. Recheck the transition,
        # current application identity and approved channel after reservation.
        current = _public(book, key, clock())
        sender = _route(route, report["sender"])
        if current == report and sender and sender["binding"] == report["binding"] and not cancelled.is_set():
            expected = dict(sender, version=report["version"], idempotency_key=key)
            try:
                response = route[0].send(text, **expected)
            except Exception:
                response = None
            state = "failed" if response is False else "uncertain"
            if (type(response) is dict and response == expected
                    and _route(route, report["sender"]) == sender):
                state = "accepted"
        finished = clock()
        if instant(finished) >= instant(at):
            ack = dict(attempt=attempt, state=state)
            book.once(_ACK + "/" + key, finished, lambda: book.send(_ACK, key, ack))
    finally:
        with _LOCK:
            _ACTIVE.discard(active)


def drain(book, route, clock, cancelled):
    """Only handle committed, unattempted notices bound to this startup."""
    if book.mode != "local" or book.conn.in_transaction or cancelled.is_set() or not route:
        return
    rows = book.conn.execute(
        """SELECT m.id FROM messages m WHERE m.topic='project_notice' AND m.at<=?
           AND NOT EXISTS(SELECT 1 FROM messages WHERE topic=? AND id=m.id)
           AND NOT EXISTS(SELECT 1 FROM messages WHERE topic=? AND id=m.id)
           ORDER BY m.seq""",
        (instant(clock()).isoformat(timespec="microseconds"), _ATTEMPT, _ACK),
    ).fetchall()
    for (key,) in rows:
        if cancelled.is_set():
            return
        try:
            verified_at = clock()
            report = _public(book, key, verified_at)
            if report and report["binding"] == binding(route, report["sender"]):
                _send(book, route, report, clock, cancelled, verified_at)
        except (ValueError, TypeError, KeyError, OSError, sqlite3.Error):
            # A lost ack leaves the prior claim intact. Never retry automatically.
            continue
