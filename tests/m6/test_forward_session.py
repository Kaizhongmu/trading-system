"""Read-only forward grid and durable controls on isolated clocks and local fixtures."""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest

from trading_system import forward_session as fs, live_book as book
from trading_system.core import digest
from trading_system.shadow_exchange import private_dir


AT = "2026-12-22T13:40:01-05:00"
END = "2026-12-23T09:30:00-05:00"
LATER = "2026-12-23T17:00:00-05:00"
DAY = "2026-12-23"


def captured(ready):
    entry = dict(status="ok" if ready else "gap", day_key="x",
                 reason=None if ready else "MISSING_PREVIOUS_CLOSE",
                 result=dict(previous_bar_digest="a" if ready else None))
    return dict(codes=["X"], market="SPY", version="v", target=DAY,
                open_at=END, finished_at=AT, entries={"X": entry})


class Forward(unittest.TestCase):
    def setUp(self):
        t = TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name).resolve()
        self.book = self.dir / "chain"
        self.seals = private_dir(self.dir / "proof", create=True)
        self.now = AT
        for owner in (book, fs):
            clock = patch.object(owner, "timestamp", side_effect=lambda: self.now)
            clock.start()
            self.addCleanup(clock.stop)
        self.anchor = book.create(self.book)
        self.screen = dict(symbol="X", etf_flag="N", test_flag="N", venue_code="N", source="other")
        self.data = dict(groups={"X": "g"}, funds=["SPY"], prices=self.dir / "prices",
                         params={"slot_minutes": 2}, screen=dict(status="unknown", issues=["STALE_BATCH"]),
                         plan=dict(directory=["dir", "d"], list_version="pack", market="SPY"),
                         refresh=dict(directory=dict(batch_id="d", sealed_at=AT, rows=[self.screen])))
        plan = patch.object(fs, "load_plan", return_value=self.data)
        plan.start()
        self.addCleanup(plan.stop)
        review = patch.object(fs, "review", return_value=dict(status="screened", rows=[self.screen]))
        review.start()
        self.addCleanup(review.stop)

    def seal(self, confirmation):
        self.anchor = confirmation["anchor"]
        return fs.verified_seal(self.seals, confirmation=confirmation, book=self.book)

    def capture(self, ready, *, source=None):
        with patch.object(fs, "capture_daily", return_value=source or captured(ready)):
            return fs.capture_controls(self.book, self.seals, anchor=self.anchor, path=self.dir/"p",
                                       pin="d", target=DAY, calendar_available_at=AT)

    def test_unchanged_control_and_previous_version_stay_distinct(self):
        first = self.capture(False)
        row = self.seal(first)
        self.assertEqual(row["data"]["screening"]["issues"], ["STALE_BATCH"])
        with self.assertRaisesRegex(ValueError, "NO_NEW_CONTROL"):
            self.capture(False)
        second = self.capture(True)
        self.assertEqual(self.seal(second)["kind"], "daily_anchor")
        self.assertEqual(fs.verified_seal(self.seals, confirmation=first, book=self.book), row)
        revised = captured(True)
        revised["entries"]["X"]["result"]["previous_bar_digest"] = "b"
        with self.assertRaisesRegex(ValueError, "REVISED_ANCHOR"):
            self.capture(True, source=revised)
        self.now = LATER
        result = dict(entries={"X": dict(status="ok", reason=None, day_key="x",
                                          result=dict(mature=True))})
        with patch.object(fs, "mature_daily", return_value=result):
            def reconcile():
                return fs.reconcile_controls(self.book, self.seals, anchor=self.anchor,
                                             confirmation=second, prices=self.dir)
            receipt = self.seal(reconcile())
            self.assertEqual(receipt["data"]["mature_keys"], ["x"])
            self.assertEqual(receipt["data"]["day_credit"], 0)
            with self.assertRaisesRegex(ValueError, "CONTROL_ALREADY_SETTLED"):
                reconcile()

    def test_late_and_swapped_seal(self):
        original = self.capture(False)
        self.seal(original)
        with self.assertRaisesRegex(ValueError, "SEAL_MISMATCH"):
            fs.verified_seal(self.seals, confirmation=dict(original, synced_at=END), book=self.book)
        self.now = END
        with self.assertRaisesRegex(ValueError, "BOOK_LATE"):
            self.capture(True)
        self.assertEqual(len(book.read(self.book, anchor=self.anchor)), 1)

    def test_actual_write_completion_must_also_be_before_open(self):
        with patch.object(fs, "timestamp", side_effect=(AT, END)):
            late = self.capture(False)
        self.assertFalse(late["in_time"])
        self.now = LATER
        self.seal(late)
        with self.assertRaisesRegex(ValueError, "CONTROL_RECEIPT"):
            fs.reconcile_controls(self.book, self.seals, anchor=self.anchor,
                                  confirmation=late, prices=self.dir)

    def test_no_journal_is_not_an_empty_passing_session(self):
        self.data["output"] = self.dir
        with self.assertRaisesRegex(ValueError, "NO_OBSERVED_JOURNAL"):
            fs.reconcile_slots(self.book, self.seals, anchor=self.anchor, path=self.dir/"p", pin="d")
        self.assertFalse((self.dir/"journal").exists())

    def test_only_actual_minute_and_no_positive_credit(self):
        from trading_system import trading_clock as tc
        self.now = "2026-12-22T23:59:01-05:00"
        args = dict(target=DAY, calendar_available_at=AT, input_pins={"receipt": digest(b"x")},
                    reasons=["NO_REVIEWED_PRIOR"])
        def observe():
            return fs.night_gap(self.book, self.seals, anchor=self.anchor, **args)
        with patch.object(tc, "_now", return_value=datetime.fromisoformat(AT)):
            with self.assertRaisesRegex(ValueError, "MISSED_CHECKPOINT"):
                observe()
        with patch.object(tc, "_now", return_value=datetime.fromisoformat(self.now)):
            data = self.seal(observe())["data"]
            self.assertEqual((data["day_credit"], data["status"]), (0, "NO_PREDICTION"))
            with self.assertRaisesRegex(ValueError, "BOOK_DUPLICATE"):
                observe()
