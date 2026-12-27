"""Synchronize approved append-only local exports. Never replay a past minute."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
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


@contextmanager
def _stream_file(src, name, opening_pin):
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
        yield descriptor, info, identity
        after = os.fstat(descriptor)
        check(
            after.st_size >= info.st_size
            and after.st_nlink == 1
            and os.path.samestat(info, os.stat(name, dir_fd=src, follow_symlinks=False)),
            "STREAM_REPLACED",
        )
    finally:
        os.close(descriptor)


def _segment(fd, info, identity, prior):
    start, offset = prior["stop"], prior["start"]
    check(prior["identity"] == identity, "STREAM_REPLACED")
    check(
        type(start) is int and type(offset) is int and 0 <= offset < start <= offset + LIMIT,
        "STREAM_CURSOR",
    )
    check(info.st_size >= start, "STREAM_TRUNCATED")
    previous = os.pread(fd, start - offset, offset)
    check(
        len(previous) == start - offset and digest(previous) == prior["digest"], "STREAM_PREFIX_CHANGED"
    )
    return start, previous


def _tail(src, name, opening_pin, prior, *, sealed_only=False):
    """Read at most the previous sealed byte range and one new minute, not the day."""
    with _stream_file(src, name, opening_pin) as (descriptor, info, identity):
        start, previous = _segment(descriptor, info, identity, prior) if prior else (0, b"")
        if sealed_only:
            check(prior, "STREAM_CURSOR")
            raw = b""
        else:
            check(info.st_size <= start + LIMIT, "STREAM_BURST")
            raw = os.pread(descriptor, info.st_size - start, start) if info.st_size > start else b""
            check(len(raw) == info.st_size - start, "STREAM_TRUNCATED")
        return identity, start, previous, raw


def confirm_ranges(src, plan, layout, opening_pin, batches):
    """One descriptor per stream per release, one fresh read per original range."""
    by_name = {}
    for stop, batch in batches:
        for _, name, cursor in streams(plan, layout, batch):
            check(cursor, "STREAM_CURSOR")
            by_name.setdefault(name, []).append((stop, cursor))
    changed, error = set(), None
    for name, ranges in by_name.items():
        try:
            with _stream_file(src, name, opening_pin) as (descriptor, info, identity):
                for stop, cursor in ranges:
                    try:
                        _segment(descriptor, info, identity, cursor)
                    except ValueError as exc:
                        if str(exc) == "STREAM_PREFIX_CHANGED":
                            # A later rewrite on one leg must never hide an
                            # earlier one on another, or a separate label window.
                            changed.add(stop)
                        else:
                            error = exc
        except intake._ERRORS as exc:
            # Still inspect the other named streams. Never treat a missing
            # file as evidence that a specific price was changed.
            error = exc
    if error and not changed:
        raise error
    return tuple(sorted(changed))


def streams(plan, layout, prior):
    """Only open named files from the approved manifest. Keep legacy combined cursors."""
    day = plan["session_date"]
    if prior is not None:
        check(prior.get("layout", "combined") == layout, "STREAM_LAYOUT_CHANGED")
    if layout == "combined":
        yield None, day + ".jsonl", prior
        return
    files = prior["files"] if prior is not None else {}
    check(prior is None or files.keys() == plan["feeds"].keys(), "STREAM_CURSOR")
    for key in plan["feeds"]:
        yield key, day + "." + ticker(key) + ".jsonl", files.get(key)


def confirm(src, plan, layout, opening_pin, cursor, end, *, later=False):
    """Reopen the current close. Extra copies are harmless, conflicting tails are a veto."""
    sizes, retries = {}, {}
    for owner, name, sealed in streams(plan, layout, cursor):
        identity, offset, content, extra = _tail(src, name, opening_pin, sealed)
        if extra:
            check(extra.endswith(b"\n"), "STREAM_INCOMPLETE_LINE")
            # A receipt can be followed by retries of this or the preceding
            # close. A preceding retry must match a line in the sealed range
            # we checked on intake, even if this minute contained no retries.
            known = {
                raw for raw in content.splitlines(keepends=True) if instant(decode(raw)["end"]) == end
            }
            previous = sealed.get("previous_lines", ())
            preceding = False
            for line in extra.splitlines(keepends=True):
                if line in known:
                    continue
                if digest(line) in previous:
                    preceding = True
                    continue
                # Later minutes can already exist on disk during catch-up.
                row = decode(line)
                moment = instant(row["end"])
                if (
                    previous
                    and moment == end - MINUTE
                    and row.get("symbol") in plan["feeds"]
                    and owner in (None, row["symbol"])
                ):
                    raise ValueError("STREAM_PREVIOUS_CONFLICT")
                check(later and moment > end, "STREAM_CONFLICT")
            if preceding and not later:
                retries[name] = dict(size=len(extra), digest=digest(extra))
        sizes[name] = identity, offset + len(extra)
    # A writer on one channel can advance while another is being checked.
    for name, (identity, size) in sizes.items():
        info = os.stat(name, dir_fd=src, follow_symlinks=False)
        check(
            digest(canonical([opening_pin, name, info.st_dev, info.st_ino])) == identity,
            "STREAM_REPLACED",
        )
        check(info.st_size == size, "STREAM_TAIL_CHANGED")
    return retries


def _group(tail, previous, plan, sessions, pin, fixture, end, read_at, *, owner=None):
    """Only accept byte-identical retries, including a repeat of the prior close."""
    records = {}
    last = set(previous.splitlines(keepends=True))
    repeated = 0
    for raw in tail.splitlines(keepends=True):
        check(raw.endswith(b"\n"), "STREAM_FRAMING")
        row = decode(raw)
        key, when = ticker(row["symbol"]), instant(row["end"])
        check(key in plan["feeds"] and owner in (None, key), "STREAM_SCOPE")
        if when == end - MINUTE and last:
            check(raw in last, "STREAM_PREVIOUS_CONFLICT")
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


def _changed_retry(raw, previous, plan, owner, end):
    """A changed pending tail need not implicate the preceding closed minute."""
    if not previous:
        return False
    originals = set(previous.splitlines(keepends=True))
    for line in raw.splitlines(keepends=True):
        if not line.endswith(b"\n") or line in originals:
            continue
        try:
            item = decode(line)
            key = ticker(item["symbol"])
            if key in plan["feeds"] and owner in (None, key) and instant(item["end"]) == end - MINUTE:
                return True
        except intake._ERRORS:
            # Undecodable input still blocks this import. It cannot be assigned
            # to the previous close without a symbol and an exact timestamp.
            continue
    return False


def _conflict_time(result, end):
    # Distinguish a changed retry of the preceding close from two conflicting
    # copies of the *new* minute. Keep the external error code stable.
    if result["reason_codes"] == ["STREAM_PREVIOUS_CONFLICT"]:
        return dict(result, reason_codes=["STREAM_CONFLICT"], conflicting_end=(end - MINUTE).isoformat())
    return result


class Stream:
    """Drop-in producer for MinutePoll. Only successful minute_pull jobs move the cursor."""

    def __init__(self, home):
        self.home = home
        self.producer = Producer(home)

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
                src, _, opening_pin, start, layout = channels(
                    self.home, day, pin, fixture, opening, context, root
                )
                check(instant(plan["approved_at"]) <= instant(start["verified_at"]), "PRODUCER_OPENING")
                Guard(start["guard"])
            except intake._ERRORS as exc:
                return report(intake._EMPTY, _code(exc, "STREAM_AUTHORIZATION"))
            try:
                check(latency_status(now - end) == "READY", "LATE_MINUTE")
                prior = None
                confirmed = {}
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
                    confirmed = prior.get("retries", {})
                    observed = engine.b.latest("minute_repeat", now.isoformat())
                    if observed and instant(observed["end"]) == prev:
                        confirmed = observed["files"]
                saved = engine.b.latest("stream_progress", now.isoformat())
                in_flight = saved and saved["end"] == end.isoformat()
                pending = saved["files"] if in_flight else {}
                if in_flight:
                    check(saved["layout"] == layout, "STREAM_LAYOUT_CHANGED")
                    check(
                        saved["approval"] == pin and saved["opening"] == opening_pin,
                        "STREAM_AUTHORIZATION",
                    )
                records, cursors = {}, {}
                duplicates = 0
                read_at = now
                missing, partial = set(), set()

                def changed_tail(raw, previous, owner):
                    result = report("BLOCKED", "STREAM_TAIL_CHANGED")
                    if _changed_retry(raw, previous, plan, owner, end):
                        result["conflicting_end"] = (end - MINUTE).isoformat()
                    return result

                for owner, name, previous_cursor in streams(plan, layout, prior):
                    try:
                        identity, offset, previous, raw = _tail(src, name, opening_pin, previous_cursor)
                    except FileNotFoundError:
                        if prior or name in pending:
                            return report("BLOCKED", "STREAM_LOST")
                        missing.add(owner)
                        continue
                    except ValueError as exc:
                        # Here the cursor covers the *previous* receipt. A
                        # change at the final import check covers the new one.
                        if previous_cursor and str(exc) == "STREAM_PREFIX_CHANGED":
                            return dict(report("BLOCKED", str(exc)), conflicting_end=prev.isoformat())
                        raise
                    observed = intake._now()
                    check(read_at <= observed < instant(plan["valid_until"]), "STREAM_CLOCK")
                    read_at = observed
                    if name in pending:
                        old = pending[name]
                        if not (
                            old["identity"] == identity
                            and old["offset"] == offset
                            and len(raw) >= old["size"]
                            and digest(raw[: old["size"]]) == old["digest"]
                        ):
                            return changed_tail(raw, previous, owner)
                    pending[name] = dict(
                        identity=identity, offset=offset, size=len(raw), digest=digest(raw)
                    )
                    complete = raw.rfind(b"\n") + 1
                    # Only skip the exact leading bytes witnessed before the
                    # prior dispatch. A new two-minute-old line is out of scope.
                    skip = 0
                    if name in confirmed:
                        retry = confirmed[name]
                        skip = retry["size"]
                        if not (0 < skip <= complete and digest(raw[:skip]) == retry["digest"]):
                            return changed_tail(raw, previous, owner)
                        duplicates += raw[:skip].count(b"\n")
                    batch, repeats = _group(
                        raw[skip:complete],
                        previous,
                        plan,
                        sessions,
                        pin,
                        fixture,
                        end,
                        read_at,
                        owner=owner,
                    )
                    if complete != len(raw):
                        partial.add(owner)
                    records.update(batch)
                    duplicates += repeats
                    cursors[owner] = dict(
                        identity=identity,
                        start=offset,
                        stop=offset + len(raw),
                        previous_lines=sorted(
                            {
                                digest(line)
                                for line in previous.splitlines(keepends=True)
                                if instant(decode(line)["end"]) == end - MINUTE
                            }
                        ),
                        digest=digest(raw),
                        last_read_at=read_at.isoformat(),
                    )
                # Persist just the observed prefixes. A restart while the last
                # leg is missing must not authorize a rewrite of an earlier leg.
                if pending:
                    progress = dict(
                        end=end.isoformat(),
                        layout=layout,
                        approval=pin,
                        opening=opening_pin,
                        files=pending,
                    )
                    ident = digest(canonical(progress))
                    if not engine.b.has("stream_progress/" + ident):
                        engine.b.once(
                            "stream_progress/" + ident,
                            read_at.isoformat(),
                            lambda: engine.b.send("stream_progress", ident, progress),
                        )
                waiting = (plan["feeds"].keys() - records.keys()) | (partial - {None})
                if missing or partial or waiting:
                    reason = (
                        "STREAM_MISSING"
                        if missing
                        else "STREAM_INCOMPLETE_LINE"
                        if partial
                        else "STREAM_INCOMPLETE_MINUTE"
                    )
                    roles = [plan["feeds"][k]["kind"] for k in ids if k in waiting]
                    if waiting.difference(ids):
                        roles.append("other")
                    return dict(report("WAITING", reason), layout=layout, waiting_roles=roles)
                ready = intake._now()
                check(
                    ready >= read_at and intake._approved(fd, root, pin, ready)[0] == plan, "STREAM_CLOCK"
                )
                check(latency_status(ready - end) == "READY", "LATE_MINUTE")
                _publish(src, end, records)
                published = intake._now()
                check(ready <= published < instant(plan["valid_until"]), "STREAM_CLOCK")
                check(latency_status(published - end) == "READY", "LATE_MINUTE")
                cursor = cursors[None] if layout == "combined" else dict(layout=layout, files=cursors)
                cursor.update(
                    rows=len(records),
                    duplicates=duplicates,
                    last_read_at=read_at.isoformat(),
                    published_at={
                        plan["feeds"][k]["kind"]: decode(records[k])["published_at"] for k in ids
                    },
                )
            except intake._ERRORS + (sqlite3.Error,) as exc:
                return _conflict_time(report("BLOCKED", _code(exc, "STREAM_READ_OR_PUBLISH")), end)
        result = self.producer.tick(
            engine,
            published,
            settings,
            root=root,
            approval_pin=pin,
            stream_source=(opening_pin, layout, cursor),
        )
        return _conflict_time(dict(result, stream=cursor, layout=layout), end)
