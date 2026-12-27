"""Deterministic Nison context, shared by completed daily and exchange-anchored minute bars."""
from __future__ import annotations

from functools import lru_cache
from math import fsum, isclose, isfinite
from pathlib import Path

from .. import candles, intraday, slot_candles
from ..core import canonical, check, decode, digest
from ..slots import MINUTE


@lru_cache(maxsize=1)
def _registry():
    return decode((Path(__file__).resolve().parents[3] / "config/parameters/candle-v1.json").read_bytes())


def controls():
    registry = _registry()
    return {key: [value, *registry["bounds"][key]] for key, value in registry["defaults"].items()}


def parameters(settings):
    registry = _registry()
    options = settings.get("candle", {})
    bounds = registry["bounds"]
    check(type(options) is dict and options.keys() <= bounds.keys(), "CANDLE_OPTIONS")
    p = {**registry["defaults"], **options}
    check(
        p.keys() == bounds.keys()
        and all(
            type(v) in (int, float) and isfinite(v) and bounds[k][0] <= v <= bounds[k][1]
            for k, v in p.items()
        ),
        "CANDLE_PARAMETERS",
    )
    mix = registry["minute_mix"].copy()
    check(
        set(mix) == {str(i) for i in slot_candles.PERIODS}
        and all(type(x) in (float, int) and 0 <= x <= 1 for x in mix.values())
        and isclose(fsum(mix.values()), 1, abs_tol=1e-12, rel_tol=0),
        "CANDLE_MIX",
    )
    from .signal_factors import evening_ratio

    p.update(
        version=registry["version"],
        minute_mix=mix,
        evening_ratio=evening_ratio(settings),
        window_lookback=registry["window_lookback"],
        heat_lookback=registry["heat_lookback"],
    )
    check(
        p["version"] == "candle-slot/1" and p["window_lookback"] == 10 and p["heat_lookback"] == 5,
        "CANDLE_DEFINITION",
    )
    p["ref"] = digest(canonical(p))
    return p


def _trend(bars, atr):
    # Equal opens/closes are genuine observations: a doji need not divide by its body.
    if len(bars) < 10 or not atr:
        return None
    move = bars[-1].close - bars[-10].close
    return (1 if move > 0 else -1) if 2 * abs(move) >= 3 * atr else 0


def _turns(bars, levels, evening):
    """Only compare with the trend *before* the pattern, never the turn itself."""
    if len(bars) < 15:
        return {}
    bar, prev, first = bars[-1], bars[-2], bars[-3]
    result = {}
    trend = _trend(bars[:-1], levels[-2])
    if trend:
        if bar.body:
            flags = candles._single(bar, bars[:-1], levels[-1])
            result.update(candles._reversal_shapes(bar, bars[:-1], trend, flags))
        elif bar.width:
            if trend < 0 and bar.low < min(b.low for b in bars[-11:-1]) and 10 * bar.upper <= bar.width:
                result["dragonfly_doji"] = (1, 1)
            if trend > 0 and bar.high > max(b.high for b in bars[-11:-1]) and 10 * bar.lower <= bar.width:
                result["gravestone_doji"] = (-1, 1)
    trend = _trend(bars[:-2], levels[-3])
    if trend and prev.move * bar.move < 0 and bar.move * trend < 0:
        if min(bar.opening, bar.close) <= min(prev.opening, prev.close) and max(
            bar.opening, bar.close
        ) >= max(prev.opening, prev.close):
            result["bullish_engulfing" if trend < 0 else "bearish_engulfing"] = (-trend, 2)
        elif candles._long(prev, levels[-2]):
            if trend > 0 and bar.opening > prev.close and 2 * bar.close < prev.opening + prev.close:
                result["dark_cloud"] = (-1, 2)
            if trend < 0 and bar.opening < prev.low and 2 * bar.close >= prev.opening + prev.close:
                result["piercing"] = (1, 2)
    trend = _trend(bars[:-3], levels[-4])
    if trend and first.move * trend > 0 and bar.move * trend < 0 and candles._long(first, levels[-3]):
        if trend < 0 and 10 * prev.body <= 3 * first.body and 2 * bar.close > first.opening + first.close:
            result["morning_star"] = (1, 3)
        if (
            trend > 0
            and prev.body <= evening * first.body
            and 2 * bar.close < first.opening + first.close
        ):
            result["evening_star"] = (-1, 3)
    return result


def _window(bars, lookback):
    """Nearest surviving window. Intrabar probes do not close it."""
    high_close = low_close = bars[-1].close
    for age in range(min(lookback, len(bars) - 1)):
        new, old = bars[-1 - age], bars[-2 - age]
        if new.low > old.high and low_close >= old.high:
            return dict(direction=1, lower=float(old.high), upper=float(new.low), age=age)
        if new.high < old.low and high_close <= old.low:
            return dict(direction=-1, lower=float(new.high), upper=float(old.low), age=age)
        high_close, low_close = max(high_close, old.close), min(low_close, old.close)
    return None


