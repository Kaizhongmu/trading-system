"""Workstation lifecycle at a controlled New York clock. Empty private roots only."""
from collections import Counter
from contextlib import closing, contextmanager
from datetime import timedelta
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import decode, instant
from trading_system.runtime import desk, lifecycle, notification_delivery, project_report, service, workspace
from trading_system.runtime.book import Book, selection
from trading_system.runtime.clock import et
from trading_system.runtime.engine import Engine

SUNDAY = "2026-12-27"
DAY = "2026-12-28"
TEST = selection("UNIT", "MKT", "SECT")


class Sink:
    channel = "test"

    def __init__(self, answer=True):
        self.answer, self.calls = answer, []

    def send(self, text, *, idempotency_key):
        self.calls.append((text, idempotency_key))
        return self.answer


def until(read, condition, timeout=10):
    end = monotonic() + timeout
    while monotonic() < end:
        value = read()
        if condition(value):
            return value
        sleep(0.025)
    raise AssertionError("timed out waiting for an isolated receipt")


class Loopback:
    """Use the product server, http endpoints, scheduler, lifecycle and journal."""

    def __init__(self, home):
        self.home = home
        self.now = et(SUNDAY, "23:49:30")
        self.port = None
        self.stopped = self.notify = None

    def server(self, *args, **kwargs):
        http = desk.server(*args, **kwargs)
        self.port = http.server_port
        self.stopped, self.notify = kwargs["stopped"], kwargs["notify"]
        self.bound.set()
        return http

    def get(self, path="/api/desk?view=current"):
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
            conn.request("GET", path)
            response = conn.getresponse()
            assert response.status == 200, response.status
            return decode(response.read())

    def log(self):
        return self.get()["notifications"]

    @contextmanager
    def running(self, sink=None, bridge=None, **sources):
        self.bound = Event()
        errors = []

        def run():
            try:
                service.serve(self.home, 0, self.home / "empty", fetch=False, reader=False,
                              notice_sender=sink, project_bridge=bridge, **sources)
            except BaseException as exc:
                errors.append(exc)
                self.bound.set()

        with patch.object(service, "now", lambda: self.now), patch.object(
            workspace, "now", lambda: self.now
        ), patch.object(service, "server", self.server), patch.object(service.signal, "signal"):
            thread = Thread(target=run, daemon=True)
            thread.start()
            try:
                assert self.bound.wait(5)
                if errors:
                    raise errors[0]
                status = until(lambda: service.contact(self.port, ready=True),
                               lambda x: x and x["status"] in ("ready", "select"))
                assert not status["production"] and not status["orders"]
                assert not status["reader"]
                if sources.get("subscription"):
                    assert status["subscription"] or status.get("subscription_error")
                else:
                    assert not status["subscription"]
                assert "_notices" not in status
                yield self
            finally:
                if self.port and thread.is_alive():
                    try:
                        service.contact(self.port, stop=True)
                    finally:
                        self.stopped.set()
                        self.notify.set()
                        thread.join(6)
                assert not thread.is_alive()
                if errors:
                    raise errors[0]

    def jump(self, time):
        self.now = et(SUNDAY, time)
        self.notify.set()


