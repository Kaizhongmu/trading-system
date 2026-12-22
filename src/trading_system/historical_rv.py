"""Retrospective raw minute diagnostics. Never issue a baseline or a forecast."""
from __future__ import annotations

from datetime import time, timedelta
from math import fsum

from .baseline import _levels, sum_squares
from .core import ET, check, instant
from .history_sample import HistorySample
from .observations import log_bps
from .prior import variance_shares
from .sessions import trading_days


def _measure(sample, symbol, session):
    day = session["session_date"]
    cursor = instant(session["open_at"]).astimezone(ET)
    end = instant(session["close_at"]).astimezone(ET)
    check(end.time() in (time(13), time(16)), "SESSION_CLOSE")
    data = sample.minutes(symbol, day, close=end.strftime("%H:%M"))
    bars, missing = data["bars"], data["missing"]
    check(data["complete"] is (not missing)
          and cursor + timedelta(minutes=len(bars) + len(missing)) == end, "MINUTE_COUNT")
    if missing:
        return len(missing), None, None

    returns = []
    previous = bars[0]["open"]
    for index, bar in enumerate(bars, 1):
        check(bar["date"] == day and bar["start_at"] == cursor.isoformat(), "MINUTE_START")
        cursor += timedelta(minutes=1)
        check(bar["end_at"] == cursor.isoformat(), "MINUTE_END")
        if index % 5 == 0:
            returns.append(log_bps(previous, bar["close"]))
            previous = bar["close"]
    masses = [sum_squares(returns[i:i + 6]) for i in range(0, len(returns), 6)]
    return 0, sum_squares(returns), masses


def _window(rows, masses, session):
    if len(rows) < 22:
        return None, None, ["SHORT_WINDOW"]
    values = [row["rv_5min_bps2"] for row in rows]
    if None in values:
        return None, None, ["MISSING_MINUTES"]
    inputs = _levels(values, "RV_5MIN")
    if any(row["half_day"] for row in rows):
        return inputs, None, ["HALF_DAY_PROFILE"]
    if 0 in values:
        return inputs, None, ["ZERO_RV_PROFILE"]
    # Give each historical day equal weight, including low-volatility days.
    weights = [fsum(bucket / total for bucket, total in zip(column, values))
               for column in zip(*masses)]
    buckets = variance_shares(session["open_at"], session["close_at"], weights)
    return inputs, [b["share"] for b in buckets], []


def evaluate_history(sample: HistorySample, symbol, sessions, *, cutoff, evaluated_at):
    """Use a verified ex-post calendar and only sessions closed by event-time cutoff."""
    stop = instant(cutoff)
    day = stop.astimezone(ET).date().isoformat()
    check(stop <= instant(evaluated_at), "EVALUATION_CLOCK")
    check(sample.first_day <= day <= sample.last_day, "OUTSIDE_SAMPLE")
    check(symbol in sample.symbols, "UNKNOWN_SYMBOL")
    sessions = tuple(sessions)
    dates = trading_days(sessions, evaluated_at)
    calendar = {s["session_date"]: s for s in sessions}
    check(day in calendar and min(calendar) >= sample.first_day, "CALENDAR_COVERAGE")
    rows, masses = [], []
    inputs, profile, blockers = None, None, ["NO_CLOSED_SESSION"]
    for date in dates:
        session = calendar[date]
        if instant(session["close_at"]) > stop:
            break
        missing, rv, buckets = _measure(sample, symbol, session)
        masses.append(buckets)
        row = dict(session_date=date, minutes_missing=missing, rv_5min_bps2=rv,
                   half_day=session["session_type"] == "early_close")
        rows.append(row)
        inputs, profile, blockers = _window(rows[-22:], masses[-22:], session)
        if missing and "MISSING_MINUTES" not in blockers:
            blockers.append("MISSING_MINUTES")
        row.update(har_inputs=inputs, profile_30m=profile, blockers=blockers)
    return dict(scope="HISTORICAL_RAW_ONLY", cutoff=cutoff, evaluated_at=evaluated_at,
                days=rows, har_inputs=inputs, profile_30m=profile, blockers=blockers,
                point_in_time=False, eligible=False)
