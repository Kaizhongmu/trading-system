"""Stage 3 algebra and exclusion boundaries. No securities, prices or signatures."""
import unittest

from trading_system.core import canonical, digest
from trading_system.delivery import _clock
from trading_system.prior import (
    _age, _closed_observation, _latest, _match_revision, _structure, daily_increment, daily_update,
    _review_digest, means, premarket_clock, sigma_rank, variance_shares, volatility, weak_update,
)


class Update(unittest.TestCase):
    def test_same_projection_cannot_reuse_a_different_source_review(self):
        # Opaque byte tokens, no approval, event or review document.
        parts = b"r", {}, [digest(bytes([i])) for i in range(4)], b"i"
        legacy = digest(canonical([digest(parts[0]), parts[1], parts[2], digest(parts[3])]))
        fingerprints = {_review_digest(*parts, digest(raw))
                        for raw in (b"plan", b"attempt", b"observation", b"source")}
        self.assertNotIn(legacy, fingerprints)
        self.assertEqual(len(fingerprints), 4)

    def test_gain_shrinks_only_the_confidence_weighted_innovation(self):
        args = dict(kind="inference", signal_bps=5, expected_bps=1, confidence=0.5,
                    signal_precision=1, prior_precision=3)
        self.assertEqual(weak_update(**args), 0.5)
        for key, value in (("kind", "ranking"), ("kind", "volume"), ("confidence", 2),
                           ("prior_precision", 0), ("signal_precision", float("inf"))):
            with self.assertRaises(ValueError):
                weak_update(**dict(args, **{key: value}))

    def test_final_overnight_applied_once_and_no_double_market_term(self):
        args = dict(alpha_on=2, alpha_id=3, beta_market=2, beta_sector=-1,
                    market_pre=2, sector_pre=1, event_on=3, event_id=2, weak_on=2,
                    weak_id=-1, market_benchmark_on=2, market_benchmark_id=1)
        # raw on = 10, blended = 6. Intraday uses 6, never 10.
        self.assertEqual(means(**args, phi=0.25), dict(mu_on_bps=6, mu_id_bps=1.75))
        self.assertEqual(means(**args, phi=5)["mu_id_bps"], 1)
        self.assertEqual(means(**args, phi=-1)["mu_id_bps"], 2.5)
        for key in ("ranking", "start", "volume", "realized_gap"):
            with self.assertRaises(TypeError):
                means(**args, phi=0, **{key: 1})

    def test_h_point_not_sum_and_no_zero_imputation(self):
        series = [{"increment_bps": i + 1} for i in range(11)]
        curve = dict(mode="FITTED", scale=2, h_on=series, h_id=series[::-1])
        args = dict(direction=-1, intensity=0.5, credibility=0.5)
        self.assertEqual(daily_increment(curve, k=0, **args), (-0.5, -5.5))
        self.assertEqual(daily_increment(curve, k=10, **args), (-5.5, -0.5))
        for k in (-1, 11, True):
            with self.assertRaises(ValueError):
                daily_increment(curve, k=k, **args)
        series[0] = {}
        with self.assertRaisesRegex(ValueError, "NO_INCREMENT"):
            daily_increment(curve, k=0, **args)
        with self.assertRaisesRegex(ValueError, "DECAY_EVIDENCE_REQUIRED"):
            daily_increment({"mode": "DECAY"}, k=0, **args)

    def test_three_day_entry_is_distinct_from_ten_day_lifetime(self):
        dates = tuple("abcdefghijkl")
        self.assertEqual(_age(dates, "l", "k", False), 0)
        self.assertEqual(_age(dates, "i", "i", False), 3)
        self.assertEqual(_age(dates, "b", "b", True), 10)
        self.assertIsNone(_age(dates, "a", "a", True))
        with self.assertRaisesRegex(ValueError, "OUTSIDE_ENTRANCE"):
            _age(dates, "b", "b", False)

    def test_sigma_product_cap_no_iv_and_no_implicit_t08(self):
        args = dict(har_bps=2, pre_bps=-2, abs_pre_loading=0.5, negative_bps=1,
                    volume_bps=1, event_multipliers=[2, 2])
        self.assertEqual(volatility(**args, iv_bps=None, cap=3),
                         dict(sigma_day_bps=15, iv_mode="OFF"))
        self.assertEqual(volatility(**args, iv_bps=1, cap=4),
                         dict(sigma_day_bps=24, iv_mode="ON"))
        with self.assertRaisesRegex(ValueError, "T08_REQUIRED"):
            volatility(**args, iv_bps=1, cap=None)
        for cap in (1.79, 4.01):
            with self.assertRaisesRegex(ValueError, "VOLATILITY_MULTIPLIER"):
                volatility(**args, iv_bps=1, cap=cap)

    def test_sigma_history_cannot_include_target_or_invent_short_window(self):
        from trading_system.core import instant

        kwargs = dict(days=tuple(range(253)), instrument="i", basis="RV_5MIN",
                      cutoff=instant("2026-11-23T23:59:00-05:00"))
        self.assertIsNone(sigma_rank(1, [], **kwargs))
        for day in (252, 0):
            bad = dict(trading_date=day, instrument_id="i", rv_basis="RV_5MIN",
                       available_at="2026-11-24T00:00:00-05:00")
            with self.assertRaisesRegex(ValueError, "SIGMA_HISTORY"):
                sigma_rank(1, [bad] * 252, **kwargs)

    def test_latest_revision_even_if_delta_out_of_order(self):
        keys = dict(event_id="e", instrument_id="i")
        old, new = dict(keys, revision=1), dict(keys, revision=2)
        latest = _latest([new, old], "i")
        self.assertEqual(latest["e"], new)
        with self.assertRaisesRegex(ValueError, "STALE_OR_CHANGED_EVENT"):
            _match_revision(old, latest["e"])

    def test_c03_short_day(self):
        start, end = "2026-11-27T09:30:00-05:00", "2026-11-27T13:00:00-05:00"
        shares = variance_shares(start, end, (2, 1, 1, 1, 1, 1, 3))
        self.assertEqual(shares[-1], dict(bucket_start="2026-11-27T12:30:00-05:00",
                                          bucket_end=end, share=0.3))
        self.assertAlmostEqual(sum(v["share"] for v in shares), 1)
        for bad in ([0] * 7, [1] * 6, [1] * 8, [1] * 6 + [-1]):
            with self.assertRaises(ValueError):
                variance_shares(start, end, bad)


