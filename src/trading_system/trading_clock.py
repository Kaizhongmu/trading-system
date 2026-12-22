"""LIVE-01 US cash equities. Calendar facts and local gates, never a card issuer."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

from .core import ET, canonical, check, instant, validate
from .live_policy import live_settings
from .sessions import trading_days

# Official schedules and exceptional notices are indexed in milestones/M2/clock.md.
_FIRST, _LAST = date(2025, 1, 1), date(2027, 12, 31)
_DAY = timedelta(days=1)
_CLOSED = frozenset(date.fromisoformat(s) for s in """
2025-01-01 2025-01-09 2025-01-20 2025-02-17 2025-04-18 2025-05-26
2025-06-19 2025-07-04 2025-09-01 2025-11-27 2025-12-25
2026-01-01 2026-01-19 2026-02-16 2026-04-03 2026-05-25
2026-06-19 2026-07-03 2026-09-07 2026-11-26 2026-12-25
2027-01-01 2027-01-18 2027-02-15 2027-03-26 2027-05-31
2027-06-18 2027-07-05 2027-09-06 2027-11-25 2027-12-24
""".split())
_EARLY = frozenset(date.fromisoformat(s) for s in """
2025-07-03 2025-11-28 2025-12-24 2026-11-27 2026-12-24 2027-11-26
""".split())


def _dates(start, end):
    return (start + i * _DAY for i in range((end - start).days + 1))


# Sentinels are links only. Never emit a session outside the verified years.
_OPEN = (date(2024, 12, 31), *(d for d in _dates(_FIRST, _LAST)
                                if d.weekday() < 5 and d not in _CLOSED), date(2028, 1, 3))


def calendar_rows(start: date, end: date, *, available_at: str, exchange="NYSE") -> list[dict]:
    """Inclusive civil dates. Supply the actual availability of this calendar snapshot."""
    check(type(start) is date and type(end) is date and _FIRST <= start <= end <= _LAST,
          "CALENDAR_RANGE")
    check(exchange in ("NYSE", "NASDAQ"), "EXCHANGE")
    instant(available_at)
    rows = []
    for day in _dates(start, end):
        before, after = bisect_left(_OPEN, day), bisect_right(_OPEN, day)
        opened = before != after
        early = day in _EARLY
        rows.append(dict(
            session_date=day.isoformat(), exchange=exchange, time_zone=ET.key,
            session_type=("early_close" if early else "regular") if opened else "closed",
            open_at=datetime.combine(day, time(9, 30), ET).isoformat() if opened else None,
            close_at=datetime.combine(day, time(13 if early else 16), ET).isoformat()
            if opened else None,
            previous_session=_OPEN[before - 1].isoformat(), next_session=_OPEN[after].isoformat(),
            calendar_version="US-equities-20261222.1", available_at=available_at,
            calendar_source_ref=f"milestones/M2/clock.md#{exchange.lower()}"))
    return rows


@dataclass(frozen=True)
class Checkpoint:
    target_session: str
    version: str
    cutoff_at: str
    open_at: str


def _plan(previous, target, open_at):
    rule = live_settings()["R05"]
    night = time.fromisoformat(rule["night_et"])
    eve = target - _DAY
    nights = {previous: "initial"}
    for day in _dates(previous, eve):
        if day.weekday() in (4, 6):
            nights[day] = "friday" if day.weekday() == 4 else "sunday"
    nights[eve] = "v1"
    plan = [Checkpoint(target.isoformat(), nights[d],
                       datetime.combine(d, night, ET).isoformat(), open_at)
            for d in sorted(nights)]
    if any(day.weekday() == 6 for day in nights):
        cutoff = datetime.combine(target, time.fromisoformat(rule["v2_et"]), ET)
        plan.append(Checkpoint(target.isoformat(), "v2", cutoff.isoformat(), open_at))
    return tuple(plan)


def version_plan(target: date, sessions, *, as_of: str) -> tuple[Checkpoint, ...]:
    """Require a single contiguous calendar snapshot including previous and target."""
    rows = sorted(sessions, key=lambda r: r["session_date"])
    days = trading_days(rows, as_of)
    check(len(days) >= 2 and days[-1] == target.isoformat() == rows[-1]["session_date"],
          "TARGET_SESSION")
    check(rows == calendar_rows(date.fromisoformat(rows[0]["session_date"]), target,
                                exchange=rows[0]["exchange"], available_at=rows[0]["available_at"]),
          "CALENDAR_SNAPSHOT")
    return _plan(date.fromisoformat(days[-2]), target, rows[-1]["open_at"])


def prior_checkpoint(target: date, sessions, *, cutoff_at: str) -> Checkpoint:
    """Select the explicitly frozen prior. An optional revision never invalidates v1."""
    for point in version_plan(target, sessions, as_of=cutoff_at):
        if point.version in ("v1", "v2") and instant(point.cutoff_at) == instant(cutoff_at):
            return point
    raise ValueError("PRIOR_CHECKPOINT")


def check_batch_clock(as_of, previous, target, frozen_at):
    """Offline verification of recorded timestamps. Caller verifies calendar provenance."""
    day = date.fromisoformat(target)
    row, = calendar_rows(day, day, available_at=as_of)
    check(row["open_at"] and row["previous_session"] == previous, "TARGET_SESSION")
    for point in _plan(date.fromisoformat(previous), day, row["open_at"]):
        if instant(point.cutoff_at) == instant(as_of):
            check(instant(as_of) <= instant(frozen_at) < instant(as_of) + timedelta(minutes=1),
                  "BATCH_CLOCK")
            return point
    raise ValueError("BATCH_CLOCK")


def _now():
    return datetime.now(timezone.utc)


def live_checkpoint(target: date, sessions) -> Checkpoint:
    """No caller-supplied execution time. Missing a freeze minute leaves a gap."""
    rows = tuple(sessions)
    now = _now()
    for point in version_plan(target, rows, as_of=now.isoformat()):
        cutoff = instant(point.cutoff_at)
        if cutoff <= now < cutoff + timedelta(minutes=1):
            check(all(instant(r["available_at"]) <= cutoff for r in rows), "FUTURE_CALENDAR")
            return point
    raise ValueError("MISSED_CHECKPOINT")


def premarket_inputs(point: Checkpoint, bars, *, instrument_id, kind, approved_sources):
    """Check one ordered, continuous preselected slice. Return immutable input bytes."""
    day = date.fromisoformat(point.target_session)
    row, = calendar_rows(day, day, available_at=point.cutoff_at)
    check(point.version == "v2" and point == check_batch_clock(
        point.cutoff_at, row["previous_session"], point.target_session, point.cutoff_at),
        "V2_REQUIRED")
    cutoff = instant(point.cutoff_at)
    start = datetime.combine(day, time(4), ET)
    result = []
    previous_end = basis = None
    check(isinstance(approved_sources, (set, frozenset)), "SOURCE_SET")
    for bar in bars:
        validate("markets.bar", bar)
        check(bar["instrument_id"] == instrument_id and bar["kind"] == kind
              and bar["source_ref"].strip() and bar["source_ref"] in approved_sources
              and bar["session_date"] == point.target_session and bar["session"] == "premarket"
              and (bar["halt_status"] == "trading" or
                   (kind.endswith("_index") and bar["halt_status"] == "not_applicable")),
              "PREMARKET_SCOPE")
        begin, end = instant(bar["bar_start"]), instant(bar["bar_end"])
        available = instant(bar["available_at"])
        check(start <= begin < end <= instant(bar["received_at"]) <= available <= cutoff
              and (previous_end is None or previous_end == begin), "PREMARKET_CLOCK")
        previous_end = end
        current = tuple(bar[k] for k in ("price_basis", "adjustment_version", "venue_scope",
                                         "currency", "source_ref"))
        check(basis is None or basis == current, "PREMARKET_BASIS")
        basis = current
        action = bar["corporate_action_as_of"]
        check(action is None or instant(action) <= available, "ADJUSTMENT")
        check(all(bar["low"] <= bar[key] <= bar["high"] for key in ("open", "close"))
              and not set(bar["missing_fields"]).intersection({"open", "close", "high", "low"}),
              "PREMARKET_OHLC")
        result.append(canonical(bar))
    check(result, "MISSING_PREMARKET")
    return tuple(result)


def recorded_checkpoint(session, clock, *, as_of, latest=False):
    """Offline recorded freeze bound by the caller's digest, never a live trigger."""
    check(type(clock) is dict and set(clock) == {"sessions", "cutoff_at", "frozen_at"},
          "CLOCK_REQUIRED")
    cutoff, frozen = clock["cutoff_at"], clock["frozen_at"]
    check(instant(frozen) <= instant(as_of) < instant(session["open_at"]), "FREEZE_ORDER")
    plan = version_plan(date.fromisoformat(session["session_date"]), clock["sessions"],
                        as_of=cutoff)
    point = check_batch_clock(cutoff, session["previous_session"], session["session_date"], frozen)
    check(session in clock["sessions"] and point in plan, "CHECKPOINT_SCOPE")
    if latest:
        check(point == next(p for p in reversed(plan) if instant(p.cutoff_at) <= instant(as_of)),
              "STALE_CHECKPOINT")
    return point
