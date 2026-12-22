"""Algebra and boundary checks only. No approvals, issued cards or market fixtures."""
import unittest

from trading_system.prior import variance_shares
from trading_system.prior_check import _buckets, _calibration, _references, inspect_prior, regime


class RuleChecks(unittest.TestCase):
    def setUp(self):
        self.vectors = dict(priority=(0.1, 0.1, 0.8), news=(0.2, 0.2, 0.6),
                            trend=(0.6, 0.3, 0.1), range=(0.3, 0.6, 0.1),
                            uniform=(1 / 3,) * 3)
        self.args = dict(flags=(), intensity=None, pre_bps=-0.3, sigma_on_bps=0.2,
                         q_sigma=0.89, t10=0.8, t11=0.9, t12=1.5, vectors=self.vectors)

    def scores(self, **overrides):
        return tuple(regime(**dict(self.args, **overrides)).values())

    def test_priority_and_strength_boundary(self):
        for flag in ("earnings", "major_macro"):
            self.assertEqual(self.scores(flags=[flag], intensity=1), self.vectors["priority"])
        self.assertEqual(self.scores(flags=["macro"], intensity=0.8), self.vectors["news"])
        self.assertEqual(self.scores(flags=["macro"], intensity=0.799), self.vectors["trend"])

    def test_exact_ratio_and_rank_boundaries(self):
        self.assertEqual(self.scores(), self.vectors["trend"])
        self.assertEqual(self.scores(pre_bps=0.299), self.vectors["range"])
        for value in (0, -0.3):
            self.assertEqual(self.scores(pre_bps=value, q_sigma=0.9), self.vectors["uniform"])
        self.assertEqual(self.scores(t12=2), self.vectors["range"])

    def test_never_fabricate_uniform(self):
        for bad in (dict(sigma_on_bps=0), dict(pre_bps=None), dict(q_sigma=None),
                    dict(flags=["macro"]), dict(flags=None)):
            with self.assertRaises(ValueError):
                self.scores(**dict(dict(q_sigma=1), **bad))

    def test_no_implicit_rule_or_invalid_dominance(self):
        for key in ("t10", "t11", "t12", "vectors"):
            with self.assertRaises(ValueError):
                self.scores(**{key: None})
        for bad in (dict(priority=(0.2, 0.1, 0.7)), dict(news=(0.2, 0.3, 0.6)),
                    dict(range=(0.3, 0.5, 0.2)), dict(uniform=(0.2, 0.4, 0.4))):
            with self.assertRaises(ValueError):
                self.scores(vectors=dict(self.vectors, **bad))


class Reconciliation(unittest.TestCase):
    def test_c03_last_bucket_is_mandatory(self):
        start, end = "2026-11-27T09:30:00-05:00", "2026-11-27T13:00:00-05:00"
        rows = variance_shares(start, end, range(1, 8))
        _buckets(rows, start, end)
        for bad in (rows[:-1], rows[::-1], [dict(rows[0], share=0)] + rows[1:]):
            with self.assertRaises(ValueError):
                _buckets(bad, start, end)

    def test_missing_targets_and_short_history(self):
        with self.assertRaisesRegex(ValueError, "ACI_TARGETS"):
            _calibration([{"target": "x"}], {}, None)
        with self.assertRaisesRegex(ValueError, "ACI_NOT_READY"):
            _calibration([{"target": "x"}], {"x": dict(reason="INSUFFICIENT_HISTORY")}, None)

    def test_no_unverified_input_card(self):
        with self.assertRaisesRegex(ValueError, "SCHEMA_predictions.prior"):
            inspect_prior({}, daily_args={}, close_bar={}, rule={}, reports={},
                          verified_refs=set(), verified_digest=None, as_of=None)

    def test_unresolved_reference(self):
        keys = ("baseline_id", "agent3_review_ref", "structure_snapshot_ref",
                "events_snapshot_ref", "method_report_ref", "premarket_snapshot_ref")
        refs = dict(zip(keys, keys), response_refs=["h"], calibration={"version": "v"})
        with self.assertRaisesRegex(ValueError, "MISSING_PRIOR_REFERENCE"):
            _references(refs, "i", "c", set())
