"""Closed, exchange-anchored shapes shared by research and reviewed shadow models."""
from __future__ import annotations

from functools import lru_cache
from math import fsum, sqrt

from . import candles, intraday
from .slots import MINUTE, step

PERIODS = (2, 6, 12)


@lru_cache(maxsize=1024, typed=True)
def _shape(opened, high, low, close):
    return candles._shape(dict(open=opened, high=high, low=low, close=close))


@lru_cache(maxsize=1024)
def _wilder(level, previous, current):
    tr = max(current.high, previous) - min(current.low, previous)
    return (13 * level + tr) / 14


def _levels(shapes):
    levels = candles._atr(shapes[:14])
    for i in range(14, len(shapes)):
        levels.append(_wilder(levels[-1], shapes[i - 1].close, shapes[i]))
    return levels


def _shape_fields(shapes, ends, width, end, *, ratio):
    """Shared exact threshold comparisons and Wilder recurrence from candles."""
    if not shapes:
        return {}, ["CANDLE_WARMUP"]
    levels = _levels(shapes)
    rule = None if ratio is None else candles._exact(ratio)
    flags, terms = candles._patterns(shapes, levels, rule)
    confirmed = candles._confirmed(shapes, levels, ends, step(width), end, rule)
    current = shapes[-1]
    missing = []
    if not current.width or not current.body:
        return {}, ["ZERO_RANGE_OR_BODY"]
    fields = candles._continuous(shapes, levels[-1])
    fields.update(
        doji_degree=1 - fields["body_ratio"],
        upper_degree=float(current.upper / current.width),
        lower_degree=float(current.lower / current.width),
    )
    if len(shapes) >= 2:
        prior = shapes[-2]
        if prior.body:
            fields["engulfing_strength"] = (
                float(current.move / prior.body)
                if (
                    current.move * prior.move < 0
                    and min(current.opening, current.close) <= min(prior.opening, prior.close)
                    and max(current.opening, current.close) >= max(prior.opening, prior.close)
                )
                else 0.0
            )
    if len(shapes) >= 11:
        history = shapes[-11:-1]
        bodies = [float(c.body) for c in history]
        center = fsum(bodies) / 10
        scale = sqrt(fsum((x - center) ** 2 for x in bodies) / 10)
        if scale:
            fields["body_z"] = (fields["body"] - center) / scale
    else:
        missing.append("REFERENCE_WINDOW")
    if len(shapes) >= 6:
        ranges = tuple(s.width for s in shapes[-6:-1])
        if min(ranges) > 0:
            flags.update(candles._distance_flags(current.opening - shapes[-2].close, ranges))
    if levels[-1] is None:
        missing.append("ATR_WARMUP")
    if len(shapes) < 15 or candles._trend(shapes[:-1], levels[-2]) is None:
        missing.append("TREND_WINDOW")
    else:
        for name in (
            "hammer",
            "hanging_man",
            "inverted_hammer",
            "shooting_star",
            "dragonfly_doji",
            "gravestone_doji",
            "bullish_engulfing",
            "bearish_engulfing",
            "morning_star",
            "evening_star",
        ):
            if name.endswith("_engulfing") and len(shapes) < 16:
                continue
            sign, _ = terms.get(name, (0, 0))
            fields["weak_" + name] = sign * 0.25
            fields["confirmed_" + name] = next(
                (x["direction"] for x in confirmed if x["pattern"] == name), 0
            )
    fields.update(flags)
    return fields, missing


def _periods(rows, reset, opening, end, width, raw, *, ratio):
    quality = {}
    for period in PERIODS:
        shapes, ends = [], []
        for i in intraday._blocks(len(rows), reset, period):
            group = rows[i : i + period]
            shapes.append(
                _shape(
                    group[0]["open"],
                    max(r["high"] for r in group),
                    min(r["low"] for r in group),
                    group[-1]["close"],
                )
            )
            ends.append(opening + (i + period) * MINUTE)
        fields, missing = _shape_fields(shapes, ends, width, end, ratio=ratio)
        prefix = f"c{period}_"
        raw.update({prefix + name: v for name, v in fields.items()})
        flags = {prefix + key: v for key, v in fields.items() if type(v) is bool}
        raw.update(
            candles.interactions(
                flags,
                high_distance=raw["high_distance"],
                low_distance=raw["low_distance"],
                vwap_distance=raw["vwap_distance"],
            )
        )
        quality[str(period)] = dict(end=ends[-1].isoformat() if ends else None, missing=missing)
    return quality


# Keys are the same ones used in the research feature table. A new review
# explicitly binds their definitions. A legacy 2-minute flag remains distinct.
PROFILE = "closed-candles/1"
FLAGS = frozenset(
    """
    doji_body_ratio long_legged_doji dragonfly_doji gravestone_doji spinning_top
    marubozu upper_long lower_long upper_very_long lower_very_long long_body
    doji_talib body_long body_very_long body_short upper_very_short lower_very_short
    harami three_white_soldiers three_black_crows near far equal
""".split()
)
MEASURES = frozenset(
    """
    body range upper lower body_ratio upper_body_ratio lower_body_ratio close_pos
    run_length atr gap_bps body_to_previous doji_degree upper_degree lower_degree
    engulfing_strength body_z
""".split()
)


def minimum_bars(field):
    """Earliest possible bar count, ignoring intervening gaps and zero denominators."""
    if field in {"near", "far", "equal"}:
        return 6
    if field in {"harami", "body_to_previous", "engulfing_strength", "gap_bps"}:
        return 2
    if field in {
        "body_z",
        "doji_talib",
        "body_long",
        "body_very_long",
        "body_short",
        "upper_very_short",
        "lower_very_short",
    }:
        return 11
    if field in {"atr", "long_body"}:
        return 14
    if field in {"three_white_soldiers", "three_black_crows"}:
        return 16
    return 1


def definition(key):
    """Return (period, binary, uses the current position) for a known candle."""
    name, sep, location = key.partition("_x_")
    if sep and location not in {"high_distance", "low_distance", "vwap_distance"}:
        return None
    prefix, _, field = name.partition("_")
    for period in PERIODS:
        if prefix == f"c{period}":
            if field in FLAGS:
                return period, not sep, bool(sep)
            if not sep and field in MEASURES:
                return period, False, False
    return None


def calculate(tape, raw, slot_end):
    """Same closed windows and position interactions as the research estimator.

    A standalone candle retains its original close. A position interaction
    also consumes the current slot's distance and is clocked to this slot.
    """
    periods = _periods(tape._rows, tape._reset, tape.opening, slot_end, 2, raw, ratio=None)
    for width in PERIODS:
        periods[str(width)]["completed"] = len(intraday._blocks(len(tape._rows), tape._reset, width))
    return periods