class LifecycleService(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.app = Loopback(self.home)

    def test_service_waiting_shutdown_restart_and_delivery_failure(self):
        sender = Sink()
        with self.app.running(sender) as app:
            initial = until(app.log, lambda v: v["counts"]["accepted"] == 3)
            self.assertEqual(initial["total"], 3)
            self.assertEqual({r["label"] for r in initial["rows"]}, {"工作台服务", "总控", "Communicate"})
            self.assertEqual({r["state"] for r in initial["rows"]}, {"started"})
            self.assertEqual(app.log(), initial)
            # An unanswered HTTP request is not a confirmed stop.
            with patch.object(HTTPConnection, "getresponse", side_effect=TimeoutError):
                with self.assertRaisesRegex(ValueError, "TIMEOUT"):
                    service.contact(app.port)
            self.assertEqual(app.log(), initial)
            app.jump("23:50")
            until(app.log, lambda v: v["counts"]["accepted"] == 5)
            sender.answer = False
            app.jump("23:59")
            result = until(app.log, lambda v: v["counts"]["failed"] == 2)
            self.assertEqual([(r["label"], r["state"], r["reason"]) for r in result["rows"][:2]], [
                ("夜间增量", "waiting", "等待本人确认"), ("夜间增量", "started", None)
            ])
            self.assertFalse(any(r["label"] == "Agent 3" for r in result["rows"]))
            self.assertNotIn("_notices", app.get()["service"])
            sender.answer = True
        with closing(Book(self.home / "local", "local", readonly=True)) as book:
            book.verify()
            view = notification_delivery.project(book, self.app.now.isoformat())
            self.assertEqual(view["total"], 10)
            self.assertEqual(view["rows"][0]["reason"], "服务已正常停止")
            self.assertEqual(book.latest("task", self.app.now.isoformat())["status"], "WAITING_OWNER")
        self.app.now += timedelta(seconds=1)
        with self.app.running(sender) as app:
            restarted = until(app.log, lambda v: v["counts"]["accepted"] == 11)
            self.assertEqual(restarted["total"], 13)
            self.assertEqual(restarted["counts"]["failed"], 2)
            self.assertFalse(any(row["state"] == "interrupted" for row in restarted["rows"]))
        self.assertEqual(len(sender.calls), 16)
        self.assertEqual(len({key for _, key in sender.calls}), 16)
        self.assertEqual(sum("服务已正常停止" in text for text, _ in sender.calls), 2)

    def test_no_route_and_no_historical_catchup(self):
        with self.app.running() as app:
            view = until(app.log, lambda v: v["total"] == 3)
            self.assertEqual(view["counts"]["unavailable"], 3)
            self.assertEqual(view["channel"], "unavailable")
            self.assertFalse(any(r["attempts"] for r in view["rows"]))
        sink = Sink()
        self.app.now += timedelta(seconds=1)
        with self.app.running(sink) as app:
            v = until(app.log, lambda v: v["counts"]["accepted"] == 3)
            self.assertEqual(v["counts"]["unavailable"], 6)
        self.assertEqual(len(sink.calls), 6)

    def test_no_ready_when_bind_fails(self):
        sink = Sink()
        with patch.object(service, "server", side_effect=OSError), self.assertRaises(OSError):
            service.serve(self.home, 0, self.home / "empty", fetch=False, reader=False, notice_sender=sink)
        with closing(Book(self.home / "local", "local", readonly=True)) as book:
            self.assertFalse(book.latest(lifecycle.TOPIC, self.app.now.isoformat()))
        self.assertFalse(sink.calls)


def seed(home):
    """Fictitious reviewed directions and owner roster in a temporary product process."""
    import test_research_runtime as lab
    from test_company_census import dual_directory_records
    from trading_system.runtime import owner_flow
    from trading_system.runtime.inputs import Feed

    with closing(Book(home / "local", "local")) as b:
        feed = Feed(b)
        with b.transaction():
            for item in dual_directory_records():
                feed.put(dict(kind="news", record=item, available_at=item["available_at"]))
        at = lab.clock("23:50")
        owner_flow.refresh(b, at)
        census = b.latest("company_census", at)
        assert census["choice"] == b.latest("direction_handoff", at)["version"]
        assert not b.latest("direction_choice", at) and not b.latest("owner_receipt", at)
        owner_flow.decide(b, dict(census=census["version"], symbols=["UNIT", "OTHERA"]),
                          lambda: instant(lab.clock("23:52")), "empty")
        b.select(et(SUNDAY, "23:45").isoformat(), **lab.SETTINGS)


class LifecycleFlow(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.time = et(SUNDAY, "23:59")

    def engine(self):
        self.b = self.enterContext(closing(Book(self.home / "local", "local")))
        self.session = lifecycle.Session(self.b, clock=lambda: self.time.isoformat())
        self.addCleanup(self.session.close, self.b, orderly=True)
        self.e = Engine(self.b, SUNDAY, DAY, clock=lambda: self.time)
        return self.e

    def events(self):
        return [e for _, e, _ in self.b.rows(lifecycle.TOPIC, self.time.isoformat())]

    def report(self, event):
        return project_report.read(self.b, event["id"], self.time.isoformat())

    def test_missing_roster_does_not_run_agent_or_sign_a_card(self):
        e = self.engine()
        job = next(t for t in e.tasks(SUNDAY, None) if t.name == "agent3")
        self.assertTrue(e.execute(job))
        self.assertFalse(e.execute(job))
        self.assertEqual([(v["subject"], v["state"], v["reason"]) for v in self.events()], [
            ("night", "started", None), ("night", "waiting", "owner")
        ])
        self.assertFalse(self.b.latest("checkpoint", self.time.isoformat()))

    def test_workbench_general_uses_only_new_safe_briefs_and_separate_bots(self):
        from test_project_delivery import FixtureBridge

        seed(self.home)
        bridge = FixtureBridge()
        calls = []

        def send(text, **packet):
            calls.append((text, packet))
            return packet

        bridge.send = send
        app = Loopback(self.home)
        with app.running(bridge=bridge):
            until(app.log, lambda v: v["total"] == 3)
            app.jump("23:59")
            def done(view):
                return (view["total"] >= 15 and any(row["label"] == "日卡准备" and
                        row["state"] != "started" for row in view["rows"])
                        and all(row.get("project_report", {}).get("delivery") == "accepted"
                                for row in view["rows"]))
            view = until(app.log, done, timeout=20)
            self.assertEqual(view["project_channel"], "test")
            self.assertEqual(view["channel"], "unavailable")
            self.assertFalse(view["degraded"])
            self.assertEqual(view["total"], view["counts"]["unavailable"])
            self.assertNotIn("UNIT", str(view))
            self.assertNotIn("OTHERA", str(calls))
            self.assertNotIn("issuer-", str(view))
            for private in ("https", "本人", "训练样本", "观察记录", "来源与覆盖", "名单确认", "有效样本不足"):
                self.assertNotIn(private, str(calls))
            reports = [r["project_report"] for r in view["rows"] if r["label"] == "Training"]
            self.assertEqual(len(reports), 2)
            terminal = next(r for r in reports if r["detail"])
            self.assertIn("训练样本 0 条", terminal["detail"])
            self.assertIn("有效样本不足", terminal["summary"])
            self.assertEqual(view, app.log())
            self.assertIsNone(app.get()["service"]["error"])
        messages = [(msg, data) for msg, data in calls if "Agent 3｜" in msg]
        self.assertEqual(len(messages), 2)
        self.assertIn("开工", messages[0][0])
        self.assertEqual({data["role"] for _, data in messages}, {"agent3"})
        for msg, data in calls:
            identity = bridge.approved["bots"][data["role"]]
            self.assertEqual(data["bot"], identity["bot"])
            self.assertEqual(data["app"], identity["app"])
        self.assertEqual(len(calls), len({data["idempotency_key"] for _, data in calls}))
        with closing(Book(self.home / "local", "local", readonly=True)) as b:
            b.verify()
            self.assertIsNone(b.latest("fault", app.now.isoformat()))
            self.assertIsNotNone(b.latest("roster_gate", app.now.isoformat()))
            self.assertEqual(b.latest("training", app.now.isoformat())["samples"], 0)

    def test_early_close_no_duplicate_per_minute_and_no_missed_slot_launch(self):
        day = "2026-11-27"
        self.time = et(day, "09:10")
        self.engine()
        self.b.select(self.time.isoformat(), **TEST)
        e = Engine(self.b, day, day, clock=lambda: self.time)
        tasks = e.tasks(day, TEST)
        entries = [t for t in tasks if t.name == "slot"]
        self.time = entries[0].when + timedelta(seconds=3)
        e.execute(entries[0])
        self.assertFalse(self.events())
        for job in entries[1:4]:
            self.time = job.when
            self.assertTrue(e.execute(job))
            self.assertFalse(e.execute(job))
        starts = self.events()
        subjects = {"intraday", "evaluation", "market", "part2", "transform"}
        self.assertEqual(Counter(e["subject"] for e in starts), Counter(subjects))
        self.assertTrue(all(e["state"] == "started" for e in starts))
        for job in [t for t in tasks if t.name == "settle"]:
            self.time = job.when
            e.execute(job)
        self.assertEqual(self.time.hour, 13)
        ends = self.events()[len(starts):]
        self.assertEqual(Counter(e["subject"] for e in ends), Counter(subjects))
        self.assertEqual({e["run"] for e in starts}, {e["run"] for e in ends})
        self.assertEqual({e["subject"]: e["reason"] for e in ends}, {
            "market": "prices", "evaluation": "samples", "part2": "no_issue", "intraday": "no_issue",
            "transform": "held",
        })
        closed = next(x for x in ends if x["subject"] == "part2")
        self.assertIn("已处理 3 个时格", self.report(closed)["detail"])
        self.b.verify()

    def test_no_claim_of_shutdown_after_process_loss(self):
        self.engine()
        self.session.on_ready(self.b)
        self.session.on_ready(self.b)
        abandoned = self.events()
        self.assertEqual(len(abandoned), 3)
        self.b.close()  # No service close() receipt.
        self.session.closed = True
        self.time += timedelta(seconds=30)
        self.engine()
        old = self.events()[3:]
        self.assertEqual(len(old), 3)
        self.assertEqual({r["run"] for r in old}, {r["run"] for r in abandoned})
        self.assertTrue(all(r["state"] == "interrupted" and r["reason"] == "unconfirmed" for r in old))
        self.assertFalse(any("正常停止" in str(self.report(r)) for r in old))
        self.session.on_ready(self.b)
        self.session.close(self.b, orderly=True)
        self.session.close(self.b, orderly=True)
        self.assertEqual(len(self.events()), 12)
        self.assertEqual(sum(x["reason"] == "stopped" for x in self.events()), 1)
        self.b.verify()

    def test_rollback_does_not_report_success(self):
        e = self.engine()
        self.b.select(et(SUNDAY, "23:45").isoformat(), **TEST)
        job = next(t for t in e.tasks(SUNDAY, TEST) if t.name == "prepare")
        with patch("trading_system.runtime.daily.prior", side_effect=RuntimeError("private-annotation")):
            with self.assertRaises(RuntimeError):
                e.execute(job)
        self.assertFalse(self.b.read("task", job.key))
        self.assertFalse(any(x["state"] == "completed" for x in self.events()))
        self.assertIn(("card", "failed"), [(e["subject"], e["state"]) for e in self.events()])
        self.assertNotIn("private-annotation", str([self.report(e) for e in self.events()]))
        self.b.verify()

    def test_no_dispatch_or_logging_from_a_replay_or_fixture(self):
        for mode in ("fixture", "replay"):
            with closing(Book(self.home / mode, mode)) as b:
                with self.assertRaisesRegex(ValueError, "NOTICE_MODE"):
                    lifecycle.Session(b, clock=lambda: self.time.isoformat(), sender=Sink())
                self.assertFalse(lifecycle.emit(b, "part1", "fake", "started"))
                self.assertIsNone(notification_delivery.project(b, self.time.isoformat()))
                self.assertIsNone(project_report.read(b, "fake", self.time.isoformat()))
                self.assertFalse(b.latest(lifecycle.TOPIC, self.time.isoformat()))


    def test_last_settlement_failure_cannot_announce_completion(self):
        e = self.engine()
        self.b.select(self.time.isoformat(), **TEST)
        tasks = e.tasks(DAY, TEST)
        first = next(t for t in tasks if t.name == "slot")
        last = [t for t in tasks if t.name == "settle"][-1]
        self.time = first.when
        e.execute(first)
        self.time = last.when
        with patch("trading_system.runtime.outcomes.settle_minutes", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                e.execute(last)
        self.assertFalse(self.b.has(last.key))
        self.assertEqual({r["state"] for r in self.events()}, {"started", "failed"})
        self.assertIsNone(self.session.intraday)

    def test_only_real_legs_fail_and_a_new_segment_keeps_its_own_ids(self):
        e = self.engine()
        self.b.select(self.time.isoformat(), **TEST)
        slots = [t for t in e.tasks(DAY, TEST) if t.name == "slot"]
        self.time = slots[0].when
        with patch.object(e.feed, "minutes", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                e.execute(slots[0])
        failed = self.events()
        self.assertEqual({v["subject"] for v in failed}, {"intraday", "market", "evaluation"})
        self.assertEqual(Counter(v["state"] for v in failed), dict(started=3, failed=3))
        self.time = slots[1].when
        e.execute(slots[1])
        self.session.close(self.b, orderly=True)
        later = self.events()[len(failed):]
        self.assertEqual(Counter(v["state"] for v in later), dict(started=5, paused=5))
        self.assertTrue({v["run"] for v in later}.isdisjoint(v["run"] for v in failed))

    def test_data_reception_scoring_and_prediction_have_distinct_outcomes(self):
        e = self.engine()
        self.b.select(self.time.isoformat(), **TEST)
        tasks = e.tasks(DAY, TEST)
        slot = next(t for t in tasks if t.name == "slot")
        self.time = slot.when
        # Only the three feeds pass this stub. It cannot supply an eligible daily card.
        features = dict(quality=dict(feeds={leg: dict(bars=2) for leg in ("symbol", "market", "sector")}),
                        gaps=["PRIOR_UNAVAILABLE"])
        with patch("trading_system.runtime.signal.features", return_value=features):
            e.execute(slot)
        self.assertFalse(self.b.read("slot", DAY + "/0")["prediction"].get("mean_bps"))
        for task in (t for t in tasks if t.name == "settle"):
            self.time = task.when
            at_close = task.when.hour == 16
            with patch("trading_system.runtime.outcomes.settle_minutes", return_value=int(at_close)):
                e.execute(task)
            if not at_close:
                self.assertEqual(len(self.events()), 5)
        states = {r["subject"]: r for r in self.events() if r["state"] != "started"}
        self.assertEqual(states["market"]["state"], "completed")
        self.assertEqual(states["evaluation"]["state"], "completed")
        self.assertEqual(states["part2"]["state"], "paused")
        self.assertIn("成熟标签 1 条", self.report(states["evaluation"])["detail"])
        self.assertIn("三路行情齐备 1 格", self.report(states["market"])["detail"])

    def test_report_rejects_swapped_version_even_with_a_valid_outer_message(self):
        from trading_system.core import canonical, digest
        self.engine()
        for k in ("first", "second"):
            lifecycle.emit(self.b, "agent1", k, "started")
            def done():
                self.b.send("research_notes", k, dict(role="agent1", checks=["raw"] * len(k), gaps=[k]))
                lifecycle.emit(self.b, "agent1", k, "completed")
            self.b.once("run/" + k, self.time.isoformat(), done)
        first, second = [r for r in self.events() if r["state"] == "completed"]
        report = self.report(first)
        self.assertIn("公开线索 5 条", report["summary"])
        self.assertNotIn("raw", str(report))
        projection = project_report.read(self.b, first["id"], self.time.isoformat(), public=True)
        self.assertEqual(set(projection), {"title", "public_summary", "sender", "id", "version", "binding"})
        self.assertNotIn("线索", str(projection))
        self.assertNotIn("5 条", str(projection))
        self.assertNotIn("https", str(projection))
        self.assertNotEqual(report["version"], self.report(second)["version"])
        self.assertIsNone(project_report.read(self.b, first["id"], (self.time-timedelta(seconds=1)).isoformat()))
        topic, key = project_report.REPORT, first["id"]
        record = self.b.read(topic, key)
        record["source"] = self.b.read(topic, second["id"])["source"]
        record.pop("version")
        record["version"] = digest(canonical(record))
        stamp = self.b.conn.execute("SELECT at FROM messages WHERE topic=? AND id=?", (topic, key)).fetchone()[0]
        fingerprint = digest(canonical([topic, key, stamp, record]))
        self.b.conn.execute("UPDATE messages SET body=?, version=? WHERE topic=? AND id=?",
                            (canonical(record), fingerprint, topic, key))
        self.assertIsNone(self.report(first))
        self.assertIsNone(project_report.read(self.b, key, self.time.isoformat(), public=True))
        self.assertIsNotNone(self.report(second))
