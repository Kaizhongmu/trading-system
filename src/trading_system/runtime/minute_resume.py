"""Bind minutes to their original M3 decisions before the first use by this worker."""
from __future__ import annotations

from contextlib import ExitStack
from datetime import timedelta
from functools import lru_cache
import os
import sqlite3
import stat

from .. import minute_intake as intake
from ..core import ET, canonical, check, decode, digest, instant, _slot_validation
from ..market_feed import LIMIT, _directory, _read
from ..shadow_exchange import private_dir
from . import minute_bridge as bridge
from .connections import minute_source
from .inputs import names, utc


def known_vetoes(book, start, end, at):
    """An in-flight job can have started earlier than its last stream read."""
    if book.mode not in ("local", "fixture"):
        return
    cutoff = instant(at)
    for key, data in book.conn.execute(
        "SELECT id,body FROM messages WHERE topic='minute_veto' AND id>=? AND id<=? AND at<=? ORDER BY at",
        (utc(start.isoformat()) if start else "", utc(end.isoformat()), utc(at)),
    ):
        entry = decode(data)
        if instant(entry["at"]) <= cutoff:
            yield key, entry["reason"]


def disputed_prefixes(book, at):
    """First disputed close by session, for training on full intraday price prefixes."""
    removed = {}
    for key, _ in known_vetoes(book, None, instant(at), at):
        end = instant(key)
        day = end.astimezone(ET).date().isoformat()
        removed[day] = min(removed.get(day, end), end)
    return removed


def window_veto(book, start, end, at):
    """Only vetoes already observed at this cutoff can withhold a result."""
    return next((reason for _, reason in known_vetoes(book, start, end, at)), None)


def record_veto(book, end, at, reason, *, previous=False, others=()):
    """Register the original close at discovery time, including between scheduled jobs."""
    from ..slots import MINUTE

    moments = (end, end - MINUTE) if previous else (end, *others)
    unseen = {utc(t.isoformat()): t for t in moments if not book.read("minute_veto", utc(t.isoformat()))}

    def record():
        for key, moment in unseen.items():
            book.send(
                "minute_veto", key, dict(end=moment.astimezone(ET).isoformat(), at=at, reason=reason)
            )

    if book.job:
        record()
    elif unseen:
        book.once("minute_veto/" + next(iter(unseen)), at, record)


def prefix_veto(book, session, end, at, *, handoff=False):
    """The M3 price tapes include every closed minute since the open."""
    from ..slots import MINUTE

    # Inspect the new tail even when a previous conflict is already on file.
    return stream_veto(book, end, at, handoff=handoff) or window_veto(
        book, instant(session["open_at"]) + MINUTE, end, at
    )


def stream_veto(book, end, at, *, handoff=False):
    """Check the open tail just before a new issue or label, never amend a sealed result."""
    if book.mode not in ("fixture", "local"):
        return None
    from ..slots import MINUTE
    from .minute_stream import confirm, streams, _tail
    from .minute_producer_source import channels

    clock = instant(at)
    if end > clock:
        return None
    key = end.astimezone(ET).isoformat()
    job = book.read("minute_pull", key)
    if not job or not job.get("stream") or not job.get("producer") or instant(job["as_of"]) > clock:
        return None
    veto = window_veto(book, end, end, at)
    if veto:
        return veto
    later = clock >= end + MINUTE
    sealed = False
    if later:
        next_job = book.read("minute_pull", (end + MINUTE).astimezone(ET).isoformat())
        if (
            next_job
            and next_job.get("stream")
            and next_job.get("producer")
            and instant(next_job["as_of"]) <= clock
            and next_job["status"] in ("MINUTE_ONLY", "PARTIAL_MINUTE", "HALTED")
        ):
            # A later import closes the range. Its existence cannot establish
            # that the original bytes are still intact when the label matures.
            sealed = True
    home = book.root.parent
    day = key[:10]
    try:
        root, pin = minute_source(home, day)
        root = private_dir(root)
        with ExitStack() as stack:
            fd = stack.enter_context(_directory(root))
            plan, sessions = intake._approved(fd, root, pin, instant(job["as_of"]) if later else clock)
            opening = instant(next(iter(sessions.values()))["open_at"])
            src, _, opening_pin, _, layout = channels(
                home, day, pin, book.mode == "fixture", opening, stack, root
            )
            if sealed:
                for _, name, cursor in streams(plan, layout, job["stream"]):
                    _tail(src, name, opening_pin, cursor, sealed_only=True)
                return None
            retried = confirm(src, plan, layout, opening_pin, job["stream"], end, later=later)
            if retried and book.job:
                payload = dict(end=utc(end.isoformat()), files=retried)
                ref = digest(canonical(payload))
                if not book.read("minute_repeat", ref):
                    book.send("minute_repeat", ref, payload)
        return None
    except intake._ERRORS as exc:
        reason = (
            "MARKET_MINUTE_CONFLICT"
            if str(exc)
            in (
                "STREAM_CONFLICT",
                "STREAM_PREVIOUS_CONFLICT",
                "STREAM_INCOMPLETE_LINE",
                "STREAM_TAIL_CHANGED",
            )
            else "MARKET_MINUTE_EVIDENCE"
        )
        # Remember a failed close even if a later check sees just the old bytes.
        # The original receipt and previously published values remain intact.
        if book.job or handoff:
            record_veto(book, end, at, reason, previous=str(exc) == "STREAM_PREVIOUS_CONFLICT")
        return reason


