"""RT10. Only exchange-calendar dates and isolated synthetic transformations."""
from datetime import date, timedelta
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system.core import canonical, decode, instant
from trading_system.runtime.book import Book
from trading_system.runtime.clock import SCHEDULE_NOTICE, calendar
from trading_system.runtime.inputs import Feed
from trading_system.runtime.signal_training import folds, standardize
from trading_system.runtime.warmup import plan
from trading_system.runtime.workspace import initialization
from trading_system.trading_clock import calendar_rows

FIRST = "2026-12-11"
LEFT = "2025-01-01"


class Warmup(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dates = calendar_rows(date(2025, 1, 1), date(2027, 12, 31), available_at=SCHEDULE_NOTICE)
        cls.days = {r["session_date"]: r for r in cls.dates if r["open_at"] and r["session_date"] < FIRST}

    def make_plan(self, start=FIRST, received=LEFT, minute=LEFT, dates=None, **settings):
        return plan(
            settings,
            self.dates if dates is None else dates,
            first=start,
            received_from=received,
            minute_from=minute,
        )

    def test_rt10_old_333_discards_possible_continuous_folds(self):
        result = self.make_plan(dates=calendar(FIRST, "2026-12-24"))
        self.assertEqual(decode(canonical(result)), result)
        self.assertEqual(result["trading_credit"], 0)
        self.assertEqual((result["floor"], result["first"], result["minute_from"]), (LEFT,) * 3)
        self.assertEqual(result["eligible_sessions"], 487)
        self.assertEqual(result["by_duration"]["390"]["minute_upper_bound"], 483)
        self.assertEqual(result["by_duration"]["210"]["minute_upper_bound"], 4)
        self.assertEqual(
            result["by_duration"]["210"]["raw_shortfall_at_least"],
            {"binary": 16, "continuous": 248, "volume_ratio": 268},
        )
        self.assertEqual(result["required_sessions"], 600)
        self.assertEqual(result["shortfall_at_least"]["calendar"], 113)
        self.assertIn("CALENDAR_PREFIX_SHORT", result["gaps"])
        detail = result["breakdown"]
        self.assertEqual(detail["full_window_lower_bound"], 20 + 252 + 252 + 1 + 60)
        self.assertEqual(detail["first_aligned_full_window"], 280 + 252 + 1 + 60)
        self.assertEqual(detail["retained_raw_span"], 273)
        self.assertEqual(detail["reserved_folds"], 7)
        self.assertEqual(detail["incomplete_tail"], 4)
        old = self.make_plan(minute=list(self.days)[-333])
        self.assertEqual(old["prefix_upper_bounds"]["minute_sessions"], 333)
        for key, before, after in (("continuous", 9, 159), ("volume_ratio", 0, 139)):
            self.assertEqual(old["folds"]["capacity"][key]["oos_upper_bound"], before)
            self.assertEqual(result["folds"]["capacity"][key]["oos_upper_bound"], after)
        self.assertEqual(old["folds"]["capacity"]["binary"]["oos_upper_bound"], 229)

    def test_standardizer_boundaries_include_volume_history_once(self):
        # Three same-offset buckets let the production Fourier fit run.
        rows = [r for r in self.dates if r["session_type"] == "regular"][:273]
        days = {r["session_date"]: r for r in rows}
        inputs = {
            day: {
                slot: dict(
                    ready=instant(r["close_at"]),
                    transform_at=instant(r["open_at"]) - timedelta(seconds=1),
                    raw=dict(volume=100 + i % 11 + slot, price=(i + slot) % 11, flag=i % 2 == 0),
                )
                for slot in (0, 5, 10)
            }
            for i, (day, r) in enumerate(days.items())
        }
        panel, _ = standardize(days, inputs, 6, ["volume_ratio", "price", "flag"], fit=True)
        earliest = self.make_plan()["breakdown"]["same_duration_prefix"]
        self.assertEqual(earliest, {"binary": 20, "continuous": 252, "volume_ratio": 272})
        for kind, name in (("binary", "flag"), ("continuous", "price"), ("volume_ratio", "volume_ratio")):
            found = next(i for i, points in enumerate(panel.values()) if name in points[0]["z"])
            self.assertEqual(earliest[kind], found)

    def test_calendar_anchor_tail_and_trial_gate(self):
        result = self.make_plan()
        actual = list(folds(dict.fromkeys(self.days, ()), self.days))
        self.assertEqual(result["folds"]["complete"], len(actual))
        self.assertEqual(result["folds"]["first_test"], actual[0]["test_dates"][0])
        self.assertEqual(result["folds"]["last_test"], actual[-1]["test_dates"][-1])
        short = self.make_plan(start=list(self.days)[312])
        ready = self.make_plan(start=list(self.days)[313])
        self.assertEqual(short["folds"]["complete"], 5)
        self.assertIn("S31_S34_PREFIX_SHORT", short["gaps"])
        self.assertEqual(short["folds"]["capacity"]["binary"]["oos_upper_bound"], 0)
        self.assertEqual(ready["folds"]["complete"], 6)
        self.assertEqual(ready["folds"]["capacity"]["binary"]["oos_upper_bound"], 60)
        self.assertEqual(ready["folds"]["capacity"]["continuous"]["oos_upper_bound"], 0)
        self.assertNotIn("S34_BINARY_SHORT", ready["gaps"])
        self.assertIn("S34_CONTINUOUS_SHORT", ready["gaps"])

    def test_late_minute_start_is_independent_of_news_prefix(self):
        result = self.make_plan(received="2026-11-22", minute="2026-11-27")
        self.assertEqual(result["first"], "2026-11-22")
        self.assertEqual(result["minute_from"], "2026-11-27")
        self.assertEqual(result["by_duration"]["390"]["minute_upper_bound"], 9)
        self.assertEqual(result["by_duration"]["210"]["minute_upper_bound"], 1)
        self.assertEqual(result["eligible_sessions"], 13)
        self.assertEqual(result["prefix_upper_bounds"]["minute_sessions"], 10)
        self.assertEqual(result["folds"]["capacity"]["binary"]["transformed_upper_bound"], 0)

    def test_left_edge_missing_and_deployment_date_are_not_history(self):
        empty = self.make_plan(start=LEFT, received="2024-12-01", minute="2024-12-01")
        self.assertEqual(empty["floor"], LEFT)
        self.assertEqual(empty["prefix_upper_bounds"]["calendar_sessions"], 0)
        self.assertIsNone(empty["first"])
        self.assertIsNone(empty["minute_from"])
        self.assertIsNone(empty["folds"]["anchor"])
        self.assertIn("RECEIPTS_BEFORE_CALENDAR", empty["gaps"])
        result = self.make_plan(received=FIRST, minute="2026-12-14")
        self.assertIsNone(result["first"])
        self.assertIsNone(result["minute_from"])
        self.assertEqual(result["eligible_sessions"], 0)
        self.assertIn("NO_RECEIVED_PREFIX", result["gaps"])
        self.assertIn("NO_MINUTE_PREFIX", result["gaps"])
        self.assertEqual(result, self.make_plan(received=None, minute=None))
        self.assertEqual(self.make_plan(minute=None)["prefix_upper_bounds"]["minute_sessions"], 0)

    def test_bound_long_calendar_without_losing_rare_early_closes(self):
        result = self.make_plan(start="2027-12-31")
        self.assertNotIn("CALENDAR_PREFIX_SHORT", result["gaps"])
        self.assertGreater(result["floor"], LEFT)
        self.assertEqual(result["floor"], "2025-07-03")
        self.assertEqual(result["by_duration"]["210"]["minute_upper_bound"], 6)
        self.assertEqual(result["prefix_upper_bounds"]["retained_sessions"], result["required_sessions"])
        self.assertIn("BINARY_210_PREFIX_SHORT", result["gaps"])
        self.assertNotIn("BINARY_390_PREFIX_SHORT", result["gaps"])
        self.assertEqual(result["folds"]["anchor"], next(iter(self.days)))

    def test_largest_market_window_gets_prior_beta_and_following_day(self):
        result = self.make_plan(research={"beta_days": 120, "match_days": 504})
        self.assertEqual(result["required_sessions"], 504 + 120 + 1)
        self.assertIn("MARKET_PREFIX_SHORT", result["gaps"])
        with self.assertRaisesRegex(ValueError, "RESEARCH_DAYS"):
            self.make_plan(research={"match_days": True})

    def test_workspace_uses_receipt_dates_and_excludes_deployment_midnight(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        book = Book(folder.name, "fixture")
        self.addCleanup(book.close)
        feed = Feed(book)
        sample = dict(
            fixture=True, symbol="TEST", source="unit", open=2, close=2, low=1, high=3, volume=1
        )
        feed.put(dict(sample, kind="daily", day="2025-01-02", available_at="2025-02-01T05:00:00Z"))
        feed.put(
            dict(
                sample,
                kind="minute",
                day="2026-11-27",
                start="2026-11-27T14:30:00Z",
                end="2026-11-27T14:31:00Z",
                available_at="2026-11-30T05:00:00Z",
            )
        )
        feed.put(dict(sample, kind="daily", day="2026-12-10", available_at="2026-12-11T05:00:00Z"))
        report = initialization(feed, {}, FIRST, "2026-12-24")
        self.assertEqual(report["receipts"], {"daily": 1, "minute": 1})
        self.assertEqual(report["first"], "2025-02-01")
        self.assertEqual(report["minute_from"], "2026-11-30")
        self.assertEqual(report["prefix_upper_bounds"]["minute_sessions"], 9)
        self.assertEqual(report["by_duration"]["210"]["minute_upper_bound"], 0)
        self.assertEqual(report["folds"]["capacity"]["binary"]["oos_upper_bound"], 0)
        self.assertEqual(report["trading_credit"], 0)
        self.assertEqual(book.verify()["jobs"], 0)

    def test_never_read_deployment_or_future_observations(self):
        # A source can hand over the date of the boundary without any fields
        # for that day. Even looking at the next record would fail this test.
        prior = [r for r in self.dates if r["session_date"] < FIRST]
        through = prior + [{"session_date": FIRST}, object()]
        self.assertEqual(self.make_plan(dates=through), self.make_plan())
        with self.assertRaisesRegex(ValueError, "DEPLOYMENT_OUTSIDE_CALENDAR"):
            self.make_plan(dates=prior)
        for bad in (through[:24] + through[25:], through[:4] + through[3:]):
            with self.assertRaisesRegex(ValueError, "WARMUP_CALENDAR"):
                self.make_plan(dates=bad)
        altered = [*through]
        altered[1] = dict(altered[1], session_type="early_close")
        with self.assertRaisesRegex(ValueError, "WARMUP_CALENDAR"):
            self.make_plan(dates=altered)
