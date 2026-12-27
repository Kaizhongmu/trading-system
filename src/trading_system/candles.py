"""D249–297 candle transforms shared by offline and intraday feature builders.

Use the session's closed, adjusted, opening-anchored aggregates from the
approved converter. These are raw diagnostics. No fitting or prediction.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from fractions import Fraction
from math import isfinite

from .core import ET, check, instant
from .observations import log_bps
from .slots import step


def _exact(x):
    # Test decimal threshold equality before converting any ratios to floats.
    check(type(x) in (int, float) and isfinite(x), "CANDLE_NUMBER")
    return Fraction(str(x))


@dataclass(frozen=True)
class _Shape:
    opening: Fraction
    move: Fraction
    upper: Fraction
    lower: Fraction

    @property
    def close(self):
        return self.opening + self.move

    @property
    def body(self):
        return abs(self.move)

    @property
    def width(self):
        return self.body + self.upper + self.lower

    @property
    def high(self):
        return max(self.opening, self.close) + self.upper

    @property
    def low(self):
        return min(self.opening, self.close) - self.lower


def _shape(bar):
    o, h, l, c = (_exact(bar[k]) for k in ("open", "high", "low", "close"))
    check(0 < l <= min(o, c) <= max(o, c) <= h, "CANDLE_GEOMETRY")
    return _Shape(o, c - o, h - max(o, c), min(o, c) - l)


def _atr(shapes):
    """S25. Seed with 14 true ranges. First range excludes overnight or halt gaps."""
    levels, seed, previous = [], Fraction(), None
    for i, bar in enumerate(shapes, 1):
        tr = bar.width if previous is None else max(bar.high, previous) - min(bar.low, previous)
        previous = bar.close
        if i <= 14:
            seed += tr
            levels.append(seed / 14 if i == 14 else None)
        else:
            levels.append((13 * levels[-1] + tr) / 14)
    return levels


def distance_flags(distance, preceding_ranges):
    """D262. The caller specifies the price pair, since different rules compare different legs."""
    return _distance_flags(_exact(distance), tuple(_exact(v) for v in preceding_ranges))


def _distance_flags(distance, values):
    """Compare exact price differences without a fractional-to-float round trip."""
    check(len(values) == 5 and min(values) > 0, "CANDLE_REFERENCE")
    diff, avg = abs(distance), sum(values) / 5
    return dict(near=5 * diff <= avg, far=5 * diff >= 3 * avg, equal=20 * diff <= avg)


def interactions(flags, *, high_distance, low_distance, vwap_distance):
    """D206. Multiply geometric indicators only by externally scaled distances."""
    distances = dict(high_distance=high_distance, low_distance=low_distance,
                     vwap_distance=vwap_distance)
    check(all(v is None or type(v) in (int, float) and isfinite(v)
              for v in distances.values()), "CANDLE_DISTANCE")
    check(type(flags) is dict and all(type(k) is str and k.strip() and type(v) is bool
                                      for k, v in flags.items()), "CANDLE_FLAG")
    return {name + "_x_" + location: None if distance is None else int(flag) * distance
            for name, flag in flags.items() for location, distance in distances.items()}


def _long(bar, atr):
    if not bar.body or not atr:
        return None
    return 5 * bar.body >= 3 * atr and 2 * bar.body >= bar.width


def _single(bar, history, atr):
    b, w, u, l = bar.body, bar.width, bar.upper, bar.lower
    if not b or not w:
        return {}
    doji = 10 * b <= w
    flags = dict(doji_body_ratio=doji, long_legged_doji=doji and min(u, l) > b,
                 dragonfly_doji=doji and 10 * u <= w and l > b,
                 gravestone_doji=doji and 10 * l <= w and u > b,
                 spinning_top=w < 10 * b <= 3 * w and min(u, l) > b,
                 marubozu=10 * b >= 9 * w and 20 * max(u, l) <= w,
                 upper_long=u > b, lower_long=l > b,
                 upper_very_long=u > 2 * b, lower_very_long=l > 2 * b)
    if atr:
        flags["long_body"] = _long(bar, atr)
    if len(history) >= 10 and all(c.body for c in history[-10:]):
        ref_body = sum(c.body for c in history[-10:])
        ref_width = sum(c.width for c in history[-10:])
        flags.update(doji_talib=100 * b <= ref_width,
                     body_long=10 * b > ref_body, body_very_long=10 * b > 3 * ref_body,
                     body_short=10 * b < ref_body, upper_very_short=100 * u <= ref_width,
                     lower_very_short=100 * l <= ref_width)
    return flags


def _trend(history, atr):
    if len(history) < 10 or not atr or not all(c.body for c in history[-10:]):
        return None
    movement = history[-1].close - history[-10].close
    if 2 * abs(movement) < 3 * atr:
        return 0
    return 1 if movement > 0 else -1


def _reversal_shapes(bar, history, trend, flags):
    """Only a new low/high enables the corresponding one-bar reversal."""
    if trend is None:
        return {}
    bottom = trend == -1 and bar.low < min(c.low for c in history[-10:])
    top = trend == 1 and bar.high > max(c.high for c in history[-10:])
    b, w, u, l = bar.body, bar.width, bar.upper, bar.lower
    hammer = 10 * b > w and l >= 2 * b and 10 * u <= w
    inverted = u >= 2 * b and 10 * l <= w
    terms = {}
    for name, test, direction in (
            ("hammer", bottom and hammer, 1), ("hanging_man", top and hammer, -1),
            ("inverted_hammer", bottom and inverted, 1), ("shooting_star", top and inverted, -1),
            ("dragonfly_doji", bottom and flags["dragonfly_doji"], 1),
            ("gravestone_doji", top and flags["gravestone_doji"], -1)):
        if test:
            terms[name] = (direction, 1)
    return terms


def _patterns(shapes, levels, evening_ratio):
    """Each directional term maps to (sign, number of bars forming this pattern)."""
    last = shapes[-1]
    flags = _single(last, shapes[:-1], levels[-1])
    if not flags:
        return {}, {}
    before = _trend(shapes[:-1], levels[-2]) if len(shapes) >= 2 else None
    terms = _reversal_shapes(last, shapes[:-1], before, flags)
    if len(shapes) < 2 or not shapes[-2].body:
        return flags, terms
    prev = shapes[-2]
    lo, hi = sorted((last.opening, last.close))
    left, right = sorted((prev.opening, prev.close))
    flags["harami"] = left <= lo and hi <= right
    trend = _trend(shapes[:-2], levels[-3]) if len(shapes) >= 3 else None
    if lo <= left and hi >= right and last.move * prev.move < 0:
        if trend == -1 and last.move > 0:
            terms["bullish_engulfing"] = (1, 2)
        elif trend == 1 and last.move < 0:
            terms["bearish_engulfing"] = (-1, 2)
    if len(shapes) < 3 or not shapes[-3].body:
        return flags, terms
    first = shapes[-3]
    long = [_long(c, atr) for c, atr in zip(shapes[-3:], levels[-3:])]
    if None not in long:
        flags["three_white_soldiers"] = (all(long) and min(first.move, prev.move, last.move) > 0
                                         and first.close < prev.close < last.close)
        flags["three_black_crows"] = (all(long) and max(first.move, prev.move, last.move) < 0
                                      and first.close > prev.close > last.close)
    if long[0]:
        mid2 = first.opening + first.close
        if (first.move < 0 < last.move and 10 * prev.body <= 3 * first.body
                and 2 * last.close > mid2):
            terms["morning_star"] = (1, 3)
        if (first.move > 0 > last.move and evening_ratio is not None
                and prev.body <= evening_ratio * first.body and 2 * last.close < mid2):
            terms["evening_star"] = (-1, 3)
    return flags, terms


def _breakout(pattern, confirmation, sign):
    if not confirmation.body:
        return False
    return (confirmation.close > max(c.high for c in pattern) if sign == 1
            else confirmation.close < min(c.low for c in pattern))


def _confirmed(shapes, levels, ends, slot, at, evening_ratio):
    """A confirming close is usable only at the first strictly later slot end."""
    result = []
    for i in range(len(ends) - 1, 0, -1):
        if ends[i] < at - slot:
            break
        if ends[i] >= at:
            continue
        _, pending = _patterns(shapes[:i], levels[:i], evening_ratio)
        for name, (sign, span) in pending.items():
            if _breakout(shapes[i - span:i], shapes[i], sign):
                result.append(dict(pattern=name, direction=sign, shape_end=ends[i - 1].isoformat(),
                                   confirmed_at=ends[i].isoformat(), effective_from=at.isoformat()))
    return result


def _clocks(row, opening, period, at, freeze, previous_end):
    start, end = instant(row["bar_start"]), instant(row["bar_end"])
    check(opening <= start and (start - opening) % period == timedelta()
          and end - start == period and end <= at, "CANDLE_BOUNDARIES")
    check(previous_end is None or previous_end <= start, "CANDLE_ORDER")
    check(end <= instant(row["available_at"]) <= freeze, "CANDLE_AVAILABILITY")
    return start, end


def _restart(previous_end, start, status):
    check(status in ("halted", "resumed", "trading", "unknown"), "CANDLE_STATUS")
    return status != "trading" or (previous_end is not None and start != previous_end)


def _continuous(shapes, atr):
    last = shapes[-1]
    run = 0
    for c in reversed(shapes):
        if c.move * last.move <= 0:
            break
        run += 1
    result = dict(body=float(last.body), range=float(last.width),
                  upper=float(last.upper), lower=float(last.lower),
                  body_ratio=float(last.body / last.width),
                  upper_body_ratio=float(last.upper / last.body),
                  lower_body_ratio=float(last.lower / last.body),
                  close_pos=float((last.close - last.low) / last.width),
                  run_length=run if last.move > 0 else -run)
    if atr is not None:
        result["atr"] = float(atr)
    if len(shapes) >= 2:
        prev = shapes[-2]
        result["gap_bps"] = log_bps(float(prev.close), float(last.opening))
        if prev.body:
            result["body_to_previous"] = float(last.body / prev.body)
    check(all(isfinite(v) for v in result.values()), "CANDLE_OVERFLOW")
    return result


def candle_features(bars, *, slot_end, available_at, slot_minutes, period_minutes,
                    evening_ratio=None, previous_close=None):
    """Return raw factors for a single slot and candle period.

    Caller checks the exchange schedule (including early close), all constituent
    minutes, source bindings and point-in-time adjustment. A gap or halt starts
    a fresh window. A resumed bar itself is excluded from this window.
    Directional reversals are separate from descriptive flags. S29 initial weak
    strength applies on detection. Confirmations are one-slot records and do
    not replace earlier outputs. D282 gives no evening-star size threshold.
    """
    slot = step(slot_minutes)
    check(type(period_minutes) is int and period_minutes in (2, 6, 12), "CANDLE_PERIOD")
    period = timedelta(minutes=period_minutes)
    at = instant(slot_end).astimezone(ET)
    opening = at.replace(hour=9, minute=30, second=0, microsecond=0)
    freeze = instant(available_at)
    check(opening < at <= freeze and (at - opening) % slot == timedelta(), "CANDLE_SLOT")
    if evening_ratio is not None:
        evening_ratio = _exact(evening_ratio)
        check(0 < evening_ratio < 1, "CANDLE_STAR_RATIO")
    scope = previous_end = None
    shapes, ends = [], []
    for row in bars:
        identity = row["instrument_id"], row["session_date"], row["adjustment_version"]
        check(all(isinstance(x, str) and x.strip() for x in identity)
              and (scope is None or scope == identity)
              and identity[1] == opening.date().isoformat(), "CANDLE_SCOPE")
        scope = identity
        start, end = _clocks(row, opening, period, at, freeze, previous_end)
        if _restart(previous_end, start, row["halt_status"]):
            shapes.clear()
            ends.clear()
        previous_end = end
        if row["halt_status"] == "trading":
            shapes.append(_shape(row))
            ends.append(end.astimezone(ET))
    result = dict(continuous={}, flags={}, reversals={}, confirmed=[],
                  missing=[], source_bar_end=None)
    missing = result["missing"]
    if not ends or ends[-1] != opening + ((at - opening) // period) * period:
        missing.append("CANDLE_WARMUP" if previous_end is None else "CANDLE_GAP_OR_HALT")
        return result
    result["source_bar_end"] = ends[-1].isoformat()
    levels = _atr(shapes)
    result["confirmed"] = _confirmed(shapes, levels, ends, slot, at, evening_ratio)
    flags, terms = _patterns(shapes, levels, evening_ratio)
    if not flags:
        missing.append("ZERO_RANGE_OR_BODY")
        return result
    result["continuous"] = _continuous(shapes, levels[-1])
    if ends[0] - period == opening and previous_close is not None:
        result["continuous"]["overnight_gap_bps"] = log_bps(
            previous_close, float(shapes[0].opening))
    if "doji_talib" not in flags:
        missing.append("REFERENCE_WINDOW")
    if levels[-1] is None:
        missing.append("ATR_WARMUP")
    if len(levels) < 2 or _trend(shapes[:-1], levels[-2]) is None:
        missing.append("TREND_WINDOW")
    if len(shapes) < 2 or not shapes[-2].body:
        missing.append("TWO_BAR_WINDOW")
    if len(shapes) < 3 or levels[-3] is None or not all(c.body for c in shapes[-3:]):
        missing.append("THREE_BAR_WINDOW")
    if evening_ratio is None:
        missing.append("EVENING_RATIO_REQUIRED")
    result["flags"] = flags
    result["reversals"] = {name: sign * 0.25 for name, (sign, _) in terms.items()}
    return result
