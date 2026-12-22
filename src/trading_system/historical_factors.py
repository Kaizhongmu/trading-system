"""Offline single-symbol raw minute diagnostics. No as-of or trade eligibility evidence."""
from __future__ import annotations

from datetime import date, datetime, time

from .candles import _atr, _continuous, _patterns, _shape
from .core import ET, check
from .intraday import _blocks, _momentum
from .observations import log_bps, range_position
from .slots import HORIZON, MINUTE, _clock_plan

_PERIODS = (2, 5, 6, 12, 15)
_SHAPES = (2, 6, 12)
_FIELDS = {"date", "start_at", "end_at", "open", "high", "low", "close", "volume"}


def _session(bars, day, close, slot_minutes):
    session = date.fromisoformat(day)
    check(session.isoformat() == day and close in ("13:00", "16:00"), "SESSION")
    opening = datetime.combine(session, time(9, 30), ET)
    closing = datetime.combine(session, time.fromisoformat(close), ET)
    slots = {int((t - opening) // MINUTE)
             for t in _clock_plan(opening.isoformat(), closing.isoformat(), slot_minutes)}
    rows = [None] * ((closing - opening) // MINUTE)
    positions = {(opening + i * MINUTE).isoformat(): i for i in range(len(rows))}
    previous = -1
    for bar in bars:
        check(type(bar) is dict and _FIELDS <= bar.keys() <= _FIELDS | {"halt_status"}
              and bar["date"] == day, "RAW_MINUTE")
        i = positions.get(bar["start_at"], -1)
        check(i > previous and bar["end_at"] == (opening + (i + 1) * MINUTE).isoformat(),
              "MINUTE_ORDER_OR_SCOPE")
        previous = i
        status = bar.get("halt_status")
        if "halt_status" in bar:
            check(status in ("halted", "resumed", "unknown", "trading"), "HALT_STATUS")
            if status != "trading":
                continue
        for field in ("open", "close"):
            range_position(bar[field], bar["low"], bar["high"])
        check(type(bar["volume"]) is int and bar["volume"] > 0, "VOLUME")
        rows[i] = bar
    return rows, sorted(slots)


def _segments(rows):
    start = 0
    for i, row in enumerate(rows):
        if row is None:
            if start < i:
                yield start, i
            start = i + 1
    if start < len(rows):
        yield start, len(rows)


def _periods(rows, start, stop, width):
    closed = {}
    for i in _blocks(stop, start, width):
        group = rows[i:i + width]
        bar = dict(start_at=group[0]["start_at"], end_at=group[-1]["end_at"],
                   open=group[0]["open"], close=group[-1]["close"],
                   high=max(b["high"] for b in group), low=min(b["low"] for b in group),
                   volume=sum(b["volume"] for b in group))
        bar["return_bps"] = log_bps(bar["open"], bar["close"])
        bar["close_position"] = range_position(bar["close"], bar["low"], bar["high"])
        closed[i + width] = bar
    if width in _SHAPES:
        shapes = [_shape(bar) for bar in closed.values()]
        # Wilder recurrence is strictly forward. Pass only the closed prefix to patterns.
        levels = _atr(shapes)
        for n, bar in enumerate(closed.values(), 1):
            flags, _ = _patterns(shapes[:n], levels[:n], None)
            bar["flags"] = flags
            bar["continuous"] = _continuous(shapes[:n], levels[n - 1]) if flags else {}
    return closed


def historical_features(bars, *, day, close, slot_minutes=2):
    """Map ET slot ends to raw diagnostics. Only calendar length limits the last slot."""
    rows, slots = _session(bars, day, close, slot_minutes)
    result = {}
    for start, stop in _segments(rows):
        periods = {w: _periods(rows, start, stop, w) for w in _PERIODS}
        for t in slots:
            if start + slot_minutes <= t <= stop:
                prefix = rows[start:t]
                result[prefix[-1]["end_at"]] = dict(
                    periods={str(w): series.get(t - t % w) for w, series in periods.items()},
                    momentum_bps={str(w): _momentum(prefix, w) for w in (5, 15, 30)},
                    normalization=None, missing=["NO_VERIFIED_20D_252D_REFERENCE"])
    return result


def historical_labels(bars, *, day, close, slot_minutes=2):
    """Separate ex-post close-to-close observations. No fills or cost assumptions."""
    rows, slots = _session(bars, day, close, slot_minutes)
    result = {}
    for t in slots:
        end = t + HORIZON // MINUTE
        if all(rows[t - slot_minutes:end]):
            source, target = rows[t - 1], rows[end - 1]
            result[source["end_at"]] = dict(
                horizon_end=target["end_at"], return_bps=log_bps(source["close"], target["close"]))
    return result
