"""Arithmetic fixtures for chronology, bounds and pooling. No trading records."""
from datetime import date
from math import cos, exp, log, sin
from statistics import fmean, variance
import unittest

from trading_system.closed_training import _PROTOCOL, _source, _train, fit
from trading_system.core import canonical, digest
from trading_system.trading_clock import calendar_rows


class ClosedTrainingChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rows = calendar_rows(date(2025, 7, 1), date(2025, 12, 31),
                             available_at="2025-01-01T00:00:00Z")
        cls.sessions = [r for r in rows if r["open_at"]][-86:]
        cls.days = [r["session_date"] for r in cls.sessions]
        cls.prices = {k: {d: exp(.01 * (sin(i * k) + cos(i * k / 3.)))
                          for i, d in enumerate(cls.days)}
                      for k in range(1, 5)}
        cls.prices = {str(k): v for k, v in cls.prices.items()}

    def run_fit(self, closes=None, days=None, cutoff=None):
        return _train(closes or self.prices, {"1": "A", "2": "A"}, "3",
                      {"1": "4", "2": "4"}, days or self.sessions,
                      cutoff or self.sessions[-1]["close_at"])

    def test_folds_purge_gap_and_no_issuance(self):
        report = self.run_fit()
        self.assertEqual(report["development"]["days"], 2)
        self.assertEqual(report["gap"], self.days[25])
        self.assertEqual(report["validation"]["days"], 60)
        self.assertEqual(report["validation"]["observations"], 120)
        self.assertEqual([f["days"] for f in report["folds"]], [10]*6)
        self.assertEqual(report["latest_fit"]["through"], self.days[-1])
        for i, row in enumerate(report["validation_rows"], 26):
            self.assertEqual(row["model"]["start"], self.days[i-23])
            self.assertEqual(row["model"]["through"], self.days[i-2])
            self.assertEqual(row["embargo"], self.days[i-1])
            self.assertEqual(row["day"], self.days[i])
        for k in ("adjusted", "point_in_time", "eligible", "production_changed", "released"):
            self.assertIs(report[k], False)
        self.assertEqual(report["day_credit"], 0)

    def test_shrunk_scale_and_mean_recomputed(self):
        first = self.run_fit()["validation_rows"][0]
        m = first["model"]["estimates"]["1"]
        self.assertEqual(m["warnings"], ["SINGLE_PEER", "RAW_CLOSE"])

        def series(key, n):
            x = [log(self.prices[key][d]) for d in self.days[24-n:25]]
            return [10000*(b-a) for a, b in zip(x, x[1:])]

        p, x = series("2", 21), series("1", 7)
        mp, mx = variance(p)/21, variance(x)/7
        sp, sx = variance(p)/40, variance(x)/12
        self.assertAlmostEqual(m["mean_weight"], mp/(mp+mx))
        self.assertAlmostEqual(m["mean_bps"], (mx*fmean(p)+mp*fmean(x))/(mp+mx))
        self.assertAlmostEqual(m["scale_weight"], sp/(sp+sx))
        self.assertAlmostEqual(m["sigma_bps"], (sx*variance(p)**.5+sp*variance(x)**.5)/(sp+sx))
        self.assertNotEqual(m["sigma_bps"], variance(x)**.5)
        label = first["labels"]["1"]
        self.assertAlmostEqual(label["delta"],
                               (label["actual_bps"]**2-label["error_bps"]**2)/(2*m["sigma_bps"]**2))

    def test_embargo_label_and_future_do_not_enter_fit(self):
        clean = self.run_fit()["validation_rows"][0]
        for index in (25, 26, 27):
            changed = {s: dict(p) for s, p in self.prices.items()}
            for s, p in changed.items():
                p[self.days[index]] *= 1.001 ** int(s)
            row = self.run_fit(changed)["validation_rows"][0]
            self.assertEqual(clean["model"], row["model"])
            self.assertEqual(clean == row, index == 27)

    def test_missing_duplicate_incomplete_and_short(self):
        changed = {s: dict(p) for s, p in self.prices.items()}
        changed["1"].pop(self.days[4])
        with self.assertRaisesRegex(ValueError, "TRAIN_PANEL"):
            self.run_fit(changed)
        for bad in (self.sessions[:-2], self.sessions + self.sessions[-1:]):
            with self.assertRaisesRegex(ValueError, "TRAIN_SESSIONS"):
                self.run_fit(days=bad)
        with self.assertRaisesRegex(ValueError, "UNFINISHED_SESSION"):
            self.run_fit(cutoff=self.sessions[-1]["open_at"])
        with self.assertRaisesRegex(ValueError, "NO_CLOSED_FIT"):
            self.run_fit(dict(self.prices, **{"4": self.prices["3"]}))

    def test_frozen_protocol_prefix_and_cutoff(self):
        stamp = "2025-01-02T22:00:00Z"
        row = dict(kind="source_run", recorded_at=stamp, data={"a": 42})
        pin = digest(canonical(row))
        pre = dict(_PROTOCOL, locked_at=stamp, history_reference=pin, anchor=dict(count=1, head=pin))
        later = dict(kind="source_run", recorded_at="2025-01-03T22:00:00Z", data={"a": 10})
        self.assertEqual(_source([row, later], pre), row["data"])
        for bad in (dict(pre, embargo=0), dict(pre, prior_score_multiplier=True),
                    dict(pre, anchor=dict(count=True, head=pin)),
                    dict(pre, history_reference=""), dict(pre, locked_at="2025-01-01T22:00:00Z")):
            with self.assertRaises(ValueError):
                _source([row, later], bad)
        with self.assertRaisesRegex(ValueError, "TRAIN_ANCHOR"):
            _source([later], pre)
        with self.assertRaisesRegex(ValueError, "TRAIN_PIN"):
            fit(book=None, anchor=None, pre_path=None, pre_pin=None, plan_path=None, history_root=None)


if __name__ == "__main__":
    unittest.main()
