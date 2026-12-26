"""As-of delivery status must never substitute the previous successful slot."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system.runtime import approved_view, desk
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et
from trading_system.runtime.engine import Engine
from test_application import FIRST, LAST, SETTINGS, fill
from approved_slot_fixture import Sample, DAY


def fault(book, engine, index, at):
    job = next(t for t in engine.tasks(FIRST, SETTINGS) if t.name == "slot" and t.part == str(index))
    record = dict(at=at, task="slot", target=FIRST, part=job.part, status="FAULT", error="ValueError")
    book.once(job.key, at, lambda: book.send("task", job.key, record))


class SlotStatus(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.book = Book(Path(tmp.name).resolve() / "fixture", "fixture")
        self.addCleanup(self.book.close)
        self.engine = Engine(self.book, FIRST, LAST)

    def start(self, through="09:32:08", n=8):
        self.book.select(et(FIRST, "00:00").isoformat(), **SETTINGS)
        fill(self.engine, n=n)
        self.engine.run(through=et(FIRST, through).isoformat())

    def page(self, clock, day=FIRST, **query):
        return desk.project(self.book, at=et(day, clock).isoformat(), day=day, **query)

    def test_as_of_cursor_and_no_silent_backfill_on_fault(self):
        self.start()
        previous = self.page("09:32:08")
        self.assertEqual(previous["slot_status"]["state"], "ISSUED")
        self.assertEqual(previous["live"]["prediction"]["card_version"], previous["card"]["version"])
        point = previous["slot_status"]["last"]
        self.assertEqual(point["slot"], 0)
        fault(self.book, self.engine, 1, et(FIRST, "09:34:09").isoformat())
        for t, state in [
            ("09:34:08", "PROCESSING"),
            ("09:34:09", "FAULT"),
            ("09:35", "FAULT"),
            ("09:36:12", "NO_RECEIPT"),
        ]:
            d = self.page(t)
            self.assertEqual(d["slot_status"]["state"], state)
            self.assertIsNone(d["live"])
            self.assertEqual(d["slot_status"]["last"], point)
        selected = self.page("09:40", slot=1)
        self.assertEqual(selected["slot_status"]["state"], "FAULT")
        self.assertEqual(selected["slot_status"]["error"], "ValueError")
        self.assertIsNone(selected["live"])
        self.assertEqual(self.page("09:40", slot=0)["slot_status"], previous["slot_status"])

    def test_real_deadline_distinct_from_no_receipt(self):
        self.start()
        second = next(t for t in self.engine.tasks(FIRST, SETTINGS) if t.name == "slot" and t.part == "1")
        self.engine.clock = lambda: et(FIRST, "09:34:15")
        self.engine.execute(second)
        self.assertEqual(self.page("09:34:14")["slot_status"]["state"], "NO_RECEIPT")
        status = self.page("09:34:15")["slot_status"]
        self.assertEqual(status["state"], "MISSED")
        self.assertEqual(status["last"]["slot"], 0)
        self.assertEqual(status["slot"], 1)
        self.assertEqual(self.page("09:40", slot=1)["slot_status"]["state"], "PROCESSING")
        self.assertFalse(self.engine.execute(second))

    def test_rejection_keeps_only_time_of_same_stock_and_earlier_cursor(self):
        self.start("09:36:08", n=4)
        blocked = self.page("09:36:08")
        self.assertEqual(blocked["slot_status"]["state"], "STOPPED")
        self.assertIsNone(blocked["live"]["prediction"]["mean_bps"])
        self.assertEqual(blocked["slot_status"]["last"]["slot"], 1)
        self.assertEqual(self.page("09:36:08", slot=0)["slot_status"]["last"]["slot"], 0)
        self.book.select(et(FIRST, "12:00").isoformat(), **dict(SETTINGS, symbol="NEW"))
        self.assertEqual(self.page("12:01")["slot_status"]["last"]["symbol"], "AAA")
        closed = self.page("12:30", "2026-11-28")["slot_status"]
        self.assertEqual(closed["state"], "CLOSED")
        self.assertEqual(closed["next_day"], LAST)
        self.assertEqual(closed["symbol"], "NEW")
        self.assertIsNone(closed["last"])

    def test_opening_and_last_complete_horizon(self):
        self.start()
        before = self.page("09:25")["slot_status"]
        self.assertEqual(before["state"], "BEFORE")
        self.assertIsNone(before["last"])
        early = self.page("09:31:59")["slot_status"]
        self.assertEqual(early["state"], "FIRST_SLOT")
        self.assertEqual(early["next_end"], et(FIRST, "09:32").isoformat())
        end = self.page("12:59")["slot_status"]
        self.assertEqual(end["end"], et(FIRST, "12:54").isoformat())
        self.assertIsNone(end["next_end"])
        self.assertEqual(end["closing"], et(FIRST, "13:00").isoformat())

    def test_only_deployed_rows_can_link_to_prior_issue(self):
        from unittest.mock import patch

        self.book.select(et(FIRST, "00:00").isoformat(), **SETTINGS)
        cold = Engine(self.book, LAST, LAST, initialization=dict(first=FIRST, minute_from=FIRST))
        save = cold.feed.put

        def historical(row, **kwargs):
            if row["kind"] != "minute" or row["day"] != LAST:
                return save(row, **kwargs)

        with patch.object(cold.feed, "put", side_effect=historical):
            fill(cold, n=8)
        cold.run(through=et(LAST, "09:32:08").isoformat())
        self.assertIsNotNone(self.book.read("slot", FIRST + "/3")["prediction"]["mean_bps"])
        blocked = self.page("09:32:08", LAST)
        self.assertEqual(blocked["slot_status"]["state"], "STOPPED")
        self.assertIsNone(blocked["slot_status"]["last"])

    def test_report_first_day_limits_navigation_but_not_local_history(self):
        self.start()
        point = self.page("08:30", LAST)["slot_status"]["last"]
        self.assertEqual(point["day"], FIRST)
        self.assertEqual(self.page("08:30", LAST, first=FIRST)["slot_status"]["last"], point)
        self.assertIsNone(self.page("08:30", LAST, first=LAST)["slot_status"]["last"])

    def test_approved_history_is_not_passed_to_the_next_company(self):
        s = Sample(self.book)
        s.activate()
        s.deliver(0)
        s.slot(0)
        self.book.select(et(DAY, "10:00").isoformat(), **SETTINGS)
        today = approved_view.current(self.book, et(DAY, "10:01").isoformat(), enabled=False)
        self.assertEqual(today["last_daily"], dict(day=DAY, symbol="AA"))
        self.assertEqual(today["last_valid"]["symbol"], "AA")
        later = approved_view.current(self.book, et("2026-04-01", "08:00").isoformat(), enabled=True)
        self.assertIsNone(later["last_valid"])
        self.assertIsNone(later["last_daily"])
        self.assertEqual(later["history"][0]["symbol"], "AA")