def _terms(bars, levels, p):
    evening = candles._exact(p["evening_ratio"])
    current = bars[-1]
    active = []
    for name, (direction, n) in _turns(bars, levels, evening).items():
        active.append(
            dict(
                name=name,
                direction=direction,
                bars=n,
                state="pending",
                score=direction * p["unconfirmed"],
            )
        )
    for name, (direction, n) in _turns(bars[:-1], levels[:-1], evening).items():
        group = bars[-1 - n : -1]
        above = current.close > max(b.high for b in group)
        below = current.close < min(b.low for b in group)
        crossed = int(above) - int(below)
        confirmed = crossed == direction
        active.append(
            dict(
                name=name,
                direction=direction,
                bars=n,
                state="confirmed" if confirmed else "invalidated" if crossed else "expired",
                score=direction if confirmed else 0,
            )
        )
    values = [x["score"] for x in active]
    return active, max([0, *values]) + min([0, *values])


def score(bars, p):
    """A dimensionless, bounded directional input. Neutral and unavailable stay distinct."""
    if not bars:
        return dict(status="warming", score=None)
    b = bars[-1]
    if not b.width:
        return dict(status="flat", score=None)
    levels = slot_candles._levels(bars)
    turns, pattern = _terms(bars, levels, p)
    trend = _trend(bars[:-1], levels[-2]) if len(bars) > 1 else None
    gap = _window(bars, p["window_lookback"])
    doji = b.body * 10 <= b.width
    body = float(b.move / b.width)
    wick = float((b.lower - b.upper) / b.width)
    high_wave = min(b.lower, b.upper) > b.body
    flags = []
    if doji:
        flags.append("doji")
    if high_wave:
        flags.append("high_wave" if doji else "spinning_top")
    if b.body and b.lower >= 3 * b.body and 10 * b.upper <= b.width:
        flags.append("long_lower")
    if b.body and b.upper >= 3 * b.body and 10 * b.lower <= b.width:
        flags.append("long_upper")
    if candles._long(b, levels[-1]):
        flags.append("long_body")
    if len(bars) >= 2:
        prev = bars[-2]
        if (
            prev.body
            and min(b.opening, b.close) >= min(prev.opening, prev.close)
            and max(b.opening, b.close) <= max(prev.opening, prev.close)
            and b.body < prev.body
        ):
            flags.append("harami")
    if len(bars) >= 16 and all(candles._long(c, a) for c, a in zip(bars[-3:], levels[-3:])):
        x, y, z = bars[-3:]
        if min(x.move, y.move, z.move) > 0 and x.close < y.close < z.close:
            flags.append("three_white_soldiers")
        if max(x.move, y.move, z.move) < 0 and x.close > y.close > z.close:
            flags.append("three_black_crows")
    # An indecisive candle cannot directly vote for a reversal. The next
    # completed close can still confirm a previous pattern.
    neutral = doji or high_wave
    parts = dict(
        body=0.0 if neutral else p["body_weight"] * body,
        wick=0.0 if neutral else p["wick_weight"] * wick,
        window=p["window_weight"] * gap["direction"] if gap else 0.0,
        pattern=p["pattern_weight"] * pattern,
    )
    return dict(
        status="ready",
        score=max(-1.0, min(1.0, fsum(parts.values()))),
        parts=parts,
        trend=trend,
        atr=float(levels[-1]) if levels[-1] else None,
        disparity_9=float(9 * b.close / sum(x.close for x in bars[-9:]) - 1) if len(bars) >= 9 else None,
        body=body,
        wick=wick,
        close_position=float((b.close - b.low) / b.width),
        open=float(b.opening),
        high=float(b.high),
        low=float(b.low),
        close=float(b.close),
        flags=flags,
        turns=turns,
        window=gap,
    )


def minute(rows, reset, opening, width, p):
    """The lag is one complete decision slot, also for wider candles."""
    periods = {}
    weighted = []
    for size in slot_candles.PERIODS:
        starts = intraday._blocks(len(rows) - width, reset, size)
        # Use the same opening-anchored OHLC and Wilder ATR as the main converter.
        bars = []
        for i in starts:
            group = rows[i : i + size]
            bars.append(
                slot_candles._shape(
                    group[0]["open"],
                    max(r["high"] for r in group),
                    min(r["low"] for r in group),
                    group[-1]["close"],
                )
            )
        detail = score(bars, p)
        weight = p["minute_mix"][str(size)]
        if detail["score"] is not None and weight:
            weighted.append(weight * detail["score"])
        periods[str(size)] = dict(
            detail,
            weight=weight,
            end=(opening + (starts[-1] + size) * MINUTE).isoformat() if starts else None,
        )
    return dict(
        ref=p["ref"],
        periods=periods,
        weight=p["minute_weight"],
        score=fsum(weighted) if weighted else None,
    )


def component(features, sigma):
    detail = features.get("candle")
    if detail and detail["score"] is not None:
        return detail["weight"] * sigma * detail["score"]
    return None
