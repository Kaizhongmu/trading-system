"""Scalar geometry, recurrence and clock probes only. No ticker or tape."""
from datetime import timedelta
from fractions import Fraction
import unittest

from trading_system.candles import (
    _Shape, _atr, _breakout, _clocks, _confirmed, _continuous, _exact, _long,
    _patterns, _restart, _single, _trend, candle_features, distance_flags, interactions,
)
from trading_system.core import instant


def shape(move, upper=0, lower=0, offset=0):
    return _Shape(*map(_exact, (offset, move, upper, lower)))


class Geometry(unittest.TestCase):
    def test_interactions_keep_missing_and_exclude_weak_reversals(self):
        distances = dict(high_distance=-2, low_distance=3, vwap_distance=None)
        result = interactions({"a": True, "b": False}, **distances)
        self.assertEqual(result["a_x_high_distance"], -2)
        self.assertEqual(result["b_x_low_distance"], 0)
        self.assertIsNone(result["b_x_vwap_distance"])
        with self.assertRaisesRegex(ValueError, "CANDLE_FLAG"):
            interactions({"weak": 0.25}, **distances)

    def test_doji_versions_diverge_and_current_excluded(self):
        small, large = shape(1), shape(1, 9)
        a = _single(large, [small] * 10, None)
        b = _single(small, [large] * 10, None)
        self.assertTrue(a["doji_body_ratio"])
        self.assertFalse(a["doji_talib"])
        self.assertFalse(b["doji_body_ratio"])
        self.assertTrue(b["doji_talib"])
        self.assertFalse(b["body_long"] or b["body_short"])
        self.assertNotIn("doji_talib", _single(large, [small] * 9, None))

    def test_zero_geometry_is_missing(self):
        for c in (shape(0), shape(0, 2, 1)):
            self.assertEqual(_patterns([c], [None], None), ({}, {}))
            self.assertFalse(_breakout([shape(1)], c, -1))

    def test_table_thresholds(self):
        self.assertTrue(_single(shape(1, 1, 8), [], None)["dragonfly_doji"])
        self.assertTrue(_single(shape(-1, 8, 1), [], None)["gravestone_doji"])
        self.assertTrue(_single(shape(1, 4, 5), [], None)["long_legged_doji"])
        self.assertTrue(_single(shape(0.30, 0.35, 0.35), [], None)["spinning_top"])
        self.assertTrue(_single(shape(18, 1, 1), [], None)["marubozu"])
        self.assertTrue(_long(shape(6, 3, 3), 10))
        self.assertFalse(_long(shape(6, 4, 3), 10))
        for diff, flag in ((0.2, "near"), (0.60, "far"), (-0.05, "equal")):
            self.assertTrue(distance_flags(diff, [1] * 5)[flag])

    def test_wilder_seed_and_signed_run(self):
        one = shape(1, offset=1)
        levels = _atr([one] * 14 + [shape(-2, offset=3)])
        self.assertEqual(levels[:13], [None] * 13)
        self.assertEqual(levels[13:], [1, Fraction(15, 14)])
        self.assertEqual(_continuous([one], None)["run_length"], 1)

    def test_trend_and_strict_new_extreme(self):
        rise = [shape(1, offset=i) for i in range(10)]
        self.assertEqual(_trend(rise, 6), 1)
        self.assertEqual(_trend(rise[::-1], 6), -1)
        self.assertEqual(_trend(rise, 7), 0)
        for offset, valid in ((9, False), (10, True)):
            _, terms = _patterns(rise + [shape(1, 0, 2, offset)], [6] * 11, None)
            self.assertEqual("hanging_man" in terms, valid)

    def test_two_bar_and_three_bar_shapes(self):
        fall = [shape(-1, offset=i) for i in range(10, 0, -1)]
        _, terms = _patterns(fall + [shape(-1, offset=1), shape(1)], [1] * 12, None)
        self.assertEqual(terms["bullish_engulfing"], (1, 2))
        flags, _ = _patterns([shape(2), shape(-1, offset=1)], [1, 1], None)
        self.assertTrue(flags["harami"])
        for sign, pattern in ((1, "three_white_soldiers"), (-1, "three_black_crows")):
            seq = [shape(sign, offset=i * sign) for i in range(3)]
            self.assertTrue(_patterns(seq, [1] * 3, None)[0][pattern])

    def test_no_invented_evening_ratio(self):
        morning = [shape(-10, offset=10), shape(3), shape(6)]
        evening = [shape(10), shape(-3, offset=10), shape(-6, offset=10)]
        self.assertIn("morning_star", _patterns(morning, [1] * 3, None)[1])
        self.assertNotIn("evening_star", _patterns(evening, [1] * 3, None)[1])
        self.assertIn("evening_star", _patterns(evening, [1] * 3, _exact(.3))[1])
        self.assertNotIn("evening_star", _patterns(evening, [1] * 3, _exact(.29))[1])

    def test_confirmation_breaks_entire_pattern_then_waits_one_slot(self):
        pattern = [shape(-10, offset=10), shape(3), shape(6)]
        self.assertFalse(_breakout(pattern, shape(10), 1))
        seq = pattern + [shape(11)]
        times = [instant("2000-01-01T00:00:00Z") + timedelta(minutes=6 * i) for i in range(4)]
        slot = timedelta(minutes=2)
        args = seq, [1] * 4, times, slot
        self.assertEqual(_confirmed(*args, times[-1], None), [])
        signal = _confirmed(*args, times[-1] + slot, None)
        self.assertEqual([r["pattern"] for r in signal], ["morning_star"])
        self.assertEqual(_confirmed(*args, times[-1] + 2 * slot, None), [])


class TimeGates(unittest.TestCase):
    def test_early_close_and_unfinished_bar(self):
        start = "2026-11-27T12:54:00-05:00"
        end = "2026-11-27T13:00:00-05:00"
        opening = instant("2026-11-27T09:30:00-05:00")
        row = dict(bar_start=start, bar_end=end, available_at=end)
        period = timedelta(minutes=6)
        close = instant(end)
        _clocks(row, opening, period, close, close, None)
        with self.assertRaisesRegex(ValueError, "CANDLE_BOUNDARIES"):
            _clocks(row, opening, period, close - timedelta(microseconds=1), close, None)
        with self.assertRaisesRegex(ValueError, "CANDLE_AVAILABILITY"):
            _clocks(dict(row, available_at="2026-11-27T18:00:00.000001Z"), opening,
                    period, close, close, None)

    def test_halt_and_gap_restart(self):
        self.assertFalse(_restart(1, 1, "trading"))
        self.assertTrue(_restart(1, 2, "trading"))
        for status in ("halted", "resumed", "unknown"):
            self.assertTrue(_restart(1, 1, status))

    def test_no_partial_candles(self):
        t = "2026-11-27T09:32:00-05:00"
        report = candle_features([], slot_end=t, available_at=t, slot_minutes=2, period_minutes=6)
        self.assertIsNone(report["source_bar_end"])
        self.assertEqual(report["missing"], ["CANDLE_WARMUP"])
        self.assertEqual(report["confirmed"], [])
        self.assertEqual(report["flags"], {})
