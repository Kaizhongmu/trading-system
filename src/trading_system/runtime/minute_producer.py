"""Opt-in local, closed-minute producer for the existing LIVE-01 receiver."""
from __future__ import annotations

from contextlib import ExitStack
from datetime import timedelta
from pathlib import Path
import re
import sqlite3

from .. import minute_intake as intake
from ..core import check, decode, digest, instant
from ..health import Guard
from ..intraday import MinuteTape
from ..market_feed import _directory, _read
from ..shadow_exchange import private_dir
from ..slots import MINUTE, latency_status
from . import minute_bridge as bridge
from .minute_producer_source import capture, channels, verified


def _code(exc, fallback):
    code = str(exc) if type(exc) is ValueError else ""
    return code if re.fullmatch("[A-Z][A-Z0-9_]*", code) else fallback


def _exists(fd, name):
    try:
        _read(fd, name)
        return True
    except FileNotFoundError:
        return False


def _restore(feed, root, fd, src, verifier, plan, sessions, pin, ids, start, opening_pin, end, at):
    """Resume only after an already imported and still provable preceding minute."""
    previous = end - MINUTE
    opening = instant(sessions[ids[0]]["open_at"])
    guard = Guard(start["guard"])
    if previous == opening:
        return intake.MinuteReceiver(root, approval_pin=pin, guard=guard)
    old = bridge._existing(feed, ids, pin, plan["session_date"], previous, as_of=at.isoformat())
    check(old, "MINUTE_GAP")
    proof = bridge._proof(fd, previous, pin, start["fixture"], at)
    frozen = _read(fd, bridge._name(previous) + ".capture")
    witness = verified(fd, src, verifier, frozen, pin, opening_pin, start, plan, sessions, previous, at)
    check(
        witness and sorted(witness[0]) == proof[0]["verified"] and instant(witness[1]) <= proof[1],
        "MINUTE_VERIFICATION_LOST",
    )
    original = instant(old[ids[0]]["available_at"])
    rows, _ = bridge._bars(fd, previous, pin, plan, sessions, ids, proof, original)
    check(
        original <= at
        and all(old[r["symbol"]] == dict(r, available_at=original.isoformat()) for r in rows),
        "MINUTE_CHANGED",
    )
    restored = Guard(proof[0]["guard"])
    # A process restart cannot discard faults inherited from the opening.
    initial, state = guard.snapshot(), restored.snapshot()
    check(set(initial.get("global") or ()) <= set(state.get("global") or ()), "GUARD_CHANGED")
    for key, reasons in initial.get("instruments", {}).items():
        check(set(reasons) <= set(state.get("instruments", {}).get(key, ())), "GUARD_CHANGED")
    receiver = intake.MinuteReceiver(root, approval_pin=pin, guard=restored)
    receiver._previous = previous
    for key, source in plan["feeds"].items():
        # M3 uses the cursor and fixed basis to check continuity. Do not
        # reissue old packets, rerun inspections or manufacture a price.
        tape = MinuteTape(
            sessions[key],
            instrument_id=key,
            kind=source["kind"],
            approved_sources=[source["source_ref"]],
            as_of=plan["approved_at"],
        )
        tape.cursor = previous
        tape.frozen = proof[1]
        receiver._tapes[key] = tape
    return receiver


