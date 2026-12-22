"""Synthetic cards exercise Replay's actual schema, digest and clock checks."""
from datetime import date
import unittest

from trading_system.core import canonical, digest
from trading_system.prior import variance_shares
from trading_system.realtime import Replay
from trading_system.trading_clock import calendar_rows


class ReplayClock(unittest.TestCase):
    def setUp(self):
        rows = calendar_rows(date(2026, 3, 6), date(2026, 3, 9),
                             available_at="2026-03-06T20:00:00Z")
        self.session = rows[-1]
        self.cut = "2026-03-09T08:30:00-04:00"
        self.clock = dict(sessions=rows, cutoff_at=self.cut, frozen_at="2026-03-09T12:30:15Z")

    def replay(self, as_of="2026-03-09T13:10:00Z", **overrides):
        day = self.session
        bounds = dict(lower_bps=-1, upper_bps=1, lower_price=99, upper_price=101)
        prior = dict(prior_card_id="p", instrument_id="i", target_session=day["session_date"],
                     cutoff_at=self.cut, premarket_session=day["session_date"], half_day=False,
                     baseline_id="b", response_refs=[], agent3_review_ref="r",
                     structure_snapshot_ref="s", events_snapshot_ref="e", previous_close=100,
                     mu_on_bps=1, mu_id_bps=2, sigma_day_bps=15, q_sigma=0.6,
                     variance_shares=variance_shares(day["open_at"], day["close_at"], [1]*13),
                     regime=dict(trend=1, range_bound=0, event=0), event_flags=[],
                     flag_available_at=self.cut, iv_mode="OFF", rv_basis="RV_5MIN",
                     calibration=dict(method="ACI", version="v", intervals=[
                         dict(target="id", coverage_80=bounds, coverage_90=bounds)]),
                     cold_start=dict(mature_sessions=1, h_status="h", g_status="g",
                                     factor_shadow_sessions=1),
                     method_report_ref="m", premarket_snapshot_ref="pre")
        prior.update(overrides)
        factor = dict(factor_id="f", weight_bps=1, uncertainty_ref="u")
        model = dict(run_id="run", part1_snapshot_ref="p", feature_snapshot_ref="f",
                     training_window_ref="w", rule_version="r", candidate_model_version="m",
                     task=dict(kind="RECHECK", comparison_ref="c"),
                     coefficients={k:[factor] for k in prior["regime"]},
                     g=dict(mode="FALLBACK", value=1, reason="test"), training_sessions=1,
                     training_observations=1, uncertainty_ref="u", g_diagnostics_ref="g",
                     evaluation_id="e", review_ref="r", disposition="PROPOSE_SHADOW", reason="test")
        inputs = [prior, day, model, {}, as_of, 2, 0.8, ["g", "r"], self.clock]
        return Replay(prior=prior, session=day, model=model, table={}, as_of=as_of,
                      slot_minutes=2, threshold=0.8, gate_evidence=["g", "r"],
                      clock=self.clock, verified_digest=digest(canonical(inputs)))

    def test_monday_after_dst(self):
        self.assertTrue(self.replay().windows)
        for bad in (dict(premarket_session="2026-03-06"), dict(as_of="2026-03-09T12:30:14Z"),
                    dict(flag_available_at="2026-03-09T12:30:00.000001Z"),
                    dict(cutoff_at="2026-03-09T13:01:00Z"), dict(as_of=self.session["open_at"])):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.replay(**bad)

    def test_v1_keeps_previous_session_and_rejects_interim(self):
        for cutoff in ("2026-03-08T23:59:00-04:00", "2026-03-06T23:59:00-05:00"):
            self.clock.update(cutoff_at=cutoff, frozen_at=cutoff)
            args = dict(cutoff_at=cutoff, flag_available_at=cutoff, premarket_session="2026-03-06")
            if cutoff.startswith("2026-03-08"):
                self.assertTrue(self.replay(**args).windows)
                with self.assertRaisesRegex(ValueError, "WRONG_PRIOR_DAY"):
                    self.replay(**dict(args, premarket_session="2026-03-09"))
            else:
                with self.assertRaisesRegex(ValueError, "PRIOR_CHECKPOINT"):
                    self.replay(**args)
