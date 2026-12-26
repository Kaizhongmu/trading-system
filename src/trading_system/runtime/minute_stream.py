"""Tail a single approved, append-only local export. Never replay a past minute."""
from __future__ import annotations

from contextlib import ExitStack
from datetime import timedelta
import os
from pathlib import Path
import sqlite3
import stat
from uuid import uuid4

from .. import minute_intake as intake
from ..core import ET, canonical, check, decode, digest, instant
from ..health import Guard
from ..market_feed import LIMIT, _directory, _read, _save
from ..shadow_exchange import private_dir
from ..slots import MINUTE, latency_status
from . import minute_bridge as bridge
from .book import ticker
from .minute_producer import Producer, _code
from .minute_producer_source import _packet, channels


def _tail(src, name, opening_pin, prior, *, sealed_only=False):
    """Read at most the previous sealed byte range and one new minute, not the day."""
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=src)
    try:
        info = os.fstat(descriptor)
        check(
            stat.S_ISREG(info.st_mode)
            and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_uid == os.getuid()
            and info.st_nlink == 1,
            "STREAM_FILE",
        )
        identity = digest(canonical([opening_pin, name, info.st_dev, info.st_ino]))
        start, previous = 0, b""
        if prior:
            start, offset = prior["stop"], prior["start"]
            check(prior["identity"] == identity, "STREAM_REPLACED")
            check(
                type(start) is int and type(offset) is int and 0 <= offset < start <= offset + LIMIT,
                "STREAM_CURSOR",
            )
            check(info.st_size >= start, "STREAM_TRUNCATED")
            previous = os.pread(descriptor, start - offset, offset)
            check(digest(previous) == prior["digest"], "STREAM_PREFIX_CHANGED")
        if sealed_only:
            check(prior, "STREAM_CURSOR")
            raw = b""
        else:
            check(info.st_size <= start + LIMIT, "STREAM_BURST")
            raw = os.pread(descriptor, info.st_size - start, start)
            check(len(raw) == info.st_size - start, "STREAM_TRUNCATED")
        after = os.fstat(descriptor)
        check(
            after.st_size >= info.st_size
            and after.st_nlink == 1
            and os.path.samestat(info, os.stat(name, dir_fd=src, follow_symlinks=False)),
            "STREAM_REPLACED",
        )
        return identity, start, previous, raw
    finally:
        os.close(descriptor)


def _group(tail, previous, plan, sessions, pin, fixture, end, read_at):
    """Only accept byte-identical retries, including a repeat of the prior close."""
    records = {}
    last = set(previous.splitlines(keepends=True))
    repeated = 0
    for raw in tail.splitlines(keepends=True):
        check(raw.endswith(b"\n"), "STREAM_FRAMING")
        row = decode(raw)
        key, when = ticker(row["symbol"]), instant(row["end"])
        check(key in plan["feeds"], "STREAM_SCOPE")
        if when == end - MINUTE and raw in last:
            repeated += 1
            continue
        check(when == end, "STREAM_INTERVAL")
        if key in records:
            check(records[key] == raw, "STREAM_CONFLICT")
            repeated += 1
            continue
        # Reuse all producer checks, including the actual time the line was
        # seen. Discard this dry validation, the producer creates the message.
        _packet(raw, key, plan, pin, sessions[key], end, fixture, read_at, read_at)
        records[key] = raw
    return records, repeated


def _publish(src, end, records):
    """Never replace an existing export. Restart can finish a partial set."""
    missing = {}
    for key, raw in records.items():
        name = bridge._name(end) + "." + key + ".json"
        try:
            check(_read(src, name) == raw, "STREAM_EXPORT_CONFLICT")
        except FileNotFoundError:
            missing[name] = raw
    for name, raw in missing.items():
        temporary = ".minute-" + uuid4().hex
        _save(src, temporary, raw)
        try:
            os.link(temporary, name, src_dir_fd=src, dst_dir_fd=src, follow_symlinks=False)
        finally:
            os.unlink(temporary, dir_fd=src)
    if missing:
        os.fsync(src)


