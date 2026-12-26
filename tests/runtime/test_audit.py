"""End-to-end journal and execution counterexamples on private test directories."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from datetime import timedelta

from trading_system.core import canonical, digest
from trading_system.runtime import desk, review_io, workspace
from trading_system.runtime.book import Book
from trading_system.runtime.engine import Engine
from trading_system.runtime.net import ExecutionAudit
from trading_system.runtime.clock import et
from test_application import SETTINGS, FIRST, LAST, fill
from test_recovery import stamp
from test_signal_review import example


class Audit(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.b = Book(self.root / "fixture", "fixture")
        self.addCleanup(self.b.close)
        self.engine = Engine(self.b, FIRST, LAST)

    def test_named_and_latest_reports_require_the_same_witness(self):
        day = "2026-11-28"
        kwargs = dict(home=self.root, run="smoke")
        result = workspace.replay(
            **kwargs, settings=SETTINGS, start=day, end=day, as_of=stamp(LAST, "17:00")
        )
        self.assertEqual(result, workspace.replay(**kwargs, resume=True))
        from trading_system.runtime.evaluation import export

        note = export(self.root, "smoke")
        self.assertEqual(note, export(self.root))
        self.assertIn("停报 0 格", Path(note["file"]).read_text())
        self.assertEqual(result, workspace.read_report(self.root))
        self.assertEqual(result, workspace.read_report(**kwargs))
        self.assertEqual(result["live_shadow_days"], 0)
        self.assertFalse(result["orders"])
        folder = self.root / "replays" / "smoke"
        plan = (folder / "plan.json").read_bytes()
        (folder / "plan.json").write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "PLAN_CHANGED"):
            workspace.replay(**kwargs, resume=True)
        (folder / "plan.json").write_bytes(plan)
        raw = canonical(dict(result, live_shadow_days=10, orders=True))
        (folder / "report.json").write_bytes(raw)
        (self.root / "latest.json").write_bytes(canonical({"run": "smoke", "sha": digest(raw)}))
        for run in (None, "smoke"):
            with self.assertRaisesRegex(ValueError, "REPORT_CHANGED"):
                workspace.read_report(self.root, run)
        with self.assertRaisesRegex(ValueError, "RESULT_CHANGED"):
            workspace.replay(**kwargs, resume=True)

        self.b.select(stamp(), **SETTINGS)
        state = desk.display(self.root, {}, None, lambda: et(FIRST, "10:00"), "fixture")
        self.assertIsNone(state["report"])
        self.assertEqual(state["report_error"], "REPORT_UNVERIFIED")
        self.assertEqual(state["selection"], SETTINGS)

    def test_old_report_navigation_preserves_the_as_of_view(self):
        day = "2026-11-28"
        for key in ("old", "recent"):
            workspace.replay(
                self.root, key, settings=SETTINGS, start=day, end=day, as_of=stamp(LAST, "17:00")
            )
        clock = lambda: et(LAST, "17:00")
        current = desk.display(self.root, {"run": ["old"]}, None, clock, "fixture")
        self.assertEqual(current["report"]["run"], "old")
        self.assertEqual(set(current["runs"]), {"old", "recent"})
        earlier = desk.display(self.root, {"run": ["old"], "day": [day]}, None, clock, "fixture")
        self.assertIsNone(earlier["report"])
        self.assertEqual(earlier["day"], day)
        with self.assertRaisesRegex(ValueError, "RUN_NAME"):
            desk.display(self.root, {"run": ["../recent"]}, None, clock, "fixture")
        with self.assertRaisesRegex(ValueError, "FIRST_AND_LAST_REQUIRED"):
            workspace.replay(self.root, "partial", start=day, settings=SETTINGS)
        self.assertFalse((self.root / "replays" / "partial").exists())

    def test_desk_never_displays_a_withdrawn_card(self):
        self.b.select(stamp(), **SETTINGS)
        fill(self.engine, n=2)
        self.engine.run(through=stamp(t="08:25"))
        cp = self.b.latest("checkpoint", stamp(t="08:25"))
        card = self.b.read("prior", cp["card"])
        self.assertGreater(card["sigma_day"], 0)
        row = dict(
            day=FIRST,
            at=stamp(t="09:00"),
            symbol=SETTINGS["symbol"],
            settings=SETTINGS,
            issued=False,
            checkpoint=cp,
            card=card,
            frozen=None,
            gaps=["INACTIVE_TARGET"],
        )
        self.b.once("withdraw", stamp(t="09:00"), lambda: self.b.send("daily", FIRST, row))
        state = desk.project(self.b, at=stamp(t="09:01"))
        self.assertIsNone(state["card"])
        self.assertFalse(state["activated"])
        self.assertEqual(state["day_gaps"], row["gaps"])

    def test_execution_and_real_transport_clock(self):
        session = self.engine.dates[FIRST]
        original = example(FIRST, session, 1)
        row = original["row"]
        f = dict(row["features"], cost_bps=original["cost"])
        tape = dict(row["execution"], symbol="TEST")
        issue = f["available_at"]
        received = tape["available_at"]
        pred = dict(issued_at=issue, mean_bps=2.0, direction="UP", cost_bps=original["cost"])
        sample = dict(prediction=pred, day=FIRST, slot=0, symbol="TEST", features=f)
        feed = self.engine.feed

        def send(r, t):
            feed.put(dict(kind="execution", fixture=True, record=r, available_at=t))

        send(dict(tape, verified_ref="unavailable"), stamp(LAST))
        self.assertEqual(review_io.executions(feed, "TEST", stamp(LAST, "10:00")), {})
        send(tape, received)
        self.assertEqual(review_io.executions(feed, "TEST", stamp(LAST, "10:00"))[(FIRST, 0)], tape)
        audit = ExecutionAudit(self.b, self.engine.dates, stamp(LAST, "10:00"))
        audit.record(sample)
        audit.record(sample)
        self.assertEqual(audit.result()["execution"]["counts"]["overlap_skipped"], 1)
        self.assertGreater(audit.result()["net_return"], 0)
        audit.record(
            dict(sample, slot=1, prediction=dict(pred, issued_at=stamp(t="10:00"), cost_bps=None))
        )
        self.assertIsNone(audit.result()["net_return"])

    def test_verified_status_between_target_and_first_exit_blocks_cost_audit(self):
        import test_research_runtime as lab
        from trading_system.core import instant
        from trading_system.runtime import restrictions

        session = self.engine.dates[FIRST]
        original = example(FIRST, session, 1)
        row = original["row"]
        f = dict(row["features"], cost_bps=original["cost"])
        tape = dict(row["execution"], symbol="TEST")
        issue = f["available_at"]
        received = tape["available_at"]
        feed = self.engine.feed
        feed.put(dict(kind="execution", fixture=True, record=tape, available_at=received))
        # The price label ends at 09:38:00, but the first executable exit is 09:38:03.
        def clock(time):
            return et(FIRST, time).isoformat()

        a = lab.article(
            published_at=clock("09:02"),
            first_seen_at=clock("09:03"),
            body_seen_at=clock("09:04"),
            first_knowable_at=clock("09:05"),
            available_at=clock("09:06"),
            symbols=["TEST"],
        )
        hold = dict(
            kind="listing",
            by="author",
            status_ref=lab.ref(a),
            article_refs=[lab.ref(a)],
            symbol="TEST",
            status="halted",
            available_at=clock("09:38:01"),
        )
        for item in (*lab.checked(a), *lab.checked(hold)):
            feed.put(dict(kind="news", record=item, available_at=item["available_at"], fixture=True))
        audit = ExecutionAudit(self.b, self.engine.dates, clock("10:00"))
        pred = dict(issued_at=issue, mean_bps=2.0, direction="UP", cost_bps=original["cost"])
        audit.record(dict(prediction=pred, day=FIRST, slot=0, symbol="TEST", features=f))
        self.assertIsNone(audit.result()["net_return"])
        self.assertEqual(audit.result()["execution"]["gaps"], {"TRADING_INTERRUPTION": 1})
        spans = restrictions.intervals(feed, "TEST", clock("10:00"))
        close = instant(session["close_at"])
        self.assertIsNone(review_io.continuous_execution(tape, instant(issue), close, spans))
        self.assertIs(
            tape,
            review_io.continuous_execution(
                tape, instant(issue), close, [(instant(received) + timedelta(seconds=1), None)]
            ),
        )

    def test_interruption_blocks_label_then_allows_fresh_warmup(self):
        self.b.select(stamp(), **SETTINGS)
        fill(self.engine, n=10)
        db = self.b.conn
        feed = self.engine.feed
        for i, status in ((3, "halted"), (4, "resumed")):
            opening = et(FIRST, "09:30")
            end = opening + timedelta(minutes=i + 1)
            row = dict(
                symbol="AAA",
                kind="minute",
                day=FIRST,
                source="fixture",
                fixture=True,
                start=(end - timedelta(minutes=1)).isoformat(),
                end=end.isoformat(),
                available_at=(end + timedelta(seconds=3)).isoformat(),
                halt_status=status,
            )
            feed.put(row)
        self.engine.run(through=stamp(t="09:40:08"))
        self.assertIn("SYMBOL_HALTED_OR_WARMUP", self.b.read("slot", FIRST + "/1")["prediction"]["gaps"])
        self.assertFalse(self.b.latest("incident", stamp(t="09:40:09")))
        self.assertEqual(self.b.read("slot", FIRST + "/3")["prediction"]["status"], "RESEARCH_DRIFT")
        self.assertEqual(self.b.read("slot", FIRST + "/3")["features"]["quality"]["restart_minute"], 5)
        self.assertIsNone(
            db.execute("select 1 from labels where topic='slot' and id=?", (FIRST + "/0",)).fetchone()
        )

    def test_cost_and_movement_monitor_excludes_missing_data(self):
        from trading_system.runtime import guard

        sessions = [r for r in self.engine.calendar if r["open_at"] and r["session_date"] < FIRST][-30:]
        for i, session in enumerate(sessions):
            d = session["session_date"]
            at = session["close_at"]
            card = dict(
                mu_id=3 + (i % 2), sigma_day=1, market_id=0, sigma_yesterday=1, bands={"id": None}
            )

            def pair():
                self.b.send("daily", d, dict(settings=SETTINGS, card=card, issued=True))
                self.b.label("daily", d, dict(id=0.0))

            self.b.once("pair/" + d, at, pair)
        monitors = []
        self.b.once(
            "review",
            stamp(),
            lambda: monitors.append(
                guard.assess(self.b, SETTINGS, self.engine.dates, stamp(), sessions[-1]["session_date"])
            ),
        )
        self.assertIn("T17_zero_return", monitors[0]["PART1"]["alerts"])
        self.assertEqual(monitors[0]["PART2"]["alerts"], [])
        self.assertTrue(guard.outstanding(self.b, stamp(), "AAA", "PART1"))
