"""Check scheduled work against slow or unavailable filings on the isolated service clock."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from trading_system.core import canonical
from trading_system.runtime import desk, research_sources, service, workspace
from trading_system.runtime.book import Book, selection
from trading_system.runtime.clock import Task, et

DAY = "2026-12-28"


class FilingClock(TestCase):
    def run_desk(
        self, start, *, selected=et(DAY, "09:01"), ticks=(), delay=4, invalid=False, filings=True,
        response=None,
    ):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        home = Path(directory.name).resolve()
        b = Book(home / "local", "local")
        self.addCleanup(b.close)
        b.select(selected.isoformat(), **selection("UNIT", "MKT", "SECT"))
        config = dict(ciks=["7"], issuers=[], agent="Fixture team@example.invalid")
        if invalid:
            config.update(financials={"UNIT": "7"}, agent="No contact")
        elif not filings:
            # A valid, selected mapping must still obey an explicit off switch.
            config.update(financials={"UNIT": "7"})
        source = home / "sources.json"
        source.write_bytes(canonical(config))
        source.chmod(0o600)
        cursor = et(DAY, start)
        timeline = [et(DAY, point) for point in ticks]
        calls = []

        def server(*args, stopped, notify, **kwargs):
            def tick(_):
                nonlocal cursor
                if timeline:
                    cursor = max(cursor, timeline.pop(0))
                else:
                    stopped.set()

            notify.wait = tick
            return Mock()

        def get(url, agent, **kwargs):
            nonlocal cursor
            calls.append(cursor.isoformat())
            cursor += timedelta(seconds=delay)
            if response is None:
                raise TimeoutError("fixture")
            return response

        with (
            patch("socket.create_connection", side_effect=AssertionError("offline only")),
            patch.object(workspace, "now", side_effect=lambda: cursor),
            patch.object(service, "now", side_effect=lambda: cursor),
            patch.object(service.signal, "signal"),
            patch.object(service, "server", side_effect=server),
            patch.object(research_sources, "_now", side_effect=workspace.stamp),
            patch.object(research_sources, "_get", side_effect=get),
        ):
            service.serve(home, 0, home / "empty", fetch=False, reader=False, filings=filings)
        end = cursor.isoformat()
        self.assertFalse(b.latest("fault", end))
        b.verify()
        return b, end, calls

    def check_first_slot(self, b):
        job = Task(et(DAY, "09:32:08"), "slot", DAY, "0")
        task = b.read("task", job.key)
        self.assertEqual((task["status"], task["at"]), ("NO_PREDICTION", job.when.isoformat()))
        row = b.read("slot", DAY + "/0")
        self.assertEqual((row["symbol"], row["input_cutoff"]), ("UNIT", task["at"]))
        output = row["prediction"]
        self.assertEqual(output["status"], "NO_PREDICTION")
        self.assertFalse(output["published"])
        for gap in ("SYMBOL_NO_MINUTES", "MARKET_NO_MINUTES", "SECTOR_NO_MINUTES"):
            self.assertIn(gap, output["gaps"])

    def test_slow_startup_cannot_take_first_slot_at_or_just_before_dispatch(self):
        for start in ("09:32:08", "09:32:07"):
            with self.subTest(start=start):
                b, _, _ = self.run_desk(start, ticks=("09:32:08",))
                self.check_first_slot(b)

    def test_slow_startup_cannot_delay_activation_past_open(self):
        b, _, _ = self.run_desk(
            "09:00", selected=et(DAY, "08:59"), ticks=("09:32:08",), delay=1801
        )
        job = Task(et(DAY, "09:00"), "activate", DAY)
        task = b.read("task", job.key)
        self.assertEqual((task["status"], task["at"]), ("NO_PRIOR", job.when.isoformat()))
        self.check_first_slot(b)

    def test_slow_startup_before_monday_revision_preserves_its_cutoff(self):
        b, _, _ = self.run_desk(
            "08:29:59", selected=et("2026-12-27", "23:59:59"), ticks=("08:30",), delay=61
        )
        job = Task(et(DAY, "08:30"), "prepare", DAY, "v2")
        task = b.read("task", job.key)
        self.assertEqual((task["status"], task["at"]), ("NO_V1", job.when.isoformat()))
        self.assertIn("REVISION_NEEDS_V1", task["gaps"])

    def test_startup_next_to_intake_uses_one_real_scheduled_receipt(self):
        for start, ticks in (("07:09:58", ("07:10",)), ("07:10", ()), ("07:10:01", ())):
            with self.subTest(start=start):
                b, end, calls = self.run_desk(start, selected=et(DAY, "07:00"), ticks=ticks)
                planned = et(DAY, "07:10")
                received = max(planned, et(DAY, start)).isoformat()
                self.assertEqual(calls, [received])
                report = b.read("filings", received)
                self.assertTrue(report["scheduled"])
                self.assertEqual(report["finished"], end)
                self.assertIn(report, b.read("intake", received)["news"])
                task = b.read("task", Task(planned, "intake", DAY).key)
                self.assertNotIn(task.get("status"), ("FAULT", "MISSED"))
                self.assertEqual(task["at"], end)

    def test_late_night_intake_does_not_block_agent3_and_preparation(self):
        # The intake itself is still within its deadline. A new HTTP call
        # would cross both 23:59 jobs and expire their one-minute allowance.
        b, end, calls = self.run_desk(
            "23:58:59", selected=et(DAY, "23:49"), ticks=("23:59",), delay=62
        )
        self.assertEqual(calls, [])
        self.assertIn("SOURCE_CLOCK_WINDOW", b.latest("intake", end)["gaps"])
        evening = [r for _, r, _ in b.rows("task", end) if r["task"] in ("agent3", "prepare")]
        self.assertEqual([r["task"] for r in evening], ["agent3", "prepare"])
        for row in evening:
            self.assertEqual(row["at"], et(DAY, "23:59").isoformat())
            self.assertNotIn(row.get("status"), ("MISSED", "FAULT"))

    def test_after_close_startup_still_receives_the_approved_index_once(self):
        recent = dict(
            accessionNumber=["0000000007-26-000001"], primaryDocument=["form.htm"],
            form=["8-K"], items=["2.02"], acceptanceDateTime=["2026-12-28T21:01:00Z"],
        )
        response = canonical(dict(cik=7, name="Fixture", tickers=["UNIT"], filings=dict(recent=recent)))
        b, end, calls = self.run_desk("16:15", selected=et(DAY, "16:10"), response=response)
        self.assertEqual(calls, [et(DAY, "16:15").isoformat()])
        row = b.latest("filings", end)
        self.assertEqual((row["started"], row["finished"]), (calls[0], et(DAY, "16:15:04").isoformat()))
        self.assertEqual((row["hits"], row["rows"], row["gaps"]), (1, 1, []))
        self.assertFalse(row["scheduled"])

    def test_missed_intake_with_invalid_profile_retains_only_planned_selection(self):
        b, end, calls = self.run_desk("07:21:01", selected=et(DAY, "07:00"), invalid=True)
        self.assertEqual(calls, [])
        job = Task(et(DAY, "07:10"), "intake", DAY)
        task = b.read("task", job.key)
        self.assertEqual((task["status"], task["reason"]), ("MISSED", "DEADLINE"))
        self.assertEqual(task["financial_scope"], [dict(symbol="UNIT", scope="selection_only")])
        rows = desk.project(b, at=end)["financial_intake"]
        self.assertEqual(rows, [
            dict(symbol="UNIT", scope="selection_only", planned=job.when.isoformat(),
                 finished=end, status="missed", reason="DEADLINE")
        ])

    def test_on_time_intake_explains_missing_contact_without_requesting_sec(self):
        b, end, calls = self.run_desk(
            "07:09:58", selected=et(DAY, "07:00"), ticks=("07:10",), invalid=True
        )
        self.assertEqual(calls, [])
        scheduled = et(DAY, "07:10").isoformat()
        self.assertIn("SEC_CONTACT_REQUIRED", b.read("intake", scheduled)["gaps"])
        report = b.read("filings", scheduled)
        self.assertTrue(report["scheduled"])
        self.assertIn("SEC_CONTACT_REQUIRED", report["gaps"])
        rows = desk.project(b, at=end)["financial_intake"]
        self.assertEqual(rows, report["financials"])
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(
            (row["symbol"], row["status"], row["reason"]),
            ("UNIT", "unavailable", "SEC_CONTACT_REQUIRED"),
        )

    def test_explicitly_disabled_filings_do_not_open_scope_or_send(self):
        b, end, calls = self.run_desk("07:21:01", selected=et(DAY, "07:00"), filings=False)
        self.assertEqual(calls, [])
        job = Task(et(DAY, "07:10"), "intake", DAY)
        task = b.read("task", job.key)
        self.assertEqual((task["status"], task["financial_scope"]), ("MISSED", []))
        self.assertFalse(b.latest("filings", end))
        self.assertEqual(desk.project(b, at=end)["financial_intake"], [])
