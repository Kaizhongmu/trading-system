"""Post-close numerical checks. Anonymous points never enter the live or replay book."""
from copy import deepcopy
from datetime import date, timedelta
from unittest import TestCase

from trading_system.core import instant
from trading_system.runtime.approved_training import _learn
from trading_system.runtime.book import selection
from trading_system.trading_clock import calendar_rows

if __package__:
    from .test_signal_review import example
else:
    from test_signal_review import example


class Training(TestCase):
    def setUp(self):
        schedule = calendar_rows(date(2025, 1, 1), date(2026, 12, 1), available_at="2024-12-31T00:00:00Z")
        self.days = {r["session_date"]: r for r in [r for r in schedule if r["open_at"]][:313]}
        self.panel = {d: [example(d, s, j)] for j, (d, s) in enumerate(self.days.items())}
        self.now = instant(list(self.days.values())[-1]["close_at"]) + timedelta(hours=6)

    def learn(self, rows, weekly=True):
        return _learn(rows, self.days, ["x"], selection("TEST", "MKT", "SEC"), self.now, weekly)

    def test_weekend_candidate_and_embargo(self):
        r = self.learn(self.panel)
        self.assertEqual(r["train_days"], 252)
        self.assertEqual(r["study"]["last_day"], list(self.days)[-2])
        self.assertEqual(set(r["study"]["regimes"]), {"trend", "event", "range"})
        self.assertGreater(r["study"]["regimes"]["trend"]["x"], 1)
        self.assertEqual(r["trials"]["without/x"]["common_sessions"], 60)
        self.assertEqual(len(r["trials"]["without/x"]["folds"]), 6)
        self.assertEqual(r["trials"]["without/x"]["reasons"], [])
        changed = deepcopy(self.panel)
        changed[list(self.days)[-1]][0]["y"] = -999
        self.assertEqual(self.learn(changed)["study_id"], r["study_id"])
        self.assertIsNone(self.learn(self.panel, False)["study"])

    def test_no_replacement_for_missing_flow_cost_or_execution(self):
        for pts in self.panel.values():
            p = pts[0]
            del p["z"]["ofi"]
            p["row"]["features"]["ofi_mode"] = "MISSING"
            p["row"].pop("execution")
            p["cost"] = None
        r = self.learn(self.panel)
        for trial in r["trials"].values():
            self.assertEqual(trial["common_sessions"], 0)
            self.assertEqual(trial["observed"]["market"], 60)
            self.assertEqual(trial["observed"]["ofi"], 0)
            self.assertEqual(trial["observed"]["net"], 0)
            self.assertIn("INSUFFICIENT_COMMON_OOS_DAYS", trial["reasons"])
