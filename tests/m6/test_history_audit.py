"""Calendar, outage and no-lookahead checks on deterministic test-only vectors."""
from datetime import datetime, timedelta
from math import log
import unittest

from trading_system.core import ET, canonical, digest
from trading_system.history_audit import _day_check, _rv_check, verify_calendar
from trading_system.history_calendar import evaluation_sessions
from trading_system.slots import slot_schedule


STAMP = "2025-01-02T15:00:00Z"


class HistoryAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = evaluation_sessions(available_at=STAMP)
        cls.by_day = {r["session_date"]: r for r in cls.rows}
        cls.half = cls.by_day["2022-11-25"]

    def test_fixed_calendar(self):
        self.assertEqual(len(self.rows), 184)
        self.assertEqual(sum(s["session_type"] == "regular" for s in self.rows), 126)
        self.assertEqual(self.by_day["2022-07-01"]["next_session"], "2022-07-05")
        self.assertEqual(self.by_day["2022-09-06"]["previous_session"], "2022-09-02")
        self.assertEqual(self.by_day["2022-12-27"]["previous_session"], "2022-12-23")
        self.assertEqual(self.by_day["2022-12-30"]["next_session"], "2023-01-03")
        self.assertEqual(self.by_day["2022-11-04"]["open_at"][-6:], "-04:00")
        self.assertEqual(self.by_day["2022-11-07"]["open_at"][-6:], "-05:00")
        self.assertRaises(ValueError, evaluation_sessions, available_at="2022-12-31T23:59:00Z")

    def test_receipt_timing(self):
        receipt = dict(cutoff="2022-12-30T16:00:00-05:00", calendar_available_at=STAMP,
                       calendar_version=self.rows[0]["calendar_version"],
                       verified_at="2025-01-02T15:12:05Z",
                       calendar_hash=digest(canonical(self.rows)))
        verify_calendar(receipt)
        self.assertRaises(ValueError, verify_calendar, dict(receipt, calendar_version="changed"))
        self.assertRaises(ValueError, verify_calendar, dict(receipt, calendar_available_at=receipt["verified_at"]))
        self.assertRaises(ValueError, verify_calendar, dict(receipt, verified_at=receipt["cutoff"]))

    def test_tail_and_holiday(self):
        self.assertEqual(self.half["previous_session"], "2022-11-23")
        self.assertEqual(self.half["next_session"], "2022-11-28")
        plan = slot_schedule(self.half, slot_minutes=2, as_of=STAMP)
        self.assertEqual((len(plan), plan[-1]), (102, "2022-11-25T12:54:00-05:00"))
        self.assertFalse(slot_schedule(self.by_day["2022-11-24"], slot_minutes=2, as_of=STAMP))

    def test_absent_day_never_earns_credit(self):
        result = _day_check([], self.half, STAMP, test_prefix=True)
        self.assertEqual((result["features"], result["labels"], result["unobserved"]), (0, 0, 102))

    def test_missing_minute_and_prefix(self):
        day = self.half["session_date"]
        start = datetime(2022, 11, 25, 9, 30, tzinfo=ET)
        bars = [dict(date=day, start_at=(start + timedelta(minutes=i)).isoformat(),
                     end_at=(start + timedelta(minutes=i + 1)).isoformat(),
                     open=100 + i, high=102 + i, low=99 + i, close=101 + i, volume=i + 1)
                for i in range(210)]
        out = _day_check(bars, self.half, STAMP, test_prefix=True)
        self.assertEqual((out["features"], out["labels"], out["unobserved"]), (102, 102, 0))
        out = _day_check(bars[:14] + bars[15:], self.half, STAMP, test_prefix=True)
        self.assertEqual((out["features"], out["labels"], out["unobserved"]), (101, 98, 4))
        self.assertTrue(out["prefix_checked"])

    def test_har_needs_real_window(self):
        bars = [dict(open=2, close=3)] * 5
        v = (1e4 * log(3 / 2)) ** 2
        row = dict(minutes_missing=0, rv_5min_bps2=v, har_inputs=None, profile_30m=None)
        self.assertRaises(ValueError, _rv_check, bars, row, [v] * 21)
        self.assertRaises(ValueError, _rv_check, bars, dict(row, minutes_missing=1), [])
        har = {f"rv_{n}_bps2": v for n in (1, 5, 22)}
        self.assertRaises(ValueError, _rv_check, bars, dict(row, har_inputs=har), [None] * 21)
        _rv_check(bars, dict(row, har_inputs=har, profile_30m=[1 / 13] * 13), [v] * 21)
