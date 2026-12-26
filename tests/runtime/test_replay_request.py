"""A closed-date run uses a separate journal and only the selected research group."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import patch
from trading_system.core import decode
from trading_system.runtime import workspace, desk
from trading_system.runtime.replay_request import ReplayRequest
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et
from trading_system.runtime.engine import Engine
import test_application as app


class Request(TestCase):
    request = app.Integration.request

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.b = Book(self.home / "local", "local")
        self.addCleanup(self.b.close)
        self.now = et("2026-11-27", "12:59:59")
        self.b.select(et("2026-11-20", "23:00").isoformat(), **app.SETTINGS)
        self.stop = Event()
        self.studies = ReplayRequest(self.home, None, False, lambda: self.now, self.stop)
        self.addCleanup(self.studies.close)
        self.addCleanup(self.stop.set)
        self.web = desk.server(
            self.home,
            0,
            mode="local",
            clock=lambda: self.now,
            archive=None,
            stopped=self.stop,
            notify=Event(),
            runtime={},
            studies=self.studies,
        )
        Thread(target=self.web.serve_forever, daemon=True).start()
        self.addCleanup(self.web.server_close)
        self.addCleanup(self.web.shutdown)
        self.headers = {
            "Content-Type": "application/json",
            "X-Desk-Token": self.request("/api/status")["token"],
        }
        f = self.request("/api/replay")
        self.assertEqual(f["latest"], "2026-11-25")
        self.body = dict(version=f["version"], symbol="EEE", last="2026-11-27")

    def test_reject_open_holiday_unlisted_baseline_stale_or_injected_settings(self):
        post = self.request
        api = "/api/replay"
        post(api, self.body, status=400)
        for d in ("2026-11-27", "2026-11-26", "2026-11-21", "2026-12-01"):
            self.assertEqual(
                post(api, dict(self.body, last=d), self.headers, status=409)["error"], "NOT_CLOSED"
            )
        for symbol in ("BBB", "CCC", "UNKNOWN", "", "EEE/0"):
            post(api, dict(self.body, last="2026-11-25", symbol=symbol), self.headers, status=400)
        for changes in (
            dict(run="override"),
            dict(archive="where"),
            dict(start="2026-01-01"),
            dict(orders=True),
        ):
            post(api, dict(self.body, **changes), self.headers, status=400)
        post(api, {"resume": "../bad"}, self.headers, status=400)
        self.b.select(et("2026-11-27", "12:59").isoformat(), **dict(app.SETTINGS, minutes=6))
        self.assertEqual(post(api, self.body, self.headers, status=409)["error"], "SELECTION_CHANGED")
        self.assertFalse((self.home / "replays").exists())

    def test_early_close_frozen_group_resume_and_no_duplicate_or_live_writes(self):
        self.now = et("2026-11-27", "13:00:01")
        before = self.b.verify()
        start = Event()
        proceed = Event()
        execute = Engine.execute

        def hold(engine, task):
            value = execute(engine, task)
            start.set()
            proceed.wait(timeout=30)
            return value

        api = "/api/replay"
        with patch.object(Engine, "execute", hold):
            task = self.request(api, self.body, self.headers, status=202)
            try:
                self.assertTrue(start.wait(timeout=30))
                self.assertEqual(task["first"], "2026-11-14")
                self.assertEqual(task["last"], "2026-11-27")
                self.assertEqual(
                    self.request(api, self.body, self.headers, status=202)["run"], task["run"]
                )
                self.assertEqual(
                    self.request(api, dict(self.body, symbol="AAA"), self.headers, status=409)["error"],
                    "REPLAY_BUSY",
                )
                self.assertEqual(self.request(api)["task"]["day"], task["first"])
                self.assertFalse((self.home / "latest.json").exists())
            finally:
                self.stop.set()
                proceed.set()
                self.studies.close()
        folder = self.home / "replays" / task["run"]
        self.assertEqual(self.request(api)["task"]["status"], "paused")
        plan = (folder / "plan.json").read_bytes()
        self.assertEqual(decode(plan)["settings"], dict(app.SETTINGS, symbol="EEE", peers=["DDD", "AAA"]))
        self.assertFalse((folder / "report.json").exists())
        after = ReplayRequest(self.home, None, False, lambda: self.now, Event())
        after.start(dict(resume=task["run"]))
        after.close()
        finished = after.options()["task"]
        self.assertEqual(
            (finished["status"], finished.get("issued"), finished.get("daily")),
            ("done", 0, False),
            finished,
        )
        self.assertEqual((folder / "plan.json").read_bytes(), plan)
        self.assertTrue((folder / "evaluation.md").is_file())
        view = self.request("/api/desk?run=" + task["run"])
        self.assertEqual(view["selection"]["symbol"], "EEE")
        self.assertEqual(view["studies"], [dict(run=task["run"], symbol="EEE", last=self.body["last"])])
        key = view["study_key"]
        self.assertRegex(key, "^[0-9a-f]{24}$")
        bookmark = self.request("/api/desk?study=" + key + "&day=2026-11-27")
        self.assertEqual(bookmark["run"], task["run"])
        self.assertEqual(bookmark["selection"], view["selection"])
        self.assertEqual(bookmark["day"], "2026-11-27")
        self.assertIsNone(bookmark["report"])
        for query in (
            "study=" + key + "&run=" + task["run"],
            "study=invalid",
            "study=" + "a" * 24,
            "study=" + key + "&day=2026-11-13",
            "run=" + task["run"] + "&day=2026-11-13",
            "study=" + key + "&study=" + key,
        ):
            self.request("/api/desk?" + query, status=400)
        self.assertEqual(len(view["days"]), 14)
        self.assertEqual(view["report"]["live_shadow_days"], 0)
        self.assertFalse(view["report"]["production"])
        data = workspace.read_report(self.home, task["run"])
        self.assertEqual(data, workspace.read_report(self.home))
        self.assertEqual(self.b.verify(), before)
        self.assertEqual(self.b.latest("selection", self.now.isoformat()), app.SETTINGS)

    def test_custom_window_never_shadows_a_fortnight_ending_on_the_same_day(self):
        self.now = et("2026-11-27", "14:00")
        last = "2026-11-27"
        full, short = ("study-20261127-AAA-" + letter * 16 for letter in "ab")
        for run, start in ((full, "2026-11-14"), (short, last)):
            workspace.replay(
                self.home,
                run,
                settings=dict(app.SETTINGS, minutes=6),
                start=start,
                end=last,
                as_of=self.now.isoformat(),
            )
        page = self.request("/api/desk")
        self.assertCountEqual(page["runs"], [full, short])
        self.assertEqual(page["studies"], [dict(run=full, symbol="AAA", last=last)])
        self.assertEqual(self.request("/api/replay")["studies"], page["studies"])
        chosen = page["studies"][0]["run"]
        self.assertEqual(self.request("/api/desk?run=" + chosen + "&day=2026-11-20")["day"], "2026-11-20")
        single = self.request("/api/desk?study=" + desk.study_key(short))
        self.assertEqual(single["days"], [last])
        self.assertEqual(single["run"], short)
        self.assertEqual(single["studies"], page["studies"])
        self.request("/api/desk?run=" + short + "&day=2026-11-20", status=400)

    def test_reserved_names_are_checked_for_creation_restart_default_and_details(self):
        self.now = et("2026-11-27", "14:00")
        options = dict(
            settings=app.SETTINGS, start="2026-11-27", end="2026-11-27", as_of=self.now.isoformat()
        )
        for label in ("20261127-EEE", "20261125-AAA", "20261166-AAA"):
            run = "study-" + label + "-0123456789abcdef"
            folder = self.home / "replays" / run
            with self.assertRaisesRegex(ValueError, "STUDY_IDENTITY"):
                workspace.replay(self.home, run, **options)
            self.assertFalse(folder.exists())
            if label.endswith("66-AAA"):
                continue
            # Simulate a completely sealed pre-fix book, not an altered report.
            with patch.object(workspace, "check_study"):
                workspace.replay(self.home, run, **options)
            self.assertTrue((folder / "report.json").exists())
            for which in (None, run):
                with self.assertRaisesRegex(ValueError, "STUDY_IDENTITY"):
                    workspace.read_report(self.home, which)
            with self.assertRaisesRegex(ValueError, "STUDY_IDENTITY"):
                workspace.replay(self.home, run, resume=True)
            self.request("/api/replay", {"resume": run}, self.headers, status=400)
            self.request("/api/desk?run=" + run, status=400)
            self.request("/api/desk?study=" + desk.study_key(run), status=400)
            self.request("/api/result?run=" + run + "&symbol=AAA&day=2026-11-27", status=400)
            page = self.request("/api/desk")
            self.assertEqual(page["report_error"], "REPORT_UNVERIFIED")
            self.assertIsNone(page["report"])
            self.assertNotIn(run, page["runs"])
            self.assertEqual(page["studies"], [])
            self.assertEqual(page["selection"]["symbol"], "AAA")
        legacy = "study-20261127-0123456789abcdef"
        workspace.replay(self.home, legacy, **options)
        self.assertEqual(workspace.read_report(self.home)["run"], legacy)
        self.assertEqual(self.request("/api/desk")["runs"], [legacy])