def settlement_gap(book, start, end, at):
    """Before first registration, recheck only the original seven minute ranges in use."""
    if book.mode not in ("fixture", "local"):
        return None
    from ..slots import MINUTE

    if reason := window_veto(book, start, end, at):
        return reason
    moment = start
    while moment <= end:
        if reason := stream_veto(book, moment, at):
            return reason
        moment += MINUTE
    return None


@lru_cache(maxsize=1)
def _display_files(folder, mode, day):
    # Each entry is scoped to the approval pin, receipt and source. Reopen
    # the files on every request. Never cache an eligibility decision.
    return {}


def display_gap(feed, settings, record, at):
    """The two live screens must withdraw the same disputed price prefix."""
    from .result import _session

    book = feed.book
    day = record["day"]
    end = instant(record["end"])
    if reason := prefix_veto(book, _session(day), end, at):
        return reason
    if not record.get("input_cutoff"):
        return "MARKET_MINUTE_EVIDENCE"
    files = _display_files(book.root, book.mode, day)
    source = RestoredMinutes(feed, sealed=files)
    return source.gap(settings, record["input_cutoff"], day, end, preview=True)


def _unchanged(directory, name, length, expected):
    """Reopen an exact sealed file without allocating a buffered reader for each packet."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        info = os.fstat(fd)
        check(
            stat.S_ISREG(info.st_mode)
            and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_uid == os.getuid()
            and info.st_nlink == 1
            and info.st_size == length <= LIMIT
            and digest(os.pread(fd, length + 1, 0)) == expected,
            "MINUTE_CHANGED",
        )
    finally:
        os.close(fd)


class RestoredMinutes:
    """Reopen receipts for each newly consumed minute, including a restored prefix."""

    def __init__(self, feed, *, sealed=None, observed_at=None):
        self.feed = feed
        self.observed_at = observed_at
        self.checked = set()
        self._conversions = {}
        self._sealed = {} if sealed is None else sealed
        self._idle_checked = False
        self._phase = None
        self._next = None
        self._staged = set()

    def prepare_recovery(self, task, now):
        """Do the one-off conversion pass between closes, only before an intraday job.

        This is never an approval. Even after success, the first issue still
        reopens the profile, decisions, witnesses and all bound input bytes.
        """
        if self._idle_checked or self.checked or self.feed.book.mode not in ("local", "fixture"):
            return
        local = now.astimezone(ET)
        # Allow the last close to complete and leave at least 20 s to the next one.
        if (
            task.name != "slot"
            or task.target != local.date().isoformat()
            or not 10 <= local.second < 40
            or (task.when - now).total_seconds() < 20
        ):
            return
        daily = self.feed.book.read("daily", task.target)
        if not daily:
            return
        self._idle_checked = True
        self._staged = set()
        key = task.target + "/" + task.part
        phase = _slot_validation(key)
        with phase(key):
            gap = self.gap(
                daily["settings"],
                now.isoformat(),
                task.target,
                instant(now.isoformat()).replace(second=0, microsecond=0),
                preview=True,
                record=self._staged,
            )
        if not gap:
            self._phase = (key, phase)
            self._next = (instant(now.isoformat()), instant(task.when.isoformat()) - timedelta(seconds=8))
            return True
        self._staged.clear()
        return False

    def validation_phase(self, key):
        # Only exact successful JSON shapes from the same slot and thread.
        previous, self._phase = self._phase, None
        return previous[1] if previous and previous[0] == key else _slot_validation(key)

    def complete_close(self, settings, day, end, at):
        """Only a readiness hint. Each leg and permission is still checked on use."""
        (count,) = self.feed.db.execute(
            """SELECT count(DISTINCT symbol) FROM inputs WHERE kind='minute'
               AND day=? AND stop=? AND ready<=? AND symbol IN (?,?,?)""",
            (day, utc(end.isoformat()), utc(at), *names(settings)[:3]),
        ).fetchone()
        return count == 3

    def gap(self, settings, at, day, end, *, preview=False, arithmetic=False, record=None):
        if self.feed.book.mode not in ("local", "fixture"):
            return None
        ids = names(settings)[:3]
        # Only an unpublished arithmetic preview may reuse the idle scan of
        # this prefix. Neither the feature file nor a forecast can use it.
        warmed = (
            preview
            and arithmetic
            and self._next
            and self._next[1] == end
            and self._next[0] <= instant(at)
        )
        try:
            # A future minute can be physically present in a fixture. A restored
            # price does not become readable until both of its clocks have passed.
            todo = set()
            batches = {}
            for seq, stop, ready, sha, raw in self.feed.db.execute(
                """SELECT rowid,stop,ready,sha,data FROM inputs WHERE kind='minute' AND day=? AND ready<=?
                   AND stop<=? AND symbol IN (?,?,?)""",
                (day, utc(at), utc(end.isoformat()), *ids),
            ):
                if (
                    preview
                    and arithmetic
                    and ((ids, seq) in self.checked or warmed and (ids, seq) in self._staged)
                ):
                    continue
                check(digest(raw) == sha, "MINUTE_CONFLICT")
                # The database row is an address, never a continuing approval.
                if (ids, stop) not in self._sealed:
                    item = decode(raw)
                    if "decision" not in item and "approval" not in item:
                        continue
                    check(utc(item["end"]) == stop, "MINUTE_CLOCK")
                batches.setdefault(stop, set()).add((seq, ready, sha))
                todo.add((ids, seq))
            if not todo:
                return None
            root, pin = minute_source(self.feed.book.root.parent, day)
            root = private_dir(root)
            with ExitStack() as opened:
                fd = opened.enter_context(_directory(root))
                plan, sessions = intake._approved(fd, root, pin, instant(at))
                check(bridge._selection(plan, settings) == ids, "MINUTE_SELECTION")

                # Each of these receipts must refer to the same approved channels.
                # Hold the descriptors for one scan only, never between callbacks.
                from .minute_producer_source import channels

                def connect():
                    return channels(
                        self.feed.book.root.parent,
                        day,
                        pin,
                        self.feed.book.mode == "fixture",
                        instant(sessions[ids[0]]["open_at"]),
                        opened,
                        root,
                    )

                current = None

                def source():
                    nonlocal current
                    if current is None:
                        current = connect()
                    return current

                stream_batches = []
                for stop, rows in sorted(batches.items()):
                    batch = self._restore(
                        fd, instant(stop), pin, plan, sessions, ids, at, day, source, stop, rows
                    )
                    if batch:
                        stream_batches.append((stop, batch))
                if stream_batches:
                    from .minute_stream import confirm_ranges

                    src, _, opening_pin, _, layout = source()
                    changed = confirm_ranges(src, plan, layout, opening_pin, stream_batches)
                    if changed:
                        # Page reads and isolated inspections are never writers.
                        # Only the worker can persist an observation. Keep an
                        # earlier cutoff independent of a later file conflict.
                        if self.observed_at is not None and (self.feed.book.job or preview):
                            seen = self.observed_at(at)
                            check(instant(seen) >= instant(at), "MINUTE_CLOCK")
                            record_veto(
                                self.feed.book,
                                instant(changed[0]),
                                seen,
                                "MARKET_MINUTE_EVIDENCE",
                                others=map(instant, changed[1:]),
                            )
                        return "MARKET_MINUTE_EVIDENCE"
                if current is not None and len(batches) > 1:
                    check(connect()[2:] == current[2:], "PRODUCER_OPENING")
                    check(
                        minute_source(self.feed.book.root.parent, day) == (root, pin), "MINUTE_SELECTION"
                    )
            # Remember only complete successes, scoped to this engine and exact
            # immutable input row. A restart must re-open the original documents.
            if record is not None:
                record.update(todo)
            if not preview:
                self.checked.update(todo)
        except intake._ERRORS + (sqlite3.Error,) as exc:
            if str(exc) == "GLOBAL_GUARD":
                return "MARKET_MINUTE_GUARD"
            if str(exc) == "EQUITY_GUARD":
                return "SYMBOL_MINUTE_GUARD"
            return "MARKET_MINUTE_EVIDENCE"
        finally:
            if not preview:
                self._conversions.clear()
                self._phase = None
                self._next = None
                self._staged.clear()
        return None

    def _restore(self, fd, end, pin, plan, sessions, ids, at, day, source, stop, rows):
        from .minute_producer import _exists

        job = self.feed.book.read("minute_pull", end.astimezone(ET).isoformat())
        produced = job and job.get("producer")
        handles = source() if produced else ()
        if job is not None:
            check(instant(job["as_of"]) <= instant(at), "MINUTE_RECEIPT")
        # Reopen every original at each handoff. Only the parsed decision and
        # its exact byte fingerprints survive between calls, never handles.
        scope = (pin, rows, job, handles[2:])
        directories = (fd, *handles[:2])
        saved = self._sealed.get((ids, stop))
        if saved and saved[0] == scope:
            for index, name, length, expected in saved[1]:
                _unchanged(directories[index], name, length, expected)
            if not produced:
                check(not _exists(fd, bridge._name(end) + ".capture"), "MISSING_PRODUCER")
            return job.get("stream") if produced else None

        files = []

        def read(directory, name):
            raw = _read(directory, name)
            files.append((directories.index(directory), name, len(raw), digest(raw)))
            return raw

        old = bridge._existing(self.feed, ids, pin, day, end, as_of=at)
        first = instant(old[ids[0]]["available_at"])
        check(first <= instant(at), "MINUTE_CLOCK")
        proof = bridge._proof(fd, end, pin, self.feed.book.mode == "fixture", first, reader=read)
        stamp, stored, packets = proof
        decision = digest(canonical(stamp))
        for symbol in ids:
            item = old[symbol]
            envelope, bar = packets[symbol]
            check(
                instant(item["available_at"]) == first
                and item["decision"] == decision
                and item["receipt"] == stamp["receipt"]
                and item["bar_hash"] == digest(bar.encode())
                and item["envelope"] == digest(envelope.encode())
                and item["envelope"] in stamp["verified"],
                "MINUTE_CHANGED",
            )
            if not produced:
                name = digest(canonical([pin, symbol, end.isoformat()]))
                check(
                    read(fd, name + ".bar") == bar.encode()
                    and read(fd, name + ".envelope") == envelope.encode(),
                    "MINUTE_CHANGED",
                )
        bridge._guard_scope(plan, ids, stamp["guard"])
        if job is not None:
            check(
                job["status"] in ("MINUTE_ONLY", "PARTIAL_MINUTE", "HALTED")
                and first <= instant(job["as_of"]) <= instant(at)
                and instant(job["end"]) == end,
                "MINUTE_RECEIPT",
            )
        if produced:
            self._producer(fd, end, pin, plan, sessions, ids, job, stamp, stored, handles, packets, read)
        else:
            # A crash after the import but before minute_pull must not turn a
            # local capture into a stand-alone, independently delivered batch.
            check(not _exists(fd, bridge._name(end) + ".capture"), "MISSING_PRODUCER")
        if stamp["status"] in ("MINUTE_ONLY", "PARTIAL_MINUTE") and ids[0] in stamp["allowed"]:
            check(all(stamp["allowed"].get(k) == old[k]["bar_hash"] for k in ids), "DECISION_BAR")
        else:
            # The earlier receiver could also store an interruption without an
            # equity price. Keep the original M3 decision and halt handling.
            rows, _ = bridge._bars(fd, end, pin, plan, sessions, ids, proof, first)
            check(
                all(old[r["symbol"]] == dict(r, available_at=first.isoformat()) for r in rows),
                "MINUTE_CHANGED",
            )

        if len(self._sealed) < 390:
            self._sealed[ids, stop] = (scope, tuple(files))
        return job.get("stream") if produced else None

    def _producer(self, fd, end, pin, plan, sessions, ids, job, stamp, stored, handles, packets, read):
        from .minute_producer_source import verified

        # Stand-alone M3 packets have no local producer. For local production,
        # bind the original source, opening, transport and independent check.
        issued = job["producer"]
        frozen = read(fd, bridge._name(end) + ".capture")
        check(digest(frozen) == issued["capture"], "CAPTURE_CHANGED")
        src, proof, opening_pin, start, _ = handles
        check(instant(plan["approved_at"]) <= instant(start["verified_at"]), "PRODUCER_OPENING")
        bridge._guard_scope(plan, ids, start["guard"])
        result = verified(
            fd,
            src,
            proof,
            frozen,
            pin,
            opening_pin,
            start,
            plan,
            sessions,
            end,
            stored,
            conversions=self._conversions,
            bound={k: packets[k] for k in ids},
            reader=read,
        )
        check(result, "MINUTE_VERIFICATION_LOST")
        pins, checked, original = result
        check(
            sorted(pins) == stamp["verified"]
            and checked == issued["verified_at"]
            and stamp["checked_at"] == issued["checked_at"]
            and issued.get("verification", original) == original,
            "VERIFICATION_CHANGED",
        )
