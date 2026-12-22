"""Synthetic return checks only. No real instruments, snapshots or score delivery."""
from copy import deepcopy
from math import exp
from statistics import mean, variance
import unittest

from test_segment_baseline import CUTOFF, DATES, numerical_panel, score_inputs
from trading_system.core import canonical, digest
from trading_system.observations import log_bps
from trading_system.run_policy import decision_ref
from trading_system.segment_baseline import fit_segment_baseline
from trading_system.segment_research import fit_window

DAYS = ["2026-02-27", *DATES]


def bar(opening, close):
    return dict(open=opening, high=max(opening, close), low=min(opening, close), close=close, volume=1)


def inputs(ids="abc"):
    # Reconstruct independent numerical prices from the existing arithmetic fixture.
    prices = {s: {DAYS[0]: bar(1., 1.)} for s in ids + "MS"}
    for r in numerical_panel(ids).rows:
        prices[r.instrument_id][r.trading_date] = bar(r.prices[0], r.prices[-1])
    for t, day in enumerate(DATES):
        prices["M"][day] = bar(exp((t % 5)/10000), 1.)
        prices["S"][day] = bar(exp((t % 3)/10000), 1.)
    return dict(bars=prices, groups=dict.fromkeys(ids, "g"), market="M",
                sectors=dict.fromkeys(ids, "S"), window=DAYS, calendar_available_at=CUTOFF)


def formal(panel, score=None):
    return fit_segment_baseline(panel, instrument_id="a", cohort_id="cohort", as_of=CUTOFF,
                                r04_decision_ref=decision_ref("R04"), score_inputs=score)


class Research(unittest.TestCase):
    def test_original_reference_inputs(self):
        # Check exact canonical preimages without pinning platform-dependent floats.
        for panel, score in ((numerical_panel(), None), (numerical_panel(), score_inputs()),
                             (numerical_panel("ab"), None)):
            result = formal(panel, score)
            precision = dict(score_inputs=score, precision=result["precision"],
                             panel=result["panel_digest"], as_of=CUTOFF,
                             instrument_id="a", decision=decision_ref("R04"))
            self.assertEqual(result["precision_audit_ref"], digest(canonical(precision)))
            unsigned = dict(result, fit_report_ref=None)
            self.assertEqual(result["fit_report_ref"],
                             digest(canonical(dict(report=unsigned, close_times=None))))
        singular = formal(numerical_panel(singular=True))
        self.assertEqual(singular["reason"], "UNIDENTIFIED_FACTORS")
        self.assertIsNone(singular["precision_audit_ref"])
        self.assertIsNone(singular["fit_report_ref"])

    def test_estimates_and_precision(self):
        for ids in ("abc", "ab"):
            original = formal(numerical_panel(ids))
            args = inputs(ids)
            before = deepcopy(args)
            out = fit_window(**args)
            self.assertEqual(args, before)
            self.assertEqual(set(out), set(ids))
            r = out["a"]
            self.assertEqual(r["peer_count"], len(ids)-1)
            self.assertEqual(r["warnings"], ["SINGLE_PEER"] if len(ids) == 2 else [])
            for name, param in original["parameters"].items():
                self.assertAlmostEqual(r[name], param["estimate"], places=8)
            self.assertEqual(set(r["precision"]), {"alpha_on_bps", "alpha_id_bps", "sigma_on_bps"})
            for k, audit in r["precision"].items():
                self.assertEqual(audit["multiplier"], 1)
                self.assertAlmostEqual(r[k], audit["weight"]*audit["local"] +
                                       (1-audit["weight"])*audit["prior"])
                self.assertEqual(audit["between_variance"] is None, len(ids) == 2)
            raw = args["bars"]
            def on(s, i):
                return log_bps(raw[s][DAYS[i-1]]["close"], raw[s][DAYS[i]]["open"])
            residuals = [on("a", i)-r["beta_market"]*on("M", i)-r["beta_sector"]*on("S", i)
                         for i in range(15, 22)]
            self.assertAlmostEqual(r["precision"]["alpha_on_bps"]["local"], mean(residuals))
            self.assertAlmostEqual(r["precision"]["sigma_on_bps"]["local"]**2, variance(residuals))
            self.assertAlmostEqual(r["precision"]["alpha_id_bps"]["local"],
                                   mean(t % 6 for t in range(14, 21)))

    def test_self_excluded_and_no_lookahead(self):
        args = inputs()
        expected = fit_window(**args)
        for series in args["bars"].values():
            series["2026-03-31"] = None
            series["2026-02-26"] = bar(100., 90.)
        args["bars"]["EXTRA"] = None
        self.assertEqual(expected, fit_window(**args))
        args["bars"]["a"][DAYS[-1]] = bar(1.2, 1.1)
        changed = fit_window(**args)
        for k in ("beta_market", "beta_sector"):
            self.assertEqual(changed["a"][k], expected["a"][k])
        self.assertNotEqual(changed["a"]["alpha_on_bps"], expected["a"]["alpha_on_bps"])

    def test_bad_clock_gaps_and_scope(self):
        for days in (DAYS[1:], DAYS[::-1], [DAYS[0], *DAYS[:-1]],
                     [*DAYS[:-1], "2026-03-31"], ["2026-02-28", *DATES]):
            with self.assertRaises(ValueError):
                fit_window(**dict(inputs(), window=days))
        with self.assertRaises(ValueError):
            fit_window(**dict(inputs(), calendar_available_at=None))
        for key in ("a", "b", "M", "S"):
            args = inputs()
            del args["bars"][key][DAYS[3]]
            with self.assertRaisesRegex(ValueError, "INCOMPLETE_PANEL"):
                fit_window(**args)
        for change in (dict(adjusted=True), dict(is_gap=True), dict(symbol="b"), dict(low=-1)):
            args = inputs()
            args["bars"]["a"][DAYS[-1]].update(change)
            with self.assertRaises(ValueError):
                fit_window(**args)
        with self.assertRaisesRegex(ValueError, "SECTOR_CONFLICT"):
            fit_window(**dict(inputs(), sectors=dict(a="S", b="Z", c="S")))

    def test_no_free_fit(self):
        with self.assertRaisesRegex(ValueError, "NO_PEERS"):
            fit_window(**inputs("a"))
        args = inputs()
        args["bars"]["S"] = args["bars"]["M"]
        with self.assertRaisesRegex(ValueError, "UNIDENTIFIED_FACTORS"):
            fit_window(**args)
        args = inputs()
        for d in DAYS[-7:]:
            v = args["bars"]["a"][d]["open"]
            args["bars"]["a"][d] = bar(v, v)
        with self.assertRaisesRegex(ValueError, "ZERO_VARIANCE"):
            fit_window(**args)