class Stream:
    """Drop-in producer for MinutePoll. Only successful minute_pull jobs move the cursor."""

    def __init__(self, home):
        self.home = home
        self.producer = Producer(home)
        self.pending = None

    def tick(self, engine, current, settings, *, root, approval_pin):
        requested = instant(current.isoformat())
        end = requested.replace(second=0, microsecond=0)
        pin = approval_pin
        fixture = engine.b.mode == "fixture"

        def report(status, *reasons):
            now = intake._now()
            if status == "WAITING" and now - end >= timedelta(seconds=10):
                status, reasons = "BLOCKED", (*reasons, "MINUTE_DEADLINE")
            return dict(
                intake._status(now, status, *reasons), end=end.isoformat(), rows=0, duplicate=False
            )

        if engine.b.mode not in ("fixture", "local"):
            return report("BLOCKED", "COPY_SEALED_OBSERVATIONS")
        with ExitStack() as context:
            try:
                now = intake._now()
                check(now >= requested, "STREAM_CLOCK")
                root = private_dir(Path(root))
                fd = context.enter_context(_directory(root))
                plan, sessions = intake._approved(fd, root, pin, now)
                day = plan["session_date"]
                ids = bridge._selection(plan, settings)
                session = sessions[ids[0]]
                opening = instant(session["open_at"])
                if not opening < end <= instant(session["close_at"]):
                    return report("APPROVED_SOURCE_ONLY")
                src, _, opening_pin, start = channels(
                    self.home, day, pin, fixture, opening, context, root
                )
                check(instant(plan["approved_at"]) <= instant(start["verified_at"]), "PRODUCER_OPENING")
                Guard(start["guard"])
            except intake._ERRORS as exc:
                return report(intake._EMPTY, _code(exc, "STREAM_AUTHORIZATION"))
            try:
                check(latency_status(now - end) == "READY", "LATE_MINUTE")
                prior = None
                if end > opening + MINUTE:
                    bridge._guard_scope(plan, ids, start["guard"])
                    prev = end - MINUTE
                    checkpoint = engine.b.read("minute_pull", prev.astimezone(ET).isoformat())
                    check(
                        checkpoint
                        and checkpoint.get("end") == prev.isoformat()
                        and checkpoint.get("status") in ("MINUTE_ONLY", "PARTIAL_MINUTE", "HALTED")
                        and checkpoint.get("stream")
                        and bridge._existing(engine.feed, ids, pin, day, prev, as_of=now.isoformat()),
                        "STREAM_GAP",
                    )
                    prior = checkpoint["stream"]
                try:
                    identity, offset, previous, raw = _tail(src, day + ".jsonl", opening_pin, prior)
                except FileNotFoundError:
                    if prior or self.pending and self.pending[0] == end:
                        return report("BLOCKED", "STREAM_LOST")
                    return report("WAITING", "STREAM_MISSING")
                read_at = intake._now()
                check(now <= read_at < instant(plan["valid_until"]), "STREAM_CLOCK")
                if self.pending and self.pending[0] == end:
                    check(
                        identity == self.pending[1] and raw.startswith(self.pending[2]),
                        "STREAM_TAIL_CHANGED",
                    )
                self.pending = (end, identity, raw)
                complete = raw.rfind(b"\n") + 1
                records, duplicates = _group(
                    raw[:complete], previous, plan, sessions, pin, fixture, end, read_at
                )
                if complete != len(raw):
                    return report("WAITING", "STREAM_INCOMPLETE_LINE")
                if records.keys() != plan["feeds"].keys():
                    return report("WAITING", "STREAM_INCOMPLETE_MINUTE")
                ready = intake._now()
                check(
                    ready >= read_at and intake._approved(fd, root, pin, ready)[0] == plan, "STREAM_CLOCK"
                )
                check(latency_status(ready - end) == "READY", "LATE_MINUTE")
                _publish(src, end, records)
                published = intake._now()
                check(ready <= published < instant(plan["valid_until"]), "STREAM_CLOCK")
                check(latency_status(published - end) == "READY", "LATE_MINUTE")
                cursor = dict(
                    identity=identity,
                    start=offset,
                    stop=offset + len(raw),
                    digest=digest(raw),
                    rows=len(records),
                    duplicates=duplicates,
                    last_read_at=read_at.isoformat(),
                )
            except intake._ERRORS + (sqlite3.Error,) as exc:
                return report("BLOCKED", _code(exc, "STREAM_READ_OR_PUBLISH"))
        result = self.producer.tick(engine, published, settings, root=root, approval_pin=pin)
        result = dict(result, stream=cursor)
        if result["status"] in ("MINUTE_ONLY", "PARTIAL_MINUTE", "HALTED"):
            self.pending = None
        return result
