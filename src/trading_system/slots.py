"""Exchange-clock planning for the single six-minute target. No data access."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from math import fsum, isfinite, sqrt, ulp

from .core import ET, check, instant
from .sessions import validate_session

MINUTE = timedelta(minutes=1)
HORIZON = 6 * MINUTE


def step(minutes):
    check(type(minutes) is int and minutes in (1, 2, 3, 6), "SLOT_SIZE")
    return minutes * MINUTE


@dataclass(frozen=True)
class Window:
    end: str
    horizon_end: str
    fraction: float
    sigma_bps: float
    cap_bps: float


def _clock_plan(open_at, close_at, slot_minutes):
    """End of a complete feature bar followed by a full horizon."""
    start, end = instant(open_at), instant(close_at)
    size = step(slot_minutes)
    check(start < end and (end - start) % MINUTE == timedelta(), "SESSION_DURATION")
    t = start + size
    while t + HORIZON <= end:
        yield t
        t += size


def slot_schedule(session, *, slot_minutes, as_of):
    validate_session(session, as_of)
    step(slot_minutes)
    if session["session_type"] == "closed":
        return ()
    return tuple(t.astimezone(ET).isoformat()
                 for t in _clock_plan(session["open_at"], session["close_at"], slot_minutes))


def _minutes(open_at, close_at, shares):
    cursor, end = instant(open_at), instant(close_at)
    result = []
    for bucket in shares:
        left, right = instant(bucket["bucket_start"]), instant(bucket["bucket_end"])
        share = bucket["share"]
        check(left == cursor < end and right == min(cursor + 30 * MINUTE, end)
              and type(share) in (float, int) and 0 <= share <= 1, "BUCKET")
        length, tail = divmod(right - left, MINUTE)
        check(not tail, "PARTIAL_MINUTE")
        result.extend([share / length] * length)
        cursor = right
    check(cursor == end and abs(fsum(result) - 1) <= 2 * ulp(1.0), "VARIANCE_TOTAL")
    return result


def variance_table(*, open_at, close_at, slot_minutes, shares, sigma_day_bps):
    """Once per frozen profile. Missing live bars never change the planned denominator."""
    check(type(sigma_day_bps) in (int, float) and isfinite(sigma_day_bps)
          and sigma_day_bps > 0, "SIGMA_DAY")
    minutes = _minutes(open_at, close_at, shares)
    start, total = instant(open_at), fsum(minutes)
    table = {}
    for t in _clock_plan(open_at, close_at, slot_minutes):
        i = (t - start) // MINUTE
        future, remaining = fsum(minutes[i:i + 6]), fsum(minutes[i:])
        if future <= 0 or remaining <= 0:
            continue
        sigma = sigma_day_bps * sqrt(future / total)
        if sigma > 0:
            table[t] = Window(t.astimezone(ET).isoformat(),
                              (t + HORIZON).astimezone(ET).isoformat(),
                              future / remaining, sigma, 0.5 * sigma)
    return table


def latency_status(elapsed):
    check(type(elapsed) is timedelta and elapsed >= timedelta(), "NEGATIVE_LATENCY")
    if elapsed >= timedelta(seconds=20):
        return "CANCEL"
    if elapsed > timedelta(seconds=10):
        return "STOP"
    return "READY"


def next_slot(reviewed, opening, slot_minutes):
    size = step(slot_minutes)
    check(opening <= reviewed, "PREOPEN_FLAG")
    return opening + ((reviewed - opening) // size + 1) * size
