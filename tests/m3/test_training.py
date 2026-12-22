"""Scalar and interval identities. No ledger, model or performance claim."""
import unittest
from datetime import timedelta
from math import nextafter

from trading_system.training import (
    _check_fit, _comparison, _net_gate, _partition, day_test, factor_screen, family_tests,
    score_deltas, shadow_deterioration, walk_forward,
)


class TrainingChecks(unittest.TestCase):
    def test_preopen_reserved_time(self):
        limit = timedelta(minutes=30)
        _check_fit(-limit - timedelta(microseconds=1), timedelta())
        with self.assertRaisesRegex(ValueError, "RESERVED_PREOPEN"):
            _check_fit(-limit, timedelta())

    def test_exact_t_boundary_survives_float_output(self):
        for a, b in ((-0.0105, 0.0021), (-0.021, 0.0042)):
            result = shadow_deterioration(enumerate([a, b] * 5))
            self.assertEqual(result["test"]["t"], -2)
            self.assertFalse(result["shadow_alert"])
            mirror = shadow_deterioration(enumerate([-a, -b] * 5))
            self.assertEqual(mirror["test"]["t"], 2)
            self.assertFalse(factor_screen(60, mirror["test"]["t"], 0))
        for sign in (-1, 1):
            x = -0.021
            other = nextafter(x, sign)
            alarm = shadow_deterioration(enumerate([other, 0.0042] * 5))
            self.assertEqual(alarm["shadow_alert"], sign < 0)
        for zero in (0, -1e-19, 1e-19):
            result = day_test(dict(enumerate([[zero], [1]] * 5)),
                              aggregation="sum", alternative="greater")
            self.assertEqual(result["t"] == 3, zero == 0)
            self.assertEqual(factor_screen(60, result["t"], 1), zero >= 0)

    def test_shadow_strict_amplitude_and_missing_days(self):
        equality = [-0.004, -0.006] * 5
        self.assertFalse(shadow_deterioration(enumerate(equality))["shadow_alert"])
        worse = [-0.006, -0.008] * 5
        short = shadow_deterioration(enumerate(worse[:9] + [None]))
        self.assertFalse(short["eligible"])
        result = shadow_deterioration(enumerate(worse + [None]))
        self.assertEqual(result["missing"], (10,))
        self.assertTrue(result["shadow_alert"])
        self.assertFalse(result["production_changed"])
        with self.assertRaisesRegex(ValueError, "SHADOW_ORDER"):
            shadow_deterioration([(1, None), (1, 1)])

    def test_half_open_purge_before_embargo_and_maturity(self):
        inputs = {"a": [("x", 0, 10, 10), ("y", 1, 2, 11)],
                  "b": [("z", 9, 11, 11), ("w", 8, 9, 9)]}
        self.assertEqual(_partition(inputs, "abc", 2, 10, 10, 20, 1),
                         dict(train=("x",), purged=("z",), immature=("y",), embargoed=("w",)))

    def test_no_guessed_calendar(self):
        with self.assertRaisesRegex(ValueError, "CALENDAR"):
            walk_forward({}, sessions=[], as_of="2000-01-01T00:00:00Z", fit_times={})
        for field in (dict(train_days=59), dict(test_days=61), dict(embargo=False)):
            with self.assertRaisesRegex(ValueError, "SPLIT_WINDOW"):
                walk_forward({}, sessions=[], as_of="", fit_times={}, **field)

    def test_two_independent_clusters_not_three_slots(self):
        # Daily means 0, 2 yield t=1 and the one-df upper tail 1/4.
        values = {"a": [0, 0], "b": [2], "c": [2, None]}
        for side, expected in (("greater", 0.25), ("less", 0.75)):
            result = day_test(values, aggregation="mean", alternative=side)
            self.assertEqual(result["t"], 1)
            self.assertEqual(result["paired_sessions"], 2)
            self.assertEqual(result["excluded_sessions"], ("c",))
            self.assertAlmostEqual(result["p_raw"], expected)

    def test_indeterminate_is_not_a_win(self):
        for values in ({}, {"a": [1, 1]}, {"a": [1], "b": [1]}):
            report = day_test(values, aggregation="mean", alternative="greater")
            self.assertEqual(report["status"], "UNAVAILABLE")
            self.assertNotIn("t", report)
            self.assertFalse(_comparison(report, 60))

    def test_all_testable_hypotheses_including_failed_screens(self):
        reports = {k: day_test({0: [0], 1: [v]}, aggregation="sum", alternative="greater")
                   for k, v in (("a", 2), ("b", -2), ("c", 0))}
        summary = family_tests(["a", "b", "c"], reports)
        self.assertEqual((summary["registered"], summary["test_count"]), (3, 2))
        self.assertAlmostEqual(summary["q_adjusted"]["a"], 0.75)
        self.assertEqual(summary["q_adjusted"]["b"], 1)
        self.assertIn("c", summary["unavailable"])
        with self.assertRaisesRegex(ValueError, "INCOMPLETE_FAMILY"):
            family_tests(["a", "b", "c"], {"a": reports["a"]})
        reports["a"]["p_raw"] = 0
        with self.assertRaisesRegex(ValueError, "TEST_STATISTICS"):
            family_tests(["a", "b", "c"], reports)

    def test_exact_screen_boundaries(self):
        self.assertFalse(factor_screen(59, 4, 0))
        self.assertFalse(factor_screen(60, 2, 0.001))
        self.assertTrue(factor_screen(60, nextafter(2, 3), 0.01))
        self.assertFalse(factor_screen(60, 2.5, 0.1))
        self.assertTrue(factor_screen(60, 3, 1))
        with self.assertRaisesRegex(ValueError, "PAIRED_SESSIONS"):
            _comparison(dict(status="MEASURED", paired_sessions=61, t=3), 60)

    def test_no_proxy_result_for_real_ofi(self):
        controls = dict(zero_prediction=(0, 1), market_beta=(1, 1),
                        ofi_only=None, g_equal_one=(0, 1))
        scores = score_deltas(0, (0, 1), controls, ofi_mode="SIGNED_VOLUME_PROXY")
        self.assertIsNone(scores["ofi_only"])
        self.assertEqual(scores["zero_prediction"], 0)
        self.assertAlmostEqual(scores["market_beta"], 0.5)
        controls["ofi_only"] = (0, 1)
        for mode in ("MISSING", "SIGNED_VOLUME_PROXY"):
            with self.assertRaisesRegex(ValueError, "PROXY_AS_OFI"):
                score_deltas(0, (0, 1), controls, ofi_mode=mode)

    def test_unmeasured_cost_and_no_implicit_alpha(self):
        left = dict(status="MEASURED", p_negative=0.04, net_bps_per_day=-1)
        self.assertFalse(_net_gate({"status": "UNAVAILABLE"}, 0.05))
        self.assertFalse(_net_gate(left, None))
        self.assertFalse(_net_gate(left, 0.05))
        self.assertTrue(_net_gate(left, 0.01))
        with self.assertRaisesRegex(ValueError, "NEGATIVE_TEST"):
            _net_gate(dict(left, p_negative=0.95), 0.01)
