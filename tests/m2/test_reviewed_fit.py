"""Boundary and algebra probes, never a signed run or a financial dataset."""
from dataclasses import replace
from datetime import date
import unittest

from trading_system.baseline import VarianceDay
from trading_system.cohort import review_digest
from trading_system.core import canonical, digest
from trading_system.part1 import _weekly_review
from trading_system.reviewed_fit import (build_baseline, cohort_parameters, verify_weekly,
                                         weekly_input_digest)
from trading_system.run_policy import decision_ref, overlay
from trading_system.segment_baseline import segment_review_digest
from trading_system.trading_clock import calendar_rows
from test_segment_baseline import CUTOFF, numerical_panel


def inputs():
    panel = numerical_panel()
    calendar = calendar_rows(date(2026, 2, 27), date(2026, 3, 30),
                             available_at="2026-02-26T12:00:00Z")
    levels = [VarianceDay("a", d["session_date"], "RV_5MIN", i + 1, d["close_at"],
                          "basis", "venue", "unit") for i, d in enumerate(calendar) if d["close_at"]]
    args = dict(sessions=calendar, days=levels, har_args=dict(basis="RV_5MIN",
                variance_share_ref="share", window_audit_ref="window"))
    weights = dict(a=.4, b=.3, c=.3)
    group = dict(cohort_id="g1", fit_report_ref="fit", uncertainty_ref="sd",
                 exclusions_ref="ex", review_ref="review",
                 **cohort_parameters(panel, weights=weights))
    settings = dict(panel=panel, weights=weights, segment="overnight", variance_ddof=1)
    prior = dict(weights=weights, segment="overnight", variance_ddof=1,
                 verified_refs={"fit", "sd", "ex", "review"},
                 reviewed_digest=review_digest(group, **settings))
    out = build_baseline(panel=panel, instrument_id="a", cohort_id="g1", baseline_id="b1",
                         endogeneity_report_ref="check", change_report_ref="change", **args)
    stock = out["payload"]
    refs = {"snapshot", "g1", "share", "window", "change", "check", decision_ref("R04"),
            stock["fit_report_ref"], stock["precision_audit_ref"]}
    review = dict(verified_refs=refs, reviewed_digest=segment_review_digest(
        stock, panel=panel, as_of=CUTOFF, close_times={}))
    return dict(panel=panel, group=group, baseline=stock, responses=[], cohort_audit=prior,
                baseline_review=review, input_digest=weekly_input_digest(**args),
                event_reviews={}, **args)


class WeeklyTests(unittest.TestCase):
    def test_identity_and_scope(self):
        fields = ("R01", "R02", "R04", "T07", "T09", "T14", "S22")
        self.assertEqual(len(set(map(decision_ref, fields))), len(fields))
        self.assertEqual(overlay()["mode"], "shadow")
        with self.assertRaisesRegex(ValueError, "UNKNOWN_RULE"):
            decision_ref("formal")

    def test_complete_replay_and_substitution(self):
        a = inputs()
        value = verify_weekly(**a)
        args = dict(group=a["group"], stock=a["baseline"], curves={}, panel_as_of=CUTOFF,
                    cohort_digest=a["cohort_audit"]["reviewed_digest"],
                    baseline_as_of=CUTOFF, weekly_review=dict(input_digest=a["input_digest"],
                                                              reviewed_digest=value))
        self.assertEqual(_weekly_review(**args), value)
        for change in (dict(baseline_as_of="2026-03-30T21:01:00Z"),
                       dict(stock=dict(a["baseline"], baseline_id="next")),
                       dict(weekly_review=dict(input_digest=digest(b"other"), reviewed_digest=value))):
            with self.assertRaises(ValueError):
                _weekly_review(**dict(args, **change))
        self.assertNotIn(b"residual_bps", canonical(a["baseline"]))

    def test_earlier_variance_path_change_even_with_equal_means(self):
        a = inputs()
        first, second = a["days"][:2]
        a["days"][:2] = [replace(first, bps2=second.bps2), replace(second, bps2=first.bps2)]
        with self.assertRaisesRegex(ValueError, "WEEKLY_INPUT"):
            verify_weekly(**a)

    def test_rebound_beta_still_must_recompute(self):
        a = inputs()
        a["group"]["beta_market"] += 1
        a["cohort_audit"]["reviewed_digest"] = review_digest(
            a["group"], panel=a["panel"], weights=a["cohort_audit"]["weights"],
            segment="overnight", variance_ddof=1)
        with self.assertRaisesRegex(ValueError, "COHORT_REPLAY"):
            verify_weekly(**a)

    def test_unmatched_event(self):
        a = inputs()
        a["event_reviews"]["extra"] = {}
        with self.assertRaisesRegex(ValueError, "WEEKLY_RESPONSE_SET"):
            verify_weekly(**a)

    def test_nonstandard_calendar(self):
        a = inputs()
        a["sessions"][0]["next_session"] = a["sessions"][0]["session_date"]
        a["input_digest"] = weekly_input_digest(**{k: a[k] for k in ("days", "sessions", "har_args")})
        with self.assertRaisesRegex(ValueError, "WEEKLY_CALENDAR"):
            verify_weekly(**a)
