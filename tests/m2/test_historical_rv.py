"""Synthetic prices only. No archive or network access."""
from datetime import date, datetime, time, timedelta
from math import exp, fsum
import unittest

from trading_system.core import ET
from trading_system.historical_rv import evaluate_history
from trading_system.trading_clock import calendar_rows


AT = "2026-01-05T12:00:00Z"


class Synthetic:
    first_day, last_day = "2025-01-01", "2025-12-31"
    symbols = ("FAKE",)

    def __init__(self):
        self.calls = []
        self.gap = self.flat = self.bad = None

    def minutes(self, symbol, day, *, close):
        self.calls.append(day)
        cursor = datetime.combine(date.fromisoformat(day), time(9, 30), ET)
        price = 100 + len(self.calls)
        step = 0 if self.flat == day else len(self.calls)
        bars, missing = [], []
        for i in range(210 if close == "13:00" else 390):
            start = cursor.isoformat()
            cursor += timedelta(minutes=1)
            if day == self.gap and i == 2:
                missing.append(start)
                continue
            if day == self.bad and i == 2:
                start = bars[0]["start_at"]
            bars.append(dict(date=day, start_at=start, end_at=cursor.isoformat(),
                             open=price if not i else 1,
                             close=price * exp(step * (i + 1) / 50000)))
        return dict(bars=bars, complete=not missing, missing=missing)


class HistoricalTests(unittest.TestCase):
    def setUp(self):
        self.sessions = calendar_rows(date(2025, 2, 3), date(2025, 3, 21), available_at=AT)
        self.opened = [r for r in self.sessions if r["open_at"]]

    def evaluate(self, sample, cutoff=None, sessions=None, at=AT):
        return evaluate_history(sample, "FAKE", self.sessions if sessions is None else sessions,
                                cutoff=cutoff or self.opened[-1]["close_at"], evaluated_at=at)

    def test_exact_close_and_trailing_levels(self):
        sample = Synthetic()
        report = self.evaluate(sample, self.opened[21]["close_at"])
        self.assertEqual(sample.calls, [s["session_date"] for s in self.opened[:22]])
        self.assertFalse(report["eligible"] or report["point_in_time"])
        self.assertIsNone(report["days"][-2]["har_inputs"])
        self.assertAlmostEqual(report["days"][0]["rv_5min_bps2"], 78)
        for n in (1, 5, 22):
            self.assertAlmostEqual(report["har_inputs"][f"rv_{n}_bps2"],
                                   78 * sum(x*x for x in range(23-n, 23)) / n)
        self.assertEqual(len(report["profile_30m"]), 13)
        self.assertAlmostEqual(fsum(report["profile_30m"]), 1)
        for share in report["profile_30m"]:
            self.assertAlmostEqual(share, 1 / 13)
        self.assertEqual(report["days"], self.evaluate(Synthetic())["days"][:22])

    def test_profile_normalizes_before_averaging(self):
        class Concentrated(Synthetic):
            def minutes(self, *args, **kwargs):
                data = super().minutes(*args, **kwargs)
                bars = data["bars"]
                for i, bar in enumerate(bars):
                    # One high-variance day moves only in the last bucket.
                    last = len(self.calls) == 22
                    jump = (100 if last else 1) if i >= (360 if last else 0) else 0
                    bar["close"] = bars[0]["open"] * exp(jump / 10000)
                return data

        report = self.evaluate(Concentrated(), self.opened[21]["close_at"])
        shares = report["profile_30m"]
        self.assertAlmostEqual(shares[0], 21 / 22)
        self.assertEqual(shares[1:-1], [0] * 11)
        self.assertAlmostEqual(shares[-1], 1 / 22)

    def test_gap_resets_entire_window(self):
        sample = Synthetic()
        sample.gap = self.opened[2]["session_date"]
        rows = self.evaluate(sample)["days"]
        self.assertIsNone(rows[2]["rv_5min_bps2"])
        self.assertEqual(rows[2]["minutes_missing"], 1)
        self.assertIsNone(rows[23]["har_inputs"])
        self.assertEqual(rows[23]["blockers"], ["MISSING_MINUTES"])
        self.assertIsNotNone(rows[24]["profile_30m"])

    def test_zero_is_observed_but_cannot_normalize(self):
        sample = Synthetic()
        sample.flat = self.opened[-1]["session_date"]
        report = self.evaluate(sample)
        self.assertEqual(report["har_inputs"]["rv_1_bps2"], 0)
        self.assertIsNone(report["profile_30m"])
        self.assertEqual(report["blockers"], ["ZERO_RV_PROFILE"])

    def test_short_session(self):
        calendar = calendar_rows(date(2025, 6, 2), date(2025, 7, 3), available_at=AT)
        report = self.evaluate(Synthetic(), "2025-07-03T17:00:00Z", calendar)
        self.assertAlmostEqual(report["har_inputs"]["rv_1_bps2"], 42 * len(report["days"])**2)
        self.assertIsNone(report["profile_30m"])
        self.assertEqual(report["blockers"], ["HALF_DAY_PROFILE"])
        prior = self.evaluate(Synthetic(), "2025-07-03T16:59:59Z", calendar)
        self.assertEqual(report["days"][:-1], prior["days"])

    def test_invalid_clock_and_calendar(self):
        sample = Synthetic()
        self.assertEqual(self.evaluate(sample, self.opened[0]["open_at"])["days"], [])
        self.assertFalse(sample.calls)
        for args in (dict(at="2025-01-01T00:00:00Z"), dict(at="2026-01-04T00:00:00Z"),
                     dict(sessions=self.sessions[:-1]), dict(cutoff="2025-03-21T16:00:00-05:00"),
                     dict(sessions=self.sessions[:2] + self.sessions[3:])):
            with self.assertRaises(ValueError):
                self.evaluate(Synthetic(), **args)
        sample.bad = self.opened[0]["session_date"]
        with self.assertRaisesRegex(ValueError, "MINUTE_START"):
            self.evaluate(sample)
