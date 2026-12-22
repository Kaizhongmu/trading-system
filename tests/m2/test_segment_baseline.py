"""Numerical probes on opaque keys, never used as run evidence."""
from dataclasses import replace
from math import exp
from statistics import mean, variance
import unittest

from trading_system.cohort import Observation, Panel
from trading_system.core import digest
from trading_system.observations import log_bps
from trading_system.run_policy import decision_ref
from trading_system.segment_baseline import (fit_segment_baseline, segment_review_digest,
                                             verify_segment_baseline)


CUTOFF = "2026-03-30T21:00:00Z"
DATES = tuple(f"2026-03-{d:02}" for d in range(2, 31) if (d - 2) % 7 < 5)


def numerical_panel(ids="abc", singular=False):
    rows = []
    for j, i in enumerate(ids):
        previous = 1.
        for t, day in enumerate(DATES):
            m, s = t % 5, t % 5 if singular else t % 3
            opening = previous * exp((2*m - s + (j + 1)*(t % 4)) / 10000)
            close = opening * exp((t % 6 - j) / 10000)
            on = log_bps(previous, opening), m, s
            intra = log_bps(opening, close), -m, s
            full = log_bps(previous, close), 0, 2*s
            rows.append(Observation(day, i, (opening, max(opening, close),
                                            min(opening, close), close), 1, on, intra, full))
            previous = close
    return Panel("g", "v", CUTOFF, "snapshot", DATES, tuple((i, "active") for i in ids),
                 (), (), tuple(rows), tuple((i, i, digest(i.encode())) for i in ids))


def score_inputs():
    keys = ("barrier", "growth", "profitability", "maturity", "demand_fit", "rule40")
    weights = dict(zip(keys, (.25, .15, .15, .15, .2, .1)))
    score = dict(instrument_id="a", membership="regular", list_version="v",
                 company_snapshot_ref="company", score_version="score", weight_version="weights",
                 mode="effective", effective_session=DATES[-1], scores=dict.fromkeys(keys, 5),
                 rule40_pct=60, rationales=dict.fromkeys(keys, "test"), weights=weights,
                 contributions={k: v*5 for k, v in weights.items()}, missing_fields=[],
                 provisional=False, covered_weight=1, total=5, provisional_interval=None,
                 rank=1, precision_eligible=True)
    day = dict(session_date=DATES[-1], exchange="NYSE", time_zone="America/New_York",
               session_type="regular", open_at="2026-03-30T13:30:00Z",
               close_at="2026-03-30T20:00:00Z", calendar_version="v",
               calendar_source_ref="calendar", available_at="2026-03-30T12:00:00Z",
               previous_session=DATES[-2], next_session="2026-03-31")
    return dict(score=score, effective_day=day, available_at=day["open_at"],
                score_snapshot_ref="score", mapping_version="mapping")


