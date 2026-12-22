"""Stage-two arithmetic, missingness and clock probes. No price or score snapshots."""
import unittest

from trading_system import baseline as b


class BaselineTests(unittest.TestCase):
    def test_recent_third(self):
        self.assertEqual(b.recent_third(range(21)), tuple(range(14, 21)))
        self.assertEqual(b.recent_third(range(30)), tuple(range(20, 30)))
        for dates in (range(22), (), (2, 1, 3), (1, 1, 2)):
            with self.assertRaises(ValueError):
                b.recent_third(dates)

    def test_no_extra_daily_freedom(self):
        def budget(days, daily, bars, intraday):
            return b.sample_budget(range(7), days, observed_bars=100, effective_bars=bars,
                                   daily_free_parameters=daily,
                                   intraday_free_parameters=intraday)

        self.assertEqual(budget(range(7), 0, 20, 2)["effective_sessions"], 7)
        for args in ((range(7), 1, 20, 1), (range(7), 0, 19, 2),
                     ((1, 1), 0, 0, 0), ((7,), 0, 0, 0), ((), 0, 101, 1),
                     ((), False, 0, 0), ((), 0, -1, 0)):
            with self.assertRaises(ValueError):
                budget(*args)

    def test_autocorrelation_uses_no_overnight_pairs(self):
        self.assertEqual(b.bar_counts([]), (0, 0))
        self.assertEqual(b.bar_counts([[4] * 10]), (10, 0))
        self.assertEqual(b.bar_counts([[1], [-1]]), (2, 0))
        self.assertEqual(b.bar_counts([[1, -1] * 5]), (10, 10))
        # Each run has lag-one correlation 1/4. First nonpositive lag is two.
        self.assertEqual(b.bar_counts([[1, 1, -1, -1]] * 3), (12, 8))

    def test_posterior(self):
        weighted = b.precision_update(0, 1, 3, 2, multiplier=1)
        self.assertEqual(weighted, dict(estimate=2, posterior_variance=1/3))
        adjusted = b.precision_update(0, 1, 3, 2, multiplier=1.2)
        self.assertAlmostEqual(adjusted["estimate"], 7.2 / 3.4)
        self.assertAlmostEqual(adjusted["posterior_variance"], 1 / 3.4)
        for prior, data, weight in ((0, 1, 1), (1, -1, 1), (1, 1, 1.21),
                                    (float("inf"), 1, 1), (1, True, 1)):
            with self.assertRaises(ValueError):
                b.precision_update(0, prior, 3, data, multiplier=weight)

    def test_weekly_change(self):
        self.assertTrue(b.weekly_review(1, 0, 0))
        self.assertFalse(b.weekly_review(1, 0, 1))
        self.assertTrue(b.weekly_review(1, 4, -4))
        self.assertFalse(b.weekly_review(1, 4, 4))
        with self.assertRaises(ValueError):
            b.weekly_review(1, -1, 1)

    def test_missing_score_neutral(self):
        self.assertEqual([b.score_multiplier(i) for i in (1, 3, 5)], [0.8, 1, 1.2])
        result = b.score_weighting(None, instrument_id=None, list_version=None,
                                   effective_day=None, as_of=None, available_at=None,
                                   score_snapshot_ref=None, mapping_version=None)
        self.assertEqual(result, dict(status="NOT_USED", reason="SCORE_UNAVAILABLE",
                                      multiplier=1))
        for value in (None, True, 0, 6, float("nan")):
            with self.assertRaises(ValueError):
                b.score_multiplier(value)

    def test_monitor_and_shadow(self):
        valid = [20] * 45 + [19] * 15
        high = b.monitor_status(valid, correlation=-0.4, fdr_q=0.8)
        self.assertEqual(high["valid_days"], 45)
        self.assertTrue(high["exceeds"])
        self.assertEqual(high["fdr_q"], 0.8)
        with self.assertRaises(ValueError):
            b.monitor_status(valid, correlation=0.1, fdr_q=None)
        for counts in (valid[:59], [20] * 44 + [None] * 16):
            low = b.monitor_status(counts, correlation=0.9, fdr_q=0)
            self.assertIsNone(low["exceeds"])
            self.assertIsNone(low["correlation"])
            self.assertIsNone(b.shadow_multiplier(1, residual=low, error=low))
            self.assertAlmostEqual(b.shadow_multiplier(1.2, residual=high, error=low), 1.1)
            self.assertAlmostEqual(b.shadow_multiplier(0.8, residual=low, error=high), 0.9)

    def test_variance_and_har_scales(self):
        self.assertEqual(b.sum_squares((1, -2, 0)), 5)
        values = [1] * 21 + [3]
        self.assertEqual(b._levels(values, "RV_5MIN"),
                         dict(rv_1_bps2=3, rv_5_bps2=7/5, rv_22_bps2=24/22))
        self.assertEqual(b._levels(values, "RANGE_PROXY"),
                         dict(range_1_bps2=3, range_5_bps2=7/5, range_22_bps2=24/22))
        for window in (values[:-1], values + [0], values[:-1] + [-1]):
            with self.assertRaises(ValueError):
                b._levels(window, "RV_5MIN")
        for seq in ((), (None,), (float("inf"),)):
            with self.assertRaises(ValueError):
                b.sum_squares(seq)

    def test_proxy_needs_approval(self):
        with self.assertRaisesRegex(ValueError, "BASELINE_REFERENCE"):
            b.har_window([], [], instrument_id="scope", as_of=None, basis="RANGE_PROXY",
                         variance_share_ref="share", window_audit_ref="audit")

    def test_har_must_be_available_after_close_by_cutoff(self):
        start = "2026-11-27T13:00:00-05:00"
        close, cutoff = b.instant(start), b.instant("2026-11-27T23:59:00-05:00")
        for basis, clock, reason in (("RANGE_PROXY", start, "MIXED_HAR"),
                                     ("RV_5MIN", "2026-11-27T12:59:59-05:00", "HAR_CLOCK"),
                                     ("RV_5MIN", "2026-11-27T23:59:01-05:00", "HAR_CLOCK")):
            unresolved = b.VarianceDay("", "", basis, None, clock, "", "", "")
            with self.assertRaisesRegex(ValueError, reason):
                b._variance_scope(unresolved, "", "RV_5MIN", close, cutoff)

    def test_schema_before_candidate_audit(self):
        with self.assertRaisesRegex(ValueError, "SCHEMA_predictions.baseline"):
            b.inspect_baseline({}, panel=None, cohort_id=None, as_of=None,
                               audited_intraday={}, har=None, weighting=None, verified_refs=())

    def test_c03_early_close_and_missing_bars(self):
        session = dict(exchange="NYSE", session_date="2026-11-27", session_type="early_close",
                       time_zone="America/New_York", previous_session="2026-11-25",
                       next_session="2026-11-30", open_at="2026-11-27T09:30:00-05:00",
                       close_at="2026-11-27T13:00:00-05:00", calendar_source_ref="C03",
                       calendar_version="v1", available_at="2026-11-27T09:30:00-05:00")
        for clock, reason in (("12:59:59", "OPEN_SESSION"), ("13:00:00", "INCOMPLETE_RV")):
            with self.assertRaisesRegex(ValueError, reason):
                b.realized_day(session, (), instrument_id=None, approved_sources=(),
                               as_of="2026-11-27T" + clock + "-05:00")
