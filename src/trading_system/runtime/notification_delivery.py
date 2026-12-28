"""Local, at-most-once notification outbox backed by the existing journal.

A committed transition is the complete intent. A claim without a verifiable
acknowledgement is ambiguous after restart and must never be sent again.
There is deliberately no network transport or destination in this module.
"""
from __future__ import annotations

from contextlib import closing
from functools import lru_cache
import sqlite3
from threading import Event, Lock, Thread

from ..core import canonical, check, decode, digest, instant
from .book import Book
from .lifecycle import TOPIC, describe

_ATTEMPT = "notice_attempt"
_RECEIPT = "notice_delivery"
_TERMINAL = ("accepted", "failed", "uncertain")
_IN_FLIGHT = set()
_LOCK = Lock()


def _message(topic, key, record):
    at, raw, version = record
    body = decode(raw)
    check(version == digest(canonical([topic, key, at, body])), "NOTICE_CHANGED")
    return body


@lru_cache(maxsize=8192)
def _transition(key, record):
    # Only immutable journal facts, keyed by all bytes and their digest. Never
    # cache the cutoff, attempts, in-flight state or current channel permission.
    event = _message(TOPIC, key, record)
    check(event.get("id") == key, "NOTICE_MISMATCH")
    safe = describe(event)
    return event, safe, instant(event["at"])


def _delivery(root, event, source, attempt, receipt):
    key = event["id"]
    if event["channel"] == "unavailable":
        return "unavailable", 0
    if attempt[0] is None:
        return ("uncertain" if receipt[0] else "queued"), 0
    try:
        claim = _message(_ATTEMPT, key, attempt)
        check(claim == dict(event=source[2], channel=event["channel"])
              and instant(attempt[0]) >= max(instant(source[0]), instant(event["at"])), "CLAIM")
        if receipt[0] is None:
            with _LOCK:
                return ("sending" if (root, key) in _IN_FLIGHT else "uncertain"), 1
        result = _message(_RECEIPT, key, receipt)
        check(result.get("attempt") == attempt[2] and result.get("status") in _TERMINAL
              and instant(receipt[0]) >= instant(attempt[0]), "ACK")
        return result["status"], 1
    except (ValueError, TypeError):
        return "uncertain", 1


def project(book, at, *, channel="unavailable", limit=20, bindings=None):
    """Read a single as-of snapshot. Never cause a send or infer handset delivery."""
    if book.mode != "local" or book.job:
        return None
    until = instant(at)
    cutoff = until.isoformat(timespec="microseconds")
    rows, counts = [], dict.fromkeys(("unavailable", "queued", "sending", *_TERMINAL), 0)
    from . import project_report
    root = book.root.resolve()
    records = book.conn.execute(
        """SELECT m.id,m.at,m.body,m.version,a.at,a.body,a.version,r.at,r.body,r.version
           FROM messages m
           LEFT JOIN messages a ON a.topic=? AND a.id=m.id AND a.at<=?
           LEFT JOIN messages r ON r.topic=? AND r.id=m.id AND r.at<=?
           WHERE m.topic=? AND m.at<=? ORDER BY m.at DESC, m.seq DESC""",
        (_ATTEMPT, cutoff, _RECEIPT, cutoff, TOPIC, cutoff),
    )
    for record in records:
        key, source = record[0], record[1:4]
        try:
            event, safe, occurred = _transition(key, source)
            if occurred > until:
                continue
            state, attempts = _delivery(root, event, source, record[4:7], record[7:])
        except (ValueError, TypeError):
            continue
        counts[state] += 1
        if len(rows) < limit:
            rows.append(dict(
                id=key, at=event["at"], kind=event["kind"], label=safe["label"],
                state=event["state"], reason=safe["reason"], channel=event["channel"],
                delivery=state, attempts=attempts,
            ))
            report = project_report.read(book, key, at)
            if report:
                delivered = "unavailable"
                if report["binding"]:
                    from .project_delivery import status

                    delivered = status(book, report, at)
                    if delivered == "queued" and bindings is not None and (
                        bindings.get(report["sender"]) != report["binding"]
                    ):
                        delivered = "blocked"
                rows[-1]["project_report"] = dict(
                    id=key, version=report["version"], title=report["title"],
                    public_summary=report["public_summary"],
                    summary=report["summary"], detail=report["detail"], delivery=delivered,
                )
    return dict(channel=channel, total=sum(counts.values()), counts=counts, rows=rows)


