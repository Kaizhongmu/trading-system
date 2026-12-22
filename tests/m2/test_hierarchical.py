"""Boundary arithmetic and refusal checks. No source bars or news labels."""
import unittest

from trading_system.hierarchical import _completed, _curve, _pool, fit_daily, response_scale


class HierarchicalChecks(unittest.TestCase):
    def test_multiplier_after_shrinkage(self):
        self.assertEqual(response_scale(29, 8), dict(weight=0, scale=1))
        self.assertEqual(response_scale(30, 1.4), dict(weight=.5, scale=1.2))
        self.assertAlmostEqual(response_scale(60, .7)["scale"], .8)
        self.assertEqual(response_scale(30, -1)["scale"], .7)
        self.assertEqual(response_scale(30, 2)["scale"], 1.3)
        for n, raw in ((True, 1), (-1, 0), (30, None), (31, float("nan"))):
            with self.assertRaises(ValueError):
                response_scale(n, raw)

    @staticmethod
    def counts(n, days=10, overlap=0, previous=()):
        # Unit contrasts on indices only. No event or session payloads.
        cell = {i: {"a": (0, 3), "b": (0, 1)} for i in range(n)}
        points = {("overnight", 0): cell, ("intraday", 10): cell}
        audit = dict(mature_sessions=days, overlapping_segments=overlap, history_weights={0: 1})
        return _curve(points, audit, "a", -1, set(previous))

    def test_history_gates(self):
        self.assertEqual(self.counts(0)["reason"], "NO_NEW_SAMPLE")
        self.assertEqual(self.counts(15, 9)["reason"], "SHORT_LIBRARY")
        self.assertEqual(self.counts(14)["reason"], "SHORT_GROUP")
        self.assertEqual(self.counts(15)["scale"], 1)
        self.assertEqual(self.counts(30, overlap=1)["reason"], "JOINT_FIT_REQUIRED")
        self.assertEqual(self.counts(30, previous=range(30))["reason"], "NO_NEW_SAMPLE")

    def test_once_per_parent_and_unscaled_signed_point(self):
        r = self.counts(30)
        self.assertEqual((r["group_events"], r["instrument_events"]), (30, 30))
        self.assertEqual((r["weight"], r["raw_scale"], r["scale"]), (.5, 1.5, 1.25))
        self.assertEqual(r["h_on"][0]["increment_bps"], -2)
        self.assertEqual(r["h_id"][10]["increment_bps"], -2)
        self.assertNotIn("increment_bps", r["h_id"][0])

    def test_pool_precision(self):
        r = _pool(((0, 2),), (2, 4))
        self.assertEqual((r["weight"], r["mean_bps"], r["shrinkage_bps"]), (.5, 2, -1))
        self.assertIsNone(r["common"]["between_variance_bps2"])
        r = _pool(((0, 2), (4, 6)), (4, 6))
        self.assertEqual(r["common"]["between_variance_bps2"], 7)
        self.assertAlmostEqual(r["weight"], 8/9)
        self.assertIsNone(_pool(((1, 1),), (1, 3)))
        self.assertIsNone(_pool(((0, 2),), (1, 1)))

    def test_actual_close(self):
        d = "2026-12-24"
        at = d + "T13:00:00-05:00"
        _completed((d,), at, {d: at})
        for cutoff, closes in ((d + "T12:59:59.999999-05:00", {d: at}), (at, None)):
            with self.assertRaisesRegex(ValueError, "FUTURE_CLOSE"):
                _completed((d,), cutoff, closes)

    def test_missing_evidence(self):
        args = dict(market="m", sector="s", instrument_id="i", as_of="2026-12-22T15:01:00Z",
                    dates=())
        self.assertEqual(fit_daily({}, peers=[], **args)["reason"], "NO_PEERS")
        self.assertEqual(fit_daily({}, peers=["p"], **args)["reason"], "SHORT_HISTORY")
        for peers in (["i"], ["s"], ["p", "p"]):
            with self.assertRaisesRegex(ValueError, "DAILY_MEMBERS"):
                fit_daily({}, peers=peers, **args)
