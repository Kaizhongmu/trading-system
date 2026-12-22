"""Pure unit checks. No historical series, model performance or approved gamma assumed."""
import math
import unittest
from fractions import Fraction

from trading_system.calibration import calibrate, log_score, next_error_rate, rank


class CalibrationTests(unittest.TestCase):
    def test_rank_and_clipping(self):
        self.assertEqual(rank(120, Fraction(1, 10)), 109)
        self.assertEqual(rank(120, Fraction(1, 5)), 97)
        self.assertEqual(rank(120, Fraction(1, 121)), 120)
        low = Fraction(1, 121)
        rate, clipped = next_error_rate(low, target=90, missed=True, gamma=0.01, window=120)
        self.assertEqual(rate, low)
        self.assertTrue(clipped)
        for missed in (False, True):
            rate, clipped = next_error_rate(Fraction(1, 10), target=90, missed=missed,
                                            gamma=0.01, window=120)
            self.assertEqual(rate < Fraction(1, 10), missed)
            self.assertFalse(clipped)

    def test_no_implicit_settings_or_coverage(self):
        args = dict(cutoff="2000-01-01T00:00:00Z", series_ref="a", window=120,
                    gamma=0.01, center_bps=0, reference_price=1, iv_mode="ON", widening=None)
        report = calibrate([], **args)
        self.assertIsNone(report["intervals"])
        self.assertEqual(report["empirical"], {80: None, 90: None})
        for override in ({"gamma": None}, {"iv_mode": "OFF"}, {"widening": 1.1}):
            with self.assertRaises(ValueError):
                calibrate([], **{**args, **override})

    def test_log_density(self):
        self.assertAlmostEqual(log_score(0, 0, 1), -0.5 * math.log(2 * math.pi))
        self.assertAlmostEqual(log_score(0, 0, 1) - log_score(1, 0, 1), 0.5)
        for scale in [False, 0, -1, math.inf]:
            with self.assertRaises(ValueError):
                log_score(0, 0, scale)
