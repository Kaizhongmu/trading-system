"""Single regular day of split-adjusted samples. Ex-post engineering checks only."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal, Inexact, localcontext
from math import fsum

from .baseline import sum_squares
from .core import ET, check, instant
from .historical_factors import _PERIODS, _periods, _segments
from .intraday import _momentum
from .observations import log_bps
from .sessions import validate_session
from .slots import HORIZON, MINUTE, _clock_plan

_PRICES = ("open", "high", "low", "close")
_FIELDS = (*_PRICES, "volume")


def _aligned(mapping, grid):
    check(isinstance(mapping, Mapping), "SPLIT_MAPPING")
    allowed = set(grid)
    for stamp, bar in mapping.items():
        check(isinstance(stamp, datetime) and stamp in allowed
              and stamp.utcoffset() == stamp.astimezone(ET).utcoffset(), "SPLIT_GRID")
        check(isinstance(bar, Mapping) and set(bar) == set(_FIELDS)
              and all(type(v) is Decimal and v.is_finite() for v in bar.values()),
              "SPLIT_FIELDS")
        check(bar["volume"] > 0 and bar["low"] > 0
              and all(bar["low"] <= bar[k] <= bar["high"] for k in ("open", "close")),
              "SPLIT_OHLCV")
    return [mapping.get(t) for t in grid], [t.isoformat() for t in grid if t not in mapping]


def _aggregate(group):
    if None in group:
        return None
    return dict(open=group[0]["open"], close=group[-1]["close"],
                high=max(b["high"] for b in group), low=min(b["low"] for b in group),
                volume=sum(b["volume"] for b in group))


def _compare(grid, rebuilt, supplied):
    counts = dict(exact=0, different=0, missing=0)
    fields = {k: counts.copy() for k in _FIELDS}
    exceptions = {}
    for stamp, left, right in zip(grid, rebuilt, supplied):
        gaps = [k for k, row in (("missing_1min", left), ("missing_5min", right))
                if row is None]
        differences = [] if gaps else [k for k in _FIELDS if left[k] != right[k]]
        counts["missing" if gaps else "different" if differences else "exact"] += 1
        for key, totals in fields.items():
            totals["missing" if gaps else "different" if key in differences else "exact"] += 1
        if gaps or differences:
            exceptions[stamp.isoformat()] = gaps or differences
    return dict(counts, fields=fields, exceptions=exceptions)


def _rv(rows):
    if None in rows:
        return None
    prices = [float(rows[0]["open"])] + [float(row["close"]) for row in rows]
    return sum_squares(log_bps(a, b) for a, b in zip(prices, prices[1:]))


def _features(rows, start, end):
    # Pass only the contiguous prefix to the shared numerical kernels.
    periods = {}
    for width in _PERIODS:
        bar = _periods(rows, start, end, width).get(end - end % width)
        if bar is not None:
            bar["volume"] = str(bar["volume"])
        periods[str(width)] = bar
    return dict(periods=periods,
                momentum_bps={str(w): _momentum(rows[start:end], w) for w in (5, 15, 30)},
                normalization=None, missing=["NO_VERIFIED_20D_252D_REFERENCE"])


def _windows(minutes, grid, slots):
    rows = [None if bar is None else dict(
        {k: float(bar[k]) for k in _PRICES}, volume=bar["volume"],
        start_at=t.isoformat(), end_at=(t + MINUTE).isoformat())
        for t, bar in zip(grid, minutes)]
    features = {}
    for start, stop in _segments(rows):
        for end in slots:
            if start + 2 <= end <= stop:
                features[end] = start
    labels = {}
    for end in features:
        target = end + HORIZON // MINUTE
        if all(rows[end:target]):
            labels[end] = dict(horizon_end=rows[target - 1]["end_at"],
                               return_bps=log_bps(rows[end - 1]["close"], rows[target - 1]["close"]))
    latest = None
    if labels:
        end = max(labels)
        latest = dict(end_at=rows[end - 1]["end_at"], label=labels[end],
                      features=_features(rows[:end], features[end], end))
    return dict(feature_slots=len(features), label_slots=len(labels), latest=latest)


def _panel(panel, grid, slots):
    check(isinstance(panel, Mapping) and set(panel) == {"1min", "5min"}, "SPLIT_FREQUENCY")
    minutes, missing = _aligned(panel["1min"], grid)
    supplied, gaps = _aligned(panel["5min"], grid[::5])
    # Exact even for fractional split volumes. Never accept rounded sums.
    with localcontext() as ctx:
        volumes = [b["volume"] for b in minutes if b is not None]
        if volumes:
            ctx.prec = max(v.adjusted() for v in volumes) - min(
                v.as_tuple().exponent for v in volumes) + 3
        ctx.traps[Inexact] = True
        rebuilt = [_aggregate(minutes[i:i + 5]) for i in range(0, len(grid), 5)]
        return dict(missing_1min=missing, missing_5min=gaps,
                    comparison=_compare(grid[::5], rebuilt, supplied),
                    rv_5min_bps2=_rv(rebuilt), supplied_rv_5min_bps2=_rv(supplied),
                    **_windows(minutes, grid, slots))


def compare_day(panels, session):
    """Caller authenticates the M0 session and all four same-basis sample identities."""
    validate_session(session, session["available_at"])
    check(session["session_type"] == "regular", "SPLIT_REGULAR_ONLY")
    check(isinstance(panels, Mapping) and len(panels) == 4
          and all(isinstance(k, str) and k.strip() for k in panels), "SPLIT_FOUR")
    opening = instant(session["open_at"]).astimezone(ET)
    grid = [opening + i * MINUTE for i in range(390)]
    slots = [(t - opening) // MINUTE
             for t in _clock_plan(session["open_at"], session["close_at"], 2)]
    results = {key: _panel(panel, grid, slots) for key, panel in panels.items()}
    rows = results.values()
    joint = None
    if all(not row["missing_1min"] for row in rows):
        end = (opening + slots[-1] * MINUTE).isoformat()
        check(all(r["label_slots"] == len(slots) and r["latest"]["end_at"] == end
                  for r in rows), "SPLIT_JOINT")
        joint = dict(slots=len(slots), latest_end_at=end,
                     mean_rv_5min_bps2=fsum(r["rv_5min_bps2"] for r in rows) / len(rows),
                     mean_latest_return_bps=fsum(
                         r["latest"]["label"]["return_bps"] for r in rows) / len(rows))
    return dict(scope="SPLIT_ADJUSTED_EX_POST_ENGINEERING_ONLY",
                session_date=session["session_date"], panels=results, joint=joint,
                point_in_time=False, eligible=False, prediction=False, training=False,
                effective_sessions=0)
