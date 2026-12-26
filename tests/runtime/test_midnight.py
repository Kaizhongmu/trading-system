"""Drive the real foreground scheduler through several local-only restarts. Zero external inputs."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from trading_system.core import instant
from trading_system.runtime import service, workspace
from trading_system.runtime.book import Book, selection
from trading_system.runtime.clock import et

FRIDAY, SATURDAY, SUNDAY, MONDAY = ("2026-12-" + str(i) for i in range(25, 29))
EXAMPLE = selection("AAA", "BBB", "CCC", ["DDD"], category="isolated")


def times(day, *stamps):
    return [et(day, x) for x in stamps]


class Scheduler(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.folder = self.home / "local"
        self.archive = self.home / "archive"
        self.archive.mkdir()
        self.now = et(FRIDAY, "23:48")
        book = Book(self.folder, "local")
        try:
            book.select(self.now.isoformat(), **EXAMPLE)
        finally:
            book.close()

    def cycle(self, clock):
        times = iter(clock)
        self.now = next(times)
        logs = []

        def connect(*args, notify, stopped, runtime, **kw):
            def elapse(_):
                logs.append(runtime.copy())
                try:
                    t = next(times)
                except StopIteration:
                    stopped.set()
                    return
                assert t > self.now
                self.now = t

            notify.wait = elapse
            return Mock()

        with patch.object(service, "now", side_effect=lambda: self.now), patch.object(
            workspace, "now", side_effect=lambda: self.now
        ), patch.object(service.signal, "signal"), patch.object(service, "server", side_effect=connect):
            service.serve(self.home, 0, self.archive, reader=False, fetch=False)
        self.assertTrue(
            all(x["status"] == "ready" and not x["orders"] and not x["production"] for x in logs), logs
        )
        return logs

    def read(self, topic="task"):
        b = Book(self.folder, "local", readonly=True)
        try:
            self.assertIsNone(b.latest("fault", self.now.isoformat()))
            b.verify()
            return [item for _, item, _ in b.rows(topic, self.now.isoformat())]
        finally:
            b.close()

    def test_weekend_rolling_process_restarts_and_activation(self):
        fri = self.cycle(
            times(FRIDAY, "23:49", "23:50", "23:59:00", "23:59:45")
            + times(SATURDAY, "00:00", "07:10", "23:50", "23:59:45")
        )
        self.assertEqual(fri[0]["job"], "intake")
        self.assertEqual(len(self.read("retention")), 2)
        self.assertEqual([x["revision"] for x in self.read("checkpoint")], ["friday"])
        monday = self.cycle(
            times(SUNDAY, "00:00", "07:10", "23:50", "23:59:00", "23:59:45")
            + times(MONDAY, "00:00", "07:10", "08:30", "09:00", "09:00:01", "09:32:08")
        )
        self.assertEqual(monday[-1]["job"], "slot")
        tasks = self.read()
        self.assertFalse([x for x in tasks if x.get("status") in ("FAULT", "MISSED")])
        kinds = [x["part"] for x in tasks if x["task"] == "prepare"]
        self.assertEqual(kinds, ["friday", "v1", "v2"])
        self.assertEqual(len(self.read("daily")), 1)
        self.assertEqual(len(self.read("slot")), 1)
        self.assertIsNone(self.read("slot")[0]["prediction"]["mean_bps"])
        self.assertEqual(len(self.read("retention")), 3)
        self.assertEqual(len(self.read("agent3_review")), 3)
        original = list(tasks)
        self.cycle(times(MONDAY, "09:32:10", "09:34:08", "09:36:08"))
        self.assertEqual(self.read()[:-2], original)
        self.assertEqual(len(self.read("slot")), 3)
        self.assertEqual(len(self.read("daily")), 1)
        for day in (FRIDAY, SATURDAY, SUNDAY):
            copy = self.home / "backups" / day
            self.assertTrue((copy / "receipt.json").is_file())
            self.assertTrue((copy / "journal.sqlite3").is_file())

    def test_restart_past_deadline_keeps_the_gap(self):
        self.cycle(times(FRIDAY, "23:50", "23:59:00", "23:59:45"))
        self.cycle(times(MONDAY, "09:33:00", "09:33:01", "09:34:08"))
        late = [x for x in self.read() if x.get("status") == "MISSED"]
        self.assertIn("slot", [x["task"] for x in late])
        self.assertIn("activate", [x["task"] for x in late])
        self.assertEqual(len(self.read("daily")), 0)
        self.assertTrue(all(x["prediction"]["mean_bps"] is None for x in self.read("slot")))
        self.assertTrue(all(instant(x["at"]) >= instant(x["planned"]) for x in late))
