"""Synthetic local journals and an in-process adapter. No external phone or transport."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import Mock, patch

from trading_system.core import canonical, digest
from trading_system.runtime import lifecycle, notification_delivery as delivery
from trading_system.runtime.book import Book

NOW = "2026-12-27T23:59:00-05:00"
LATER = "2026-12-28T00:00:00-05:00"


def event(name="run", state="started", **kw):
    run = digest(canonical(name))
    return dict(dict(
        id=lifecycle.transition_id(run, state), run=run, at=NOW, kind="agent",
        subject="agent3", state=state, reason=None, channel="test",
    ), **kw)


def put(book, e, at=NOW):
    return book.once("synthetic/" + e["id"], at, lambda: book.send(lifecycle.TOPIC, e["id"], e))


class NotificationDelivery(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.book = self.enterContext(closing(Book(self.home / "local", "local")))
        self.sender = Mock(channel="test")
        self.sender.send.return_value = True
        self.at = NOW

    def start(self):
        worker = delivery.start(self.book, self.sender, clock=lambda: self.at)
        self.addCleanup(worker.close)
        return worker

    def view(self, **kw):
        return delivery.project(self.book, self.at, channel="test", **kw)

    def wait(self, **expected):
        stop = monotonic() + 4
        while monotonic() < stop:
            state = self.view()
            if all(state["counts"][k] == v for k, v in expected.items()):
                return state
            sleep(0.01)
        self.fail((state["counts"], expected))

    def test_two_workers_retries_and_restart_share_one_receipt(self):
        e = event()
        self.assertTrue(put(self.book, e))
        self.assertFalse(put(self.book, e))
        self.assertEqual(self.view()["counts"]["queued"], 1)
        workers = [self.start(), self.start()]
        for w in workers:
            w.wake()
            w.wake()
        view = self.wait(accepted=1)
        self.assertEqual(view["rows"][0]["attempts"], 1)
        self.assertEqual(view["rows"][0]["channel"], "test")
        for w in workers:
            w.close()
        with closing(Book(self.home / "local", "local")) as restarted:
            delivery.start(restarted, self.sender, clock=lambda: LATER).close()
            restarted.verify()
            self.assertEqual(delivery.project(restarted, LATER)["rows"], view["rows"])
        self.sender.send.assert_called_once_with(lifecycle.describe(e)["text"], idempotency_key=e["id"])

    def test_sender_rejects_or_times_out_without_retry_or_detail_leak(self):
        self.sender.send.side_effect = [False, TimeoutError("private-provider-detail"), True]
        for i in range(3):
            put(self.book, event(i))
        self.start()
        v = self.wait(accepted=1, uncertain=1, failed=1)
        self.assertEqual([r["delivery"] for r in v["rows"]], ["accepted", "uncertain", "failed"])
        self.assertEqual(self.view(limit=1)["total"], 3)
        self.assertEqual(len(self.view(limit=1)["rows"]), 1)
        self.start().close()
        self.assertEqual(self.sender.send.call_count, 3)
        self.assertNotIn("private-provider-detail", str(v))
        self.assertFalse(any(b"private-provider-detail" in data
                             for (data,) in self.book.conn.execute("SELECT body FROM messages")))

    def test_failed_ack_after_external_acceptance_never_resends(self):
        put(self.book, event())
        original = Book.once

        def lose_ack(book, job, at, work):
            if job.startswith("notice_delivery/"):
                raise OSError("simulated loss before ack")
            return original(book, job, at, work)

        with patch.object(Book, "once", lose_ack):
            worker = self.start()
            self.wait(uncertain=1)
            worker.close()
        self.start().close()
        self.assertEqual(self.sender.send.call_count, 1)
        self.assertEqual(self.view()["counts"]["uncertain"], 1)
        self.book.verify()

    def test_service_start_and_shutdown_wake_only_on_commits(self):
        session = lifecycle.Session(self.book, clock=lambda: self.at, sender=self.sender)
        try:
            session.on_ready(self.book)
            started = self.wait(accepted=3)
            self.assertEqual({r["state"] for r in started["rows"]}, {"started"})
            with self.assertRaises(RuntimeError):
                def rollback():
                    session.put(self.book, session.key("agent3", "rollback"), "agent3", "started")
                    self.assertIsNone(self.view())
                    raise RuntimeError("rollback")
                self.book.once("rollback", NOW, rollback)
        finally:
            session.close(self.book, orderly=True)
        finished = self.wait(accepted=6)
        self.assertEqual(finished["total"], 6)
        self.assertEqual([r["state"] for r in finished["rows"][:3]], ["completed"] * 3)
        self.assertEqual(self.sender.send.call_count, 6)
        self.book.verify()

    def test_slow_shutdown_leaves_unattempted_messages_for_restart(self):
        entered, release = Event(), Event()

        def hold(*args, **kwargs):
            entered.set()
            return release.wait(5)

        self.sender.send.side_effect = hold
        put(self.book, event(1))
        put(self.book, event(2))
        worker = self.start()
        try:
            self.assertTrue(entered.wait(3))
            worker.close()
        finally:
            release.set()
        self.wait(accepted=1, queued=1)
        self.start()
        self.wait(accepted=2)
        self.assertEqual([call.kwargs["idempotency_key"] for call in self.sender.send.call_args_list],
                         [event(1)["id"], event(2)["id"]])

    def test_sender_latency_never_blocks_a_business_write(self):
        entered, release = Event(), Event()

        def hold(*args, **kwargs):
            entered.set()
            return release.wait(5)

        self.sender.send.side_effect = hold
        put(self.book, event())
        worker = self.start()
        try:
            self.assertTrue(entered.wait(3))
            self.assertEqual(self.view()["counts"]["sending"], 1)
            self.book.conn.execute("PRAGMA busy_timeout=100")
            self.assertTrue(self.book.once("next-slot", NOW, lambda: self.book.send("slot", "one", {})))
            self.assertTrue(put(self.book, event(state="waiting", reason="owner")))
            worker.wake()
        finally:
            release.set()
        v = self.wait(accepted=2)
        self.assertEqual(v["rows"][0]["state"], "waiting")
        self.assertEqual(v["rows"][0]["reason"], "等待本人确认")

    def test_unavailable_malformed_and_replay_do_not_dispatch(self):
        for row in (event(1, channel="unavailable"), event(2, reason="unexpected"),
                    event(3, subject="invalid"), event(4, extra="private")):
            put(self.book, row)
        self.assertIsNone(delivery.start(self.book).thread)
        self.assertIsNone(delivery.start(self.book, Mock(channel="connected")).thread)
        self.start().close()
        self.sender.send.assert_not_called()
        view = self.view()
        self.assertEqual((view["total"], view["counts"]["unavailable"]), (1, 1))
        for mode in ("replay", "fixture"):
            with closing(Book(self.home / mode, mode)) as replay:
                put(replay, event())
                self.assertIsNone(delivery.start(replay, self.sender).thread)
                self.assertIsNone(delivery.project(replay, NOW))
        self.sender.send.assert_not_called()

    def test_actual_and_registered_times_and_uncommitted_writes(self):
        with self.assertRaises(RuntimeError):
            def fail():
                self.book.send(lifecycle.TOPIC, event()["id"], event())
                raise RuntimeError("rollback")
            self.book.once("rollback", NOW, fail)
        put(self.book, event(1, at=LATER))
        put(self.book, event(2), at=LATER)
        self.start().close()
        self.sender.send.assert_not_called()
        self.assertEqual(self.view()["total"], 0)
        self.at = LATER
        self.start()
        self.wait(accepted=2)
        self.assertEqual(delivery.project(self.book, NOW)["total"], 0)
        self.assertEqual(self.sender.send.call_count, 2)