class Producer:
    """One serial caller from MinutePoll. Never sleep or retry inside a tick."""

    def __init__(self, home):
        self.home = home
        self.receiver = self.identity = None

    def tick(self, engine, current, settings, *, root, approval_pin, stream_source=None):
        requested = instant(current.isoformat())
        end = requested.replace(second=0, microsecond=0)
        fixture = engine.b.mode == "fixture"
        pin = approval_pin

        def report(status, reason=None):
            now = intake._now()
            reasons = [reason] if reason else []
            if status == "WAITING" and now - end >= timedelta(seconds=10):
                status = "BLOCKED"
                reasons.append("MINUTE_DEADLINE")
            return dict(
                intake._status(now, status, *reasons), end=end.isoformat(), rows=0, duplicate=False
            )

        if engine.b.mode not in ("fixture", "local"):
            return report("BLOCKED", "COPY_SEALED_OBSERVATIONS")
        with ExitStack() as context:
            try:
                now = intake._now()
                check(requested <= now, "PRODUCER_CLOCK")
                root = private_dir(Path(root))
                fd = context.enter_context(_directory(root))
                plan, sessions = intake._approved(fd, root, pin, now)
                ids = bridge._selection(plan, settings)
                session = sessions[ids[0]]
                opening = instant(session["open_at"])
                if not opening < end <= instant(session["close_at"]):
                    return report("APPROVED_SOURCE_ONLY")
                src, proof, opening_pin, start, layout = channels(
                    self.home, plan["session_date"], pin, fixture, opening, context, root
                )
                if stream_source is None:
                    check(layout == "combined", "STREAM_REQUIRED")
                else:
                    check((opening_pin, layout) == stream_source[:2], "STREAM_LAYOUT_CHANGED")
                check(instant(plan["approved_at"]) <= instant(start["verified_at"]), "PRODUCER_OPENING")
                if self.identity and self.identity[0] == plan["session_date"]:
                    check(
                        self.identity == (plan["session_date"], root, pin, opening_pin, ids),
                        "PRODUCER_CHANGED",
                    )
            except intake._ERRORS as exc:
                return report(intake._EMPTY, _code(exc, "PRODUCER_PROFILE_OR_OPENING"))
            try:
                final_check = None
                if stream_source is not None:
                    from .minute_stream import confirm

                    def final_check():
                        cursor = stream_source[2]
                        retried = confirm(src, plan, layout, opening_pin, cursor, end)
                        if retried:
                            cursor["retries"] = retried

                    final_check()
                name = bridge._name(end)
                day = plan["session_date"]
                old = bridge._existing(engine.feed, ids, pin, day, end, as_of=now.isoformat())
                if not old and latency_status(now - end) != "READY":
                    return report("BLOCKED", "LATE_MINUTE")
                identity = (day, root, pin, opening_pin, ids)
                if end > opening + MINUTE:
                    bridge._guard_scope(plan, ids, start["guard"])
                    check(
                        bridge._existing(engine.feed, ids, pin, day, end - MINUTE, as_of=now.isoformat()),
                        "MINUTE_GAP",
                    )
                if not old and (
                    self.identity != identity or (self.receiver._previous or opening) != end - MINUTE
                ):
                    self.receiver = _restore(
                        engine.feed,
                        root,
                        fd,
                        src,
                        proof,
                        plan,
                        sessions,
                        pin,
                        ids,
                        start,
                        opening_pin,
                        end,
                        now,
                    )
                    self.identity = identity
                if old or _exists(fd, name + ".batch"):
                    check(_exists(fd, name + ".decision"), "INCOMPLETE_MINUTE_DECISION")
                    frozen = _read(fd, name + ".capture")
                else:
                    try:
                        frozen = capture(fd, src, pin, opening_pin, plan, sessions, end, fixture, now)
                    except FileNotFoundError:
                        return report("WAITING", "MINUTE_EXPORT_MISSING")
                staged = intake._now()
                check(staged >= now, "PRODUCER_CLOCK")
                witness = verified(
                    fd, src, proof, frozen, pin, opening_pin, start, plan, sessions, end, staged
                )
                if witness is None:
                    if old or _exists(fd, name + ".batch"):
                        return report("BLOCKED", "MINUTE_VERIFICATION_LOST")
                    return report("WAITING", "MINUTE_VERIFICATION_PENDING")
                pins, checked, verification = witness
                if not _exists(fd, name + ".decision"):
                    check(not old and not _exists(fd, name + ".batch"), "INCOMPLETE_MINUTE_DECISION")
                    before = intake._now()
                    check(staged <= before, "PRODUCER_CLOCK")
                    check(latency_status(before - end) == "READY", "LATE_MINUTE")
                    check(intake._approved(fd, root, pin, before)[0] == plan, "RECHECK")
                    result = bridge.receive(
                        self.receiver, end=end.isoformat(), verified_packets=pins, fixture=fixture
                    )
                    if "receipt" not in result:
                        return dict(result, rows=0, duplicate=False, end=end.isoformat())
                ready = intake._now()
                check(staged <= ready, "PRODUCER_CLOCK")
                decision, stored, _ = bridge._proof(fd, end, pin, fixture, ready)
                check(
                    instant(checked) <= stored and decision["verified"] == sorted(pins),
                    "VERIFICATION_CHANGED",
                )
                # Recheck the opening as well as the sealed decision, including duplicate reads.
                bridge._guard_scope(plan, ids, start["guard"])
                result = bridge.pull(
                    engine.feed,
                    root,
                    at=ready.isoformat(),
                    settings=settings,
                    approval_pin=pin,
                    confirm=final_check,
                )
                rec = decode(frozen)
                return dict(
                    result,
                    producer=dict(
                        capture=digest(frozen),
                        verification=verification,
                        exports=len(pins),
                        last_received_at=max(rec["received"].values(), key=instant),
                        received_at={plan["feeds"][k]["kind"]: rec["received"][k] for k in ids},
                        staged_at=rec["stored_at"],
                        verified_at=checked,
                        checked_at=decision["checked_at"],
                        elapsed_ms=(instant(result["as_of"]) - end) // timedelta(milliseconds=1),
                    ),
                )
            except intake._ERRORS + (sqlite3.Error,) as exc:
                self.receiver = self.identity = None
                return report("BLOCKED", _code(exc, "MINUTE_PRODUCER_EVIDENCE"))