class SegmentTests(unittest.TestCase):
    def setUp(self):
        self.panel = numerical_panel()
        self.args = dict(instrument_id="a", cohort_id="cohort", as_of=CUTOFF,
                         r04_decision_ref=decision_ref("R04"))

    def test_split_and_budget(self):
        r = fit_segment_baseline(self.panel, **self.args)
        self.assertEqual((r["status"], r["peers"]), ("ok", ("b", "c")))
        self.assertEqual((r["common_sessions"], r["common_daily_free_parameters"]), (21, 2))
        self.assertEqual((r["budget"]["effective_sessions"], r["budget"]["daily_free_parameters"]),
                         (7, 0))
        self.assertAlmostEqual(r["precision"]["alpha_id_bps"]["local"],
                               mean(t % 6 for t in range(14, 21)))
        self.assertFalse(r["published"])

    def test_leave_one_out_and_conditional_means(self):
        report = fit_segment_baseline(self.panel, **self.args)
        p = report["parameters"]
        beta_m = p["beta_market"]["estimate"]
        beta_s = p["beta_sector"]["estimate"]
        # The aggregate residual must be orthogonal to both centered factors.
        points = [(mean(row.overnight[0] for row in self.panel.rows
                        if row.trading_date == day and row.instrument_id != "a"), t % 5, t % 3)
                  for t, day in enumerate(DATES)]
        errors = [y - beta_m*m - beta_s*s for y, m, s in points]
        for axis in (1, 2):
            self.assertAlmostEqual(sum((e-mean(errors))*x[axis] for e, x in zip(errors, points)), 0)
        self.assertEqual((report["beta_residual_df"], report["local_sigma_df"]), (18, 6))
        mm, ss = [variance([x[i] for x in points])*20 for i in (1, 2)]
        ms = sum((m-mean(x[1] for x in points))*(s-mean(x[2] for x in points))
                 for _, m, s in points)
        rss = sum((e - mean(errors))**2 for e in errors)
        self.assertAlmostEqual(p["beta_market"]["posterior_variance"],
                               rss / 18 * ss / (mm*ss-ms**2))
        local = [r.overnight[0] - beta_m*r.overnight[1] - beta_s*r.overnight[2]
                 for r in self.panel.rows if r.instrument_id == "a" and r.trading_date >= DATES[-7]]
        sigma = report["precision"]["sigma_on_bps"]
        self.assertAlmostEqual(sigma["local"]**2, variance(local))
        self.assertAlmostEqual(sigma["data_variance"], variance(local)/(2*6))
        self.assertAlmostEqual(report["precision"]["alpha_on_bps"]["prior"], mean(errors))
        for k, v in report["precision"].items():
            self.assertAlmostEqual(p[k]["estimate"], v["local"]*v["weight"]
                                   + v["prior"]*(1-v["weight"]))
            self.assertAlmostEqual(p[k]["estimate"]-v["local"], v["shrinkage"])

    def test_score_once(self):
        data = score_inputs()
        r = fit_segment_baseline(self.panel, score_inputs=data, **self.args)
        base = fit_segment_baseline(self.panel, **self.args)
        for key, v in r["precision"].items():
            self.assertEqual(base["precision"][key]["data_variance"], v["data_variance"])
            self.assertAlmostEqual(r["parameters"][key]["posterior_variance"],
                                   1 / (1/v["prior_variance"] + 1.2/v["data_variance"]))
        self.assertEqual(base["parameters"]["beta_market"], r["parameters"]["beta_market"])
        with self.assertRaisesRegex(ValueError, "FUTURE_SCORE"):
            fit_segment_baseline(self.panel, **self.args,
                                 score_inputs=dict(data, available_at="2026-03-31T00:00:00Z"))

    def test_incomplete_or_unidentified(self):
        for panel, reason in ((numerical_panel("a"), "NO_PEERS"),
                              (numerical_panel("ab"), "SINGLE_PEER"),
                              (numerical_panel(singular=True), "UNIDENTIFIED_FACTORS"),
                              (replace(self.panel, rows=self.panel.rows[1:]), "INCOMPLETE_PANEL"),
                              (replace(self.panel, rows=(), dates=()), "SESSION_WINDOW")):
            r = fit_segment_baseline(panel, **self.args)
            self.assertEqual((r["status"], r["reason"]), ("degraded", reason))
            if reason != "SINGLE_PEER":
                self.assertIsNone(r["parameters"])

    def test_clock_decision_and_vector_scope(self):
        for args in (dict(r04_decision_ref=" "), dict(r04_decision_ref="wrong"),
                     dict(as_of="2026-03-30T19:00:00Z"), dict(instrument_id="x")):
            with self.assertRaises(ValueError):
                fit_segment_baseline(self.panel, **dict(self.args, **args))
        early = "2026-03-30T19:00:00Z"
        with self.assertRaisesRegex(ValueError, "FUTURE_CLOSE"):
            fit_segment_baseline(replace(self.panel, as_of=early), **dict(self.args, as_of=early))
        first, *rest = self.panel.rows
        for rows in ((first, first, *rest),
                     (first, replace(rest[0], overnight=rest[0].full_day), *rest[1:]),
                     (replace(first, intraday=(0, 1, 1), full_day=(0, 1, 1)), *rest)):
            with self.assertRaises(ValueError):
                fit_segment_baseline(replace(self.panel, rows=rows), **self.args)

    def test_replay_rejects_substitution_even_if_rebound(self):
        data = score_inputs()
        report = fit_segment_baseline(self.panel, score_inputs=data, **self.args)
        har = dict(rv_basis="RV_5MIN", rv_1_bps2=1, rv_5_bps2=1, rv_22_bps2=1,
                   variance_share_ref="share", window_audit_ref="audit")
        keys = ("instrument_id", "category_id", "list_version", "cohort_id", "window_start",
                "window_end", "observed_sessions", "r04_decision_ref", "fit_report_ref",
                "precision_audit_ref", "score_weighting")
        payload = dict({k: report[k] for k in keys}, baseline_id="baseline", har=har,
                       endogeneity_report_ref="endo", change_report_ref="change",
                       **report["parameters"], **report["budget"])
        refs = {"snapshot", "cohort", "share", "audit", "endo", "change", "mapping", "score",
                "company", decision_ref("R04"), report["fit_report_ref"], report["precision_audit_ref"]}
        pin = segment_review_digest(payload, panel=self.panel, as_of=CUTOFF, score_inputs=data)
        args = dict(self.args, panel=self.panel, har=har, verified_refs=refs,
                    reviewed_digest=pin, score_inputs=data)
        self.assertEqual(verify_segment_baseline(payload, **args), report)
        for ref in refs:
            with self.assertRaisesRegex(ValueError, "BASELINE_REFS"):
                verify_segment_baseline(payload, **dict(args, verified_refs=refs - {ref}))
        for change in (dict(alpha_id_bps=payload["alpha_on_bps"]), dict(effective_bars=1),
                       dict(score_weighting=dict(payload["score_weighting"], multiplier=1))):
            tampered = dict(payload, **change)
            rebound = segment_review_digest(tampered, panel=self.panel, as_of=CUTOFF,
                                             score_inputs=data)
            with self.assertRaisesRegex(ValueError, "BASELINE_REPLAY"):
                verify_segment_baseline(tampered, **dict(args, reviewed_digest=rebound))
        with self.assertRaisesRegex(ValueError, "BASELINE_REVIEW_MISMATCH"):
            verify_segment_baseline(dict(payload, baseline_id="another"), **args)
        changed = replace(self.panel, rows=(replace(self.panel.rows[0], volume=2),
                                            *self.panel.rows[1:]))
        with self.assertRaisesRegex(ValueError, "BASELINE_REPLAY"):
            verify_segment_baseline(payload, **dict(args, panel=changed))