def _send(book, sender, clock, key, source):
    at = clock()
    if instant(source[0]) > instant(at):
        return
    try:
        event, safe, occurred = _transition(key, source)
    except (TypeError, ValueError):
        return
    # Never convert old, disabled intents into a backlog on a different channel.
    if occurred > instant(at) or event["channel"] != "test" or sender.channel != "test":
        return
    claim = dict(event=source[2], channel="test")

    def reserve():
        nonlocal version
        current = book.conn.execute(
            "SELECT at,body,version FROM messages WHERE topic=? AND id=?", (TOPIC, key)
        ).fetchone()
        check(current == source and not book.read(_RECEIPT, key), "NOTICE_CHANGED")
        version = book.send(_ATTEMPT, key, claim)

    version = None
    try:
        if not book.once(_ATTEMPT + "/" + key, at, reserve):
            return
    except ValueError:
        # Another worker may have reserved this event at a different time.
        return
    active = (book.root.resolve(), key)
    with _LOCK:
        _IN_FLIGHT.add(active)
    try:
        # The adapter receives no packet, source data, symbol or private path.
        # Its latency and all external side effects are outside SQLite transactions.
        try:
            response = sender.send(safe["text"], idempotency_key=key)
        except Exception:
            response = None
        status = "accepted" if response is True else "failed" if response is False else "uncertain"
        finished = clock()
        if instant(finished) < instant(at):
            return  # The claim remains ambiguous. Never backdate the response.
        receipt = dict(attempt=version, status=status)
        book.once(_RECEIPT + "/" + key, finished, lambda: book.send(_RECEIPT, key, receipt))
    finally:
        with _LOCK:
            _IN_FLIGHT.discard(active)


class _Dispatcher:
    def __init__(self):
        self.signal = Event()
        self.stopping = Event()
        self.cancelled = Event()
        self.thread = None

    def wake(self):
        if self.thread:
            self.signal.set()

    def close(self):
        if self.thread and not self.stopping.is_set():
            self.stopping.set()
            self.signal.set()
            self.thread.join(timeout=0.15)
            # A slow adapter can finish its existing claim. Leave anything
            # else queued for a new, explicitly configured session.
            self.cancelled.set()

    def work(self, root, sender, clock, project_bridge):
        while True:
            self.signal.wait()
            self.signal.clear()
            last = self.stopping.is_set()
            try:
                with closing(Book(root, "local")) as book:
                    book.conn.execute("PRAGMA busy_timeout=100")
                    if sender is not None:
                        self.drain(book, sender, clock)
                    if project_bridge is not None:
                        from . import project_delivery

                        project_delivery.drain(book, project_bridge, clock, self.cancelled)
            except (OSError, sqlite3.Error, TypeError, ValueError, RuntimeError):
                # Unclaimed items are recoverable at the next wake or restart.
                # A failed ack leaves a claim and is never retried automatically.
                pass
            if last or self.cancelled.is_set():
                return

    def drain(self, book, sender, clock):
        cursor = 0
        while True:
            # Fetch a small batch and release its read cursor before calling out.
            candidates = book.conn.execute(
                """SELECT m.seq,m.id,m.at,m.body,m.version FROM messages m
                   WHERE m.topic=? AND m.seq>? AND m.at<=?
                   AND NOT EXISTS(SELECT 1 FROM messages WHERE topic=? AND id=m.id)
                   AND NOT EXISTS(SELECT 1 FROM messages WHERE topic=? AND id=m.id)
                   ORDER BY m.seq LIMIT 32""",
                (TOPIC, cursor, instant(clock()).isoformat(timespec="microseconds"),
                 _ATTEMPT, _RECEIPT),
            ).fetchall()
            if not candidates:
                return
            for cursor, key, *source in candidates:
                if self.cancelled.is_set():
                    return
                _send(book, sender, clock, key, tuple(source))


def start(book, sender=None, *, clock=None, project_bridge=None):
    """Wake once for recovery, then only on producer commits. No polling."""
    dispatcher = _Dispatcher()
    if book.mode != "local":
        return dispatcher
    if getattr(sender, "channel", None) != "test":
        sender = None
    if sender is None and project_bridge is None:
        return dispatcher
    if clock is None:
        from .workspace import stamp
        clock = stamp
    try:
        dispatcher.signal.set()
        thread = Thread(
            name="notice-delivery", target=dispatcher.work, daemon=True,
            args=(book.root.resolve(), sender, clock, project_bridge),
        )
        thread.start()
        dispatcher.thread = thread
    except (OSError, RuntimeError):
        pass
    return dispatcher
