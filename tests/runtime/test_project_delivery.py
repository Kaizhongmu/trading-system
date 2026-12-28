"""Private journal and a synthetic public channel. No external requests or accounts."""
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, current_thread
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import canonical, digest
from trading_system.runtime import lifecycle, notification_delivery, project_report
from trading_system.runtime import project_delivery as delivery
from trading_system.runtime.book import Book

NOW = "2026-12-27T22:10:00-05:00"
LATER = "2026-12-27T22:11:00-05:00"


def token(value):
    return digest(canonical(value))


class FixtureBridge:
    channel = "test"

    def __init__(self):
        bots = {role: dict(app=token(["app", role]), bot=token(["bot", role]))
                for role in lifecycle.AGENTS}
        self.approved = dict(kind="public_channel", name="general", verified=True,
                             workspace=token("workspace"), conversation=token("general"),
                             revision=token("v1"), bots=bots)
        self.target = deepcopy(self.approved)
        self.calls = []
        self.handle = lambda packet: packet

    def send(self, text, *, role, app, bot, binding, version, idempotency_key):
        packet = dict(role=role, app=app, bot=bot, binding=binding,
                      version=version, idempotency_key=idempotency_key)
        self.calls.append((text, packet))
        return self.handle(packet)


class ProjectDelivery(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.book = self.enterContext(closing(Book(self.home / "local", "local")))
        self.bridge = FixtureBridge()
        self.at = NOW
        self.cancelled = Event()
        # Synchronous drains expose exact crash and recipient-change boundaries.
        with patch.object(notification_delivery, "start", return_value=None):
            self.session = lifecycle.Session(self.book, project_bridge=self.bridge, clock=self.clock)
        self.route = self.bridge, self.session.instance
        self.addCleanup(self.session.close, self.book, orderly=True)

    def clock(self):
        return self.at

    def put(self, scope="sample", role="agent3"):
        self.assertTrue(lifecycle.emit(self.book, role, scope, "started"))
        key = lifecycle.transition_id(self.session.key(role, scope), "started")
        return project_report.read(self.book, key, self.at, public=True)

    def drain(self, route=None):
        delivery.drain(self.book, route or self.route, self.clock, self.cancelled)

    def test_only_verified_general_and_matching_scope_accepted(self):
        row = self.put()
        self.assertRegex(row["binding"], "^[0-9a-f]{64}$")
        self.assertIsNone(delivery.binding(None, "agent3"))
        for change in (dict(verified=False), dict(verified=1), dict(kind="owner_dm"),
                       dict(kind="private_channel"), dict(kind="group"), dict(name="another"),
                       dict(workspace=token("other")), dict(revision=token("changed")),
                       dict(conversation=token("other")), dict(extra=token("unexpected")),
                       dict(conversation="not-a-token")):
            with self.subTest(change=change), patch.dict(self.bridge.target, change):
                self.assertIsNone(delivery.binding(self.route, "agent3"))
                self.drain()
        with patch.object(self.bridge, "channel", "connected"):
            self.drain()
        for invalid in (None, self.bridge.target, dict(self.bridge.target, verified=False)):
            with patch.object(self.bridge, "approved", invalid):
                self.assertIsNone(delivery.binding(self.route, "agent3"))
                self.drain()
        for change in (dict(kind="owner_dm"), dict(kind="private_channel"), dict(name="other")):
            with patch.dict(self.bridge.target, change), patch.dict(self.bridge.approved, change):
                self.assertIsNone(delivery.binding(self.route, "agent3"))
                self.drain()
        for key in ("workspace", "conversation", "revision"):
            self.bridge.target[key] = self.bridge.approved[key] = token("changed-" + key)
            self.assertNotEqual(delivery.binding(self.route, "agent3"), row["binding"])
            self.drain()
        self.assertFalse(self.bridge.calls)

    def test_duplicate_or_unknown_bots_refused_and_missing_role_never_falls_back(self):
        for field in ("app", "bot", "unknown"):
            bots = deepcopy(self.bridge.target["bots"])
            if field == "unknown":
                bots["other"] = bots.pop("agent2")
            else:
                bots["agent2"][field] = bots["agent1"][field]
            with patch.dict(self.bridge.target, bots=bots), patch.dict(self.bridge.approved, bots=deepcopy(bots)):
                self.assertIsNone(delivery.binding(self.route, "agent3"))
        for target in (self.bridge.target, self.bridge.approved):
            del target["bots"]["agent3"]
        self.assertIsNone(delivery.binding(self.route, "agent3"))
        self.assertIsNotNone(delivery.binding(self.route, "controller"))
        self.put()
        self.drain()
        self.assertFalse(self.bridge.calls)

    def test_no_retroactive_delivery_after_restart_disabled_channel_or_replay(self):
        row = self.put()
        self.session.project_bindings.clear()
        unbound = self.put("disabled")
        self.assertEqual(delivery.status(self.book, unbound, NOW), "unavailable")
        self.session.close(self.book, orderly=False)
        with closing(Book(self.home / "local", "local")) as restarted:
            session = lifecycle.Session(restarted, project_bridge=self.bridge, clock=self.clock)
            session.close(restarted, orderly=True)
            self.assertNotEqual(row["binding"], session.project_bindings["agent3"])
            interrupted = lifecycle.transition_id(self.session.key("agent3", "sample"), "interrupted")
            local = project_report.read(restarted, interrupted, NOW)
            self.assertIsNone(local["binding"])
            self.assertIn("上次运行缺少结束回执", local["detail"])
            restarted.verify()
        with closing(Book(self.home / "replay", "replay")) as replay:
            delivery.drain(replay, self.route, self.clock, self.cancelled)
            self.assertEqual(delivery.status(replay, row, NOW), "unavailable")
        self.assertFalse(self.bridge.calls)

    def test_transition_required_and_public_projection_must_match_role(self):
        row = self.put()
        for altered in (dict(row, sender="agent1"), dict(row, detail="private"),
                        dict(row, summary="private"), dict(row, title="private"),
                        dict(row, public_summary="private"), dict(row, version=token("other")), None):
            with patch.object(project_report, "read", return_value=altered) as read:
                self.drain()
                read.assert_called_once_with(self.book, row["id"], NOW, public=True)
        self.assertFalse(self.bridge.calls)
        with self.assertRaises(RuntimeError):
            def rollback():
                lifecycle.emit(self.book, "agent1", "rollback", "started")
                self.drain()
                raise RuntimeError("rollback")
            self.book.once("rollback", NOW, rollback)
        self.assertFalse(self.bridge.calls)
        self.drain()
        self.assertEqual(len(self.bridge.calls), 1)

    def test_stage_cannot_finish_another_stage_under_the_shared_controller(self):
        opening = self.put(role="night")
        run = self.session.key("night", "sample")
        self.assertTrue(self.session.put(self.book, run, "directions", "completed", "sent"))
        self.drain()
        self.assertEqual([packet["idempotency_key"] for _, packet in self.bridge.calls], [opening["id"]])
        end = project_report.read(self.book, lifecycle.transition_id(run, "completed"), NOW)
        self.assertIsNone(end["binding"])
        self.book.verify()

    def test_completion_before_actual_start_cannot_be_sent_even_after_clock_recovers(self):
        self.at = LATER
        opening = self.put()
        self.at = NOW
        self.assertTrue(lifecycle.emit(self.book, "agent3", "sample", "completed"))
        self.drain()
        self.assertFalse(self.bridge.calls)
        self.at = LATER
        self.drain()
        self.assertEqual([packet["idempotency_key"] for _, packet in self.bridge.calls], [opening["id"]])
        self.book.verify()

    def test_route_changed_during_send_is_uncertain_even_with_matching_echo(self):
        row = self.put()

        def changed(packet):
            self.bridge.target["conversation"] = self.bridge.approved["conversation"] = token("different")
            return packet

        self.bridge.handle = changed
        self.drain()
        self.bridge.target["conversation"] = self.bridge.approved["conversation"] = token("general")
        self.drain()
        self.assertEqual(delivery.status(self.book, row, NOW), "uncertain")
        self.assertEqual(len(self.bridge.calls), 1)
        self.book.verify()

    def test_clock_rollback_before_reservation_does_not_lose_or_backdate_the_notice(self):
        self.at = LATER
        row = self.put()
        binding = delivery.binding

        def rewind(*args):
            self.at = NOW
            return binding(*args)

        with patch.object(delivery, "binding", side_effect=rewind):
            self.drain()
        self.assertIsNone(self.book.read("project_attempt", row["id"]))
        self.assertFalse(self.bridge.calls)
        self.at = LATER
        self.drain()
        self.assertEqual(len(self.bridge.calls), 1)
        self.assertEqual(delivery.status(self.book, row, LATER), "accepted")
        self.book.verify()

    def test_wrong_ack_lost_receipt_and_failure_never_retry(self):
        def timeout(packet):
            raise TimeoutError("private bridge failure")

        changes = ("binding", "version", "idempotency_key", "role", "app", "bot")
        cases = [(lambda p, k=k: dict(p, **{k: token("other")}), "uncertain") for k in changes]
        cases.extend([(lambda p: False, "failed"), (timeout, "uncertain")])
        for i, (handle, state) in enumerate(cases):
            row = self.put(str(i))
            self.bridge.handle = handle
            self.drain()
            self.drain()
            self.assertEqual(delivery.status(self.book, row, NOW), state)
            self.assertEqual(len(self.bridge.calls), i + 1)
        self.bridge.handle = lambda p: p
        row = self.put("crash")
        original = self.book.send

        def lose_ack(topic, *args):
            if topic == "project_receipt":
                raise OSError("lost acknowledgement")
            return original(topic, *args)

        with patch.object(self.book, "send", side_effect=lose_ack):
            self.drain()
        self.drain()
        self.assertEqual(delivery.status(self.book, row, NOW), "uncertain")
        self.assertEqual(len(self.bridge.calls), len(cases) + 1)
        self.book.verify()

    def test_bot_change_while_reserving_is_blocked_before_transport(self):
        row = self.put()
        original = self.book.once

        def rotate(job, *args):
            saved = original(job, *args)
            if job.startswith("project_attempt/"):
                self.bridge.target["bots"]["agent3"]["bot"] = token("replacement")
            return saved

        with patch.object(self.book, "once", side_effect=rotate):
            self.drain()
        self.assertFalse(self.bridge.calls)
        self.assertEqual(delivery.status(self.book, row, NOW), "blocked")

    def test_frozen_version_and_clock_visibility_outside_write_lock(self):
        row = self.put()
        observed = []

        def inspect(packet):
            self.assertFalse(self.book.conn.in_transaction)
            observed.append(delivery.status(self.book, row, self.at))
            return packet

        self.at = LATER
        self.bridge.handle = inspect
        self.drain()
        self.drain()
        self.assertEqual(observed, ["sending"])
        self.assertEqual(delivery.status(self.book, row, NOW), "queued")
        self.assertEqual(delivery.status(self.book, row, LATER), "accepted")
        for changed in (dict(version=token("bad")), dict(public_summary="altered")):
            self.assertEqual(delivery.status(self.book, dict(row, **changed), LATER), "blocked")


class ProjectHandoff(TestCase):
    def test_real_lifecycle_one_public_message_each_local_details_stay_private(self):
        home = Path(self.enterContext(TemporaryDirectory())).resolve()
        book = self.enterContext(closing(Book(home / "local", "local")))
        bridge, threads = FixtureBridge(), []

        def inspect(packet):
            threads.append(current_thread())
            return packet

        def finish():
            book.send("research_notes", "sample", dict(role="agent3", checks=["private-original"], gaps=[]))
            lifecycle.emit(book, "agent3", "sample", "completed")

        bridge.handle = inspect
        session = lifecycle.Session(book, project_bridge=bridge, clock=lambda: NOW)
        try:
            lifecycle.emit(book, "agent3", "sample", "started")
            book.once("sample-response", NOW, finish)
            lifecycle.emit(book, "night", "sample", "started")
            session.wake()
            deadline = monotonic() + 3
            while monotonic() < deadline and len(bridge.calls) < 3:
                sleep(0.01)
            session.wake()
        finally:
            session.close(book, orderly=True)
        self.assertFalse(session.degraded)
        self.assertEqual(threads, [session.worker.thread] * 3)
        self.assertEqual([packet["role"] for _, packet in bridge.calls], ["agent3", "agent3", "controller"])
        for text, packet in bridge.calls:
            public = project_report.read(book, packet["idempotency_key"], NOW, public=True)
            self.assertEqual(text, public["title"] + "\n" + public["public_summary"])
            self.assertEqual(public["version"], packet["version"])
            pair = bridge.approved["bots"][packet["role"]]
            self.assertEqual((packet["app"], packet["bot"]), (pair["app"], pair["bot"]))
        for secret in ("private-original", "公开线索", "工作内容"):
            self.assertNotIn(secret, str(bridge.calls))
        rows = notification_delivery.project(book, NOW)["rows"]
        self.assertEqual([r["project_report"]["delivery"] for r in rows], ["accepted"] * 3)
        self.assertEqual([r["delivery"] for r in rows], ["unavailable"] * 3)
        self.assertIn("公开线索 1 条", rows[1]["project_report"]["detail"])
        book.verify()
