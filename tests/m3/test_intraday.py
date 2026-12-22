"""Algebra, timing and refusal probes. No price series or business receipts."""
import unittest
from datetime import timedelta
from types import SimpleNamespace

from trading_system import intraday as m
from trading_system.core import instant


class TransformTests(unittest.TestCase):
    def test_horizon_specific_scaling_never_uses_daily_volatility(self):
        t = "2000-01-01T10:00:00Z"
        args = dict(instrument="i", slot_end=instant(t), frozen=instant(t))
        raw = dict(momentum_5m_bps=1, momentum_15m_bps=-1, momentum_30m_bps=0)
        row = dict(instrument_id="i", minutes=5, slot_end=t, available_at=t,
                   reference_ref="r", sigma_bps=2)
        scaled, refs = m._scaled_momentum(raw, {5: row, 15: dict(row, minutes=15,
                                          sigma_bps=0)}, **args)
        self.assertEqual(scaled, dict(momentum_5m=0.5, momentum_15m=None, momentum_30m=None))
        self.assertEqual(refs, {"momentum_5m": "r"})
        for change in ({"minutes": 15}, {"instrument_id": "x"},
                       {"available_at": "2000-01-01T10:00:00.000001Z"}):
            with self.assertRaisesRegex(ValueError, "MOMENTUM_SCOPE"):
                m._scaled_momentum(raw, {5: dict(row, **change)}, **args)

    def test_same_position_half_day(self):
        start = instant("2026-11-27T09:30:00-05:00")
        close = instant("2026-11-27T13:00:00-05:00")
        for size in (1, 2, 3, 6):
            self.assertEqual(m._slot_position(start, start + timedelta(minutes=30), close, size),
                             (0, 30 - size))
            self.assertEqual(m._slot_position(start, start + timedelta(minutes=30 + size), close, size),
                             (1, 0))
        for t, size in ((start, 2), (close, 5), (close, True),
                        (close - timedelta(seconds=1), 1), (close + timedelta(minutes=1), 1)):
            with self.assertRaises(ValueError):
                m._slot_position(start, t, close, size)

    def test_minute_clock_and_frozen_version(self):
        start = instant("2000-01-01T10:00:00Z")
        end, tick = start + timedelta(minutes=1), timedelta(microseconds=1)
        kwargs = dict(cursor=start, close=end, frozen=end + tick)
        m._minute_clock(start, end, end, end + tick, **kwargs)
        for span in ((start, end + tick, end, end), (start + tick, end, end, end),
                     (start, end, end - tick, end), (start, end, end + tick, end),
                     (start, end, end, end + 2 * tick)):
            with self.assertRaises(ValueError):
                m._minute_clock(*span, **kwargs)
        with self.assertRaisesRegex(ValueError, "UNVERIFIED_MINUTE"):
            m.MinuteTape.append(None, b"x", expected_hash="wrong", frozen_at=None)

    def test_resume_never_bridges_partial_period(self):
        self.assertEqual(list(m._blocks(5, 0, 2)), [0, 2])
        self.assertEqual(list(m._blocks(11, 4, 6)), [])
        self.assertEqual(list(m._blocks(12, 6, 6)), [6])
        self.assertEqual(list(m._blocks(12, 7, 6)), [])
        for count in range(31):
            for reset in range(count + 1):
                for width in (2, 6, 12):
                    for index in m._blocks(count, reset, width):
                        self.assertTrue(reset <= index <= count - width)
                        self.assertFalse(index % width)

    def test_missing_minute_cannot_be_hidden_by_latest_clock(self):
        from trading_system.health import source_faults

        cursor = instant("2000-01-01T10:00:00Z")
        one = timedelta(minutes=1)
        end = cursor + 2 * one
        # Only cursor/count state. A later closed minute cannot advance past a gap.
        clock = SimpleNamespace(_rows=range(2), _reset=0, _max_delay=timedelta(),
                                cursor=cursor, frozen=cursor)
        with self.assertRaisesRegex(ValueError, "NONCONTIGUOUS_MINUTE"):
            m._minute_clock(cursor + one, end, end, end, cursor=cursor, close=end, frozen=end)
        prior = m.MinuteTape.snapshot_health(clock, 2)
        self.assertEqual(instant(prior["end"]), cursor)
        for name in ("market", "sector", "equity"):
            faults = source_faults({name: prior}, end, end, 2)
            self.assertIn(name + "_STALE", faults)

    def test_latency_and_halt_health_boundaries(self):
        at = instant("2000-01-01T10:00:00Z")
        clock = SimpleNamespace(_rows=range(2), _reset=0, _max_delay=timedelta(minutes=2),
                                cursor=at, frozen=at)
        self.assertEqual(m.MinuteTape.snapshot_health(clock, 2)["status"], "READY")
        clock._max_delay += timedelta(microseconds=1)
        self.assertEqual(m.MinuteTape.snapshot_health(clock, 2)["status"], "STALE")
        clock._max_delay, clock._reset = timedelta(), 2
        self.assertEqual(m.MinuteTape.snapshot_health(clock, 2)["status"], "HALTED")
        clock._rows = ()
        self.assertEqual(m.MinuteTape.snapshot_health(clock, 2)["status"], "UNAVAILABLE")

    def test_candle_handoff_waits_for_whole_period(self):
        from trading_system.candles import candle_features

        for width in (2, 6, 12):
            rows = list(m._candles([], 0, width))
            report = candle_features(rows, slot_end="2026-11-27T09:31:00-05:00",
                                     available_at="2026-11-27T09:31:01-05:00",
                                     slot_minutes=1, period_minutes=width)
            self.assertIn("CANDLE_WARMUP", report["missing"])
            self.assertIsNone(report["source_bar_end"])

    def test_momentum_and_price_scales(self):
        for size in (5, 15, 30):
            self.assertIsNone(m._momentum((), size))
        self.assertEqual(m._deviation(100, 99, 100), 1)
        self.assertEqual(m._deviation(200, 202, 100), -1)
        self.assertIsNone(m._deviation(1, None, 1))
        with self.assertRaises(ValueError):
            m._deviation(1, 1, 0)
        self.assertEqual(m._vwap(((1, 1), (3, 3), (0, None))), 2.5)
        self.assertIsNone(m._vwap(((1, None), (3, 3))))
        self.assertIsNone(m._vwap(((0, None),)))

    def test_winsorization_before_scaling(self):
        options = dict(binary=False, variance_ddof=0, quantile_method="nearest_rank")
        for window in (20, 40):
            values = [1] * (252 - window) + [0, 2] * (window // 2 - 1) + [-100, 100]
            result = m.normalize_diagnostic(50, values, window=window, **options)
            self.assertEqual(result["bounds"], (0, 2))
            self.assertEqual(result["diagnostic"], 1)
            self.assertEqual(result["blockers"], ("R02_UNRESOLVED",))
        for window in (None, True, 21):
            with self.assertRaisesRegex(ValueError, "R02_SCENARIO"):
                m.normalize_diagnostic(1, [], window=window, **options)

    def test_no_silent_imputation_or_method(self):
        options = dict(window=20, binary=False, variance_ddof=1, quantile_method="linear")
        for history in ([1] * 251, [None] + [1] * 251, [0.1] * 252):
            self.assertIsNone(m.normalize_diagnostic(1, history, **options)["diagnostic"])
        for change in (dict(variance_ddof=None), dict(quantile_method=None)):
            with self.assertRaises(ValueError):
                m.normalize_diagnostic(1, range(252), **dict(options, **change))
        z = m.normalize_diagnostic(0, range(252), **options)
        self.assertAlmostEqual(z["bounds"][0], 2.51)
        self.assertAlmostEqual(z["bounds"][1], 248.49)

    def test_binary_only_centers(self):
        options = dict(window=20, binary=True, variance_ddof=None, quantile_method=None)
        self.assertEqual(m.normalize_diagnostic(True, [False, True] * 10, **options)
                         ["diagnostic"], 0.5)
        with self.assertRaisesRegex(ValueError, "BINARY_HISTORY"):
            m.normalize_diagnostic(True, [1] * 20, **options)
