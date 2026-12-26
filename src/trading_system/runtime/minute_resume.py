"""Bind minutes to their original M3 decisions before the first use by this worker."""
from __future__ import annotations

from contextlib import ExitStack
from datetime import timedelta
import sqlite3

from .. import minute_intake as intake
from ..core import ET, canonical, check, decode, digest, instant, _slot_validation
from ..market_feed import _directory, _read
from ..shadow_exchange import private_dir
from . import minute_bridge as bridge
from .connections import minute_source
from .inputs import names, utc


def window_veto(book, start, end, at):
    """Only vetoes already observed at this cutoff can withhold a result."""
    if book.mode not in ("local", "fixture"):
        return None
    hit = book.conn.execute(
        "SELECT body FROM messages WHERE topic='minute_veto' AND id>=? AND id<=? AND at<=? ORDER BY at LIMIT 1",
        (utc(start.isoformat()), utc(end.isoformat()), utc(at)),
    ).fetchone()
    return decode(hit[0])["reason"] if hit else None


def stream_veto(book, end, at):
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
            if str(exc) in ("STREAM_CONFLICT", "STREAM_INCOMPLETE_LINE", "STREAM_TAIL_CHANGED")
            else "MARKET_MINUTE_EVIDENCE"
        )
        # Remember a failed close even if a later check sees just the old bytes.
        # The original receipt and previously published values remain intact.
        if book.job and not book.read("minute_veto", utc(key)):
            book.send("minute_veto", utc(key), dict(end=key, at=at, reason=reason))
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


class RestoredMinutes:
    """Reopen receipts for each newly consumed minute, including a restored prefix."""

    def __init__(self, feed):
        self.feed = feed
        self.checked = set()
        self._conversions = {}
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
            for seq, raw in self.feed.db.execute(
                """SELECT rowid,data FROM inputs WHERE kind='minute' AND day=? AND ready<=?
                   AND stop<=? AND symbol IN (?,?,?)""",
                (day, utc(at), utc(end.isoformat()), *ids),
            ):
                if (ids, seq) in self.checked or warmed and (ids, seq) in self._staged:
                    continue
                item = decode(raw)
                if "decision" in item or "approval" in item:
                    todo.add((seq, instant(item["end"])))
                else:
                    self.checked.add((ids, seq))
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

                moments = sorted({t for _, t in todo})
                for t in moments:
                    self._restore(fd, t, pin, plan, sessions, ids, at, day, source)
                if current is not None and len(moments) > 1:
                    check(connect()[2:] == current[2:], "PRODUCER_OPENING")
                    check(
                        minute_source(self.feed.book.root.parent, day) == (root, pin), "MINUTE_SELECTION"
                    )
            # Remember only complete successes, scoped to this engine and exact
            # immutable input row. A restart must re-open the original documents.
            if record is not None:
                record.update((ids, seq) for seq, _ in todo)
            if not preview:
                self.checked.update((ids, seq) for seq, _ in todo)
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

    def _restore(self, fd, end, pin, plan, sessions, ids, at, day, source):
        old = bridge._existing(self.feed, ids, pin, day, end, as_of=at)
        first = instant(old[ids[0]]["available_at"])
        check(first <= instant(at), "MINUTE_CLOCK")
        proof = bridge._proof(fd, end, pin, self.feed.book.mode == "fixture", first)
        stamp, stored, packets = proof
        decision = digest(canonical(stamp))
        job = self.feed.book.read("minute_pull", end.astimezone(ET).isoformat())
        produced = job and job.get("producer")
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
                    _read(fd, name + ".bar") == bar.encode()
                    and _read(fd, name + ".envelope") == envelope.encode(),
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
            self._producer(fd, end, pin, plan, sessions, ids, job, stamp, stored, source(), packets)
        else:
            # A crash after the import but before minute_pull must not turn a
            # local capture into a stand-alone, independently delivered batch.
            from .minute_producer import _exists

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

    def _producer(self, fd, end, pin, plan, sessions, ids, job, stamp, stored, handles, packets):
        from .minute_producer_source import verified

        # Stand-alone M3 packets have no local producer. For local production,
        # bind the original source, opening, transport and independent check.
        issued = job["producer"]
        frozen = _read(fd, bridge._name(end) + ".capture")
        check(digest(frozen) == issued["capture"], "CAPTURE_CHANGED")
        src, proof, opening_pin, start, layout = handles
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
        if job.get("stream"):
            from .minute_stream import _tail, streams

            for _, name, cursor in streams(plan, layout, job["stream"]):
                _tail(src, name, opening_pin, cursor, sealed_only=True)
