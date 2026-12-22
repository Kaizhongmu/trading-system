"""Synthetic six-minute training and exclusion checks. No network or private archive."""
from copy import deepcopy
from io import StringIO
from unittest import TestCase
from unittest.mock import patch

from trading_system import history_fit as fit
from trading_system.core import ET, canonical, digest, instant
from trading_system.history_calendar import evaluation_sessions
from trading_system.observations import log_bps
from trading_system.slots import MINUTE, slot_schedule

STAMP = "2025-01-02T15:00:00Z"


def tape(s):
    start = instant(s["open_at"]).astimezone(ET)
    count = (instant(s["close_at"])-start)//MINUTE
    return [dict(date=s["session_date"], start_at=(start+i*MINUTE).isoformat(),
                 end_at=(start+(i+1)*MINUTE).isoformat(), open=100., high=110., low=90.,
                 close=100.+(i % 13)/10, volume=1000) for i in range(count)]


class Panel:
    symbols = ("AA", "BB", "CC", "DD")

    def __init__(self, sessions):
        self.days = [s["session_date"] for s in sessions]
        self.offset = 0

    def daily(self, symbol):
        return [dict(date=d) for d in self.days]

    def minutes(self, symbol, day, *, close):
        n = self.days.index(day)
        if symbol == "DD" and n > 79:
            return dict(complete=False, bars=[], missing=["absent"])
        if symbol == "CC" and n == 2:
            return dict(complete=False, bars=[None], missing=["missing"])
        signal = n + (self.offset if n > 100 else 0)
        return dict(complete=True, bars=[signal] * (390 if close == "16:00" else 210), missing=[])


def vector(bars, session, grid, index):
    value = bars[0]
    if value == 100:
        raise AssertionError("embargo input reached estimator")
    x = (value % 3, index, value % 5, value % 7)
    return [(session["session_date"], grid[14], index, x, value % 3 + value / 100)]


class Fit(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sessions = [s for s in evaluation_sessions(available_at=STAMP) if s["open_at"]]

    def test_prefix_and_horizon(self):
        half = next(s for s in self.sessions if s["session_type"] == "early_close")
        grid = slot_schedule(half, slot_minutes=2, as_of=STAMP)
        raw = tape(half)
        rows = fit._examples(raw, half, grid, 0)
        self.assertEqual(len(rows), 88)
        self.assertEqual(rows[0][1], grid[14])
        self.assertEqual(rows[-1][1], grid[-1])
        self.assertEqual(rows[0][-1], log_bps(raw[29]["close"], raw[35]["close"]))
        raw[35]["close"] = 107.
        changed = fit._examples(raw, half, grid, 0)
        self.assertEqual(changed[0][:4], rows[0][:4])
        self.assertNotEqual(changed[0][-1], rows[0][-1])
        for bad in (raw[:18]+raw[19:], raw[::-1], [dict(raw[0], adj_close=1)] + raw[1:],
                    raw[:35]+[dict(raw[35], halt_status="halted")]+raw[36:]):
            with self.assertRaises(ValueError):
                fit._examples(bad, half, grid, 0)

    @patch.object(fit, "_examples", side_effect=vector)
    def test_frozen_partition_and_coverage(self, _):
        panel = Panel(self.sessions)
        report = fit._experiment(panel, self.sessions)
        self.assertEqual(report["train"]["calendar_days"], 100)
        self.assertEqual(report["train"]["incomplete_symbol_days"], 1)
        self.assertEqual(report["train"]["absent_symbol_days"], 20)
        self.assertEqual(report["fit_rows"], 379)
        self.assertEqual(report["embargo"]["calendar_days"], 1)
        self.assertEqual(report["embargo"]["observations"], 0)
        self.assertEqual(report["validation"]["observations"], 78)
        self.assertEqual(report["validation"]["joint_complete_days"], 0)
        self.assertEqual(report["metrics"]["evaluated_days"], 26)
        self.assertEqual(report["metrics"]["validation_shortfall"], 34)
        self.assertEqual(report["model_sha256"], digest(canonical(report["model"])))
        self.assertEqual(report, fit._experiment(panel, self.sessions))
        panel.offset = 200
        shifted = fit._experiment(panel, self.sessions)
        self.assertEqual(shifted["model"], report["model"])
        self.assertNotEqual(shifted["metrics"], report["metrics"])
        with self.assertRaises(ValueError):
            fit._experiment(panel, self.sessions[::-1])
        panel.symbols += ("OTHER",)
        with self.assertRaises(ValueError):
            fit._experiment(panel, self.sessions)

    def test_training_day_minimum_and_constant_input(self):
        rows = [(i, 0, 0, (i % 2, i % 3, i % 4, i % 6), i % 2) for i in range(60)]
        with self.assertRaisesRegex(ValueError, "INSUFFICIENT_TRAINING_DAYS"):
            fit._fit(rows[:59]*10)
        with self.assertRaisesRegex(ValueError, "FIT_SCALE"):
            fit._fit([(i, 0, 0, (1, 1, 1, 1), 1) for i in range(60)])
        model = fit._fit(rows)
        self.assertGreater(model["weights_bps"][0], 0)
        self.assertLess(fit._metrics(model, rows)["model"]["rmse_bps"], 0.1)

    def test_embargo_and_cross_boundary_purge(self):
        a, b, c = self.sessions[:3]
        stamp = instant(a["close_at"])
        first, last = instant(c["open_at"]), instant(c["close_at"])
        days = [r["session_date"] for r in (a, b, c)]
        rows = {days[0]: [("cross", stamp, first+MINUTE, first+MINUTE),
                          ("late", stamp-MINUTE, stamp, first)],
                days[1]: [("gap", stamp, stamp, stamp)]}
        out = fit.training._partition(rows, days, 2, stamp, first, last, 1)
        self.assertEqual(out, dict(purged=("cross",), immature=("late",), embargoed=("gap",), train=()))

    def test_output_digest_includes_newline(self):
        report = dict(data=1)
        for end, status in ((b"\n", 0), (b"", 1)):
            stream = StringIO("a"*64+"\n"+digest(canonical(report)+end)+"\n")
            with patch.object(fit, "evaluate", return_value=deepcopy(report)), \
                    patch("sys.argv", ["fit", "--verify", "archive"]), \
                    patch("sys.stdin", stream), patch("sys.stdout", StringIO()), patch("sys.stderr", StringIO()):
                self.assertEqual(fit.main(), status)