class TimeGates(unittest.TestCase):
    cutoff = "2026-11-23T23:59:00-05:00"

    def test_same_day_known_and_et(self):
        premarket_clock("2026-11-23", "2026-11-23T09:00:00Z", self.cutoff, self.cutoff)
        for observed, ready in (("2026-11-23T14:30:00Z", self.cutoff),
                                ("2026-11-24T09:00:00Z", self.cutoff),
                                ("2026-11-23T09:00:00Z", "2026-11-24T04:59:01Z"),
                                ("2026-11-23T09:00:00Z", "2026-11-23T08:59:59Z")):
            with self.assertRaisesRegex(ValueError, "PREMARKET_CLOCK"):
                premarket_clock("2026-11-23", observed, ready, self.cutoff)

    def test_two_page_days_never_suffice(self):
        with self.assertRaisesRegex(ValueError, "STRUCTURE_DATES"):
            _structure([{}, {}], tuple("abcd"), None, None, None, [])

    def test_c03_no_full_observation_before_early_close(self):
        from trading_system.core import instant

        end = "2026-11-27T13:00:00-05:00"
        _closed_observation(end, end, instant(end))
        with self.assertRaisesRegex(ValueError, "STRUCTURE_CLOCK"):
            _closed_observation(end, "2026-11-27T12:59:59.999999-05:00", instant(end))

    def test_weekend_checkpoint_still_refuses_post_open_and_unsigned_use(self):
        sunday = "2026-11-22T23:59:00-05:00"
        self.assertEqual(_clock(sunday, "2026-11-20", "2026-11-23", sunday).version, "v1")
        with self.assertRaisesRegex(ValueError, "BATCH_CLOCK"):
            _clock(self.cutoff, "2026-11-20", "2026-11-23", self.cutoff)
        with self.assertRaisesRegex(ValueError, "SIGNED_REVIEW_REQUIRED"):
            daily_update(delivery_inputs={}, review=None, inputs=None,
                         signed={}, run_at=self.cutoff)
