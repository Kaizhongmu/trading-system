"""Actual subscription dispatch with a synthetic child and no external connections."""
from contextlib import closing
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import canonical
from trading_system.runtime import briefs, lifecycle, service, subscription
from trading_system.runtime.book import Book, selection
from trading_system.runtime.clock import et

DAY = "2026-11-27"
SETTINGS = selection("UNIT", "MKT", "SECT")


def response(*, leads=True):
    item = dict(title="private-title", publisher="fixture", url="https://example.invalid/lead",
                date=DAY, finding="test", limitation="test")
    note = dict(overview="fixture", items=[item] if leads else [], gaps=[])
    rows = [
        dict(type="item.completed", item=dict(type="web_search")),
        dict(type="item.completed", item=dict(type="agent_message", text=canonical(note).decode())),
        dict(type="turn.completed", usage=dict(input_tokens=1, output_tokens=2)),
    ]
    return b"\n".join(map(canonical, rows)), None


class SubscriptionNotices(TestCase):
    def setUp(self):
        self.now = et(DAY, "20:30")
        self.runtime = dict(subscription=True)
        self.stop = Event()
        home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.book = self.enterContext(closing(Book(home / "local", "local")))
        self.book.select(et(DAY, "20:00").isoformat(), **SETTINGS)
        self.revision = self.book.selection_revision()
        self.session = lifecycle.Session(self.book, clock=self.stamp)
        self.addCleanup(self.session.close, self.book, orderly=True)
        self.state = dict(due=True, roster="frozen", members=["UNIT"],
                          proposal="proposal", choice="choice", needed=["UNIT"],
                          direction_refs={"UNIT": ["ref"]},
                          selected=[dict(ref="ref", category="test", article_refs=[])])
        self.enterContext(patch.object(briefs, "clearance", return_value=self.state))
        self.enterContext(patch.object(service, "now", side_effect=lambda: self.now))
        self.enterContext(patch.object(subscription, "_now", side_effect=self.stamp))
        self.preflight = self.enterContext(patch.object(subscription, "preflight"))
        self.enterContext(patch.object(subscription, "client", return_value=("/fixture", {})))
        self.spawn = self.enterContext(patch.object(subscription.subprocess, "Popen"))
        self.child = self.spawn.return_value.__enter__.return_value
        self.child.returncode = self.child.poll.return_value = 0
        self.child.communicate.return_value = response()

    def stamp(self):
        return self.now.isoformat()

    def invoke(self, role="agent3"):
        return subscription.run(self.book, SETTINGS, role, runtime=self.runtime,
                                stop=self.stop.is_set, selection_revision=self.revision)

    def notices(self):
        rows = [row for _, row, _ in self.book.rows(lifecycle.TOPIC, self.stamp())]
        self.assertNotIn("private-title", str(rows))
        self.assertNotIn("UNIT", str(rows))
        return [(r["subject"], r["state"], r["reason"]) for r in rows]

    def test_product_dispatch_and_retry_share_one_launch_per_role(self):
        expected = []
        for role, stage in (("agent1", "discovery"), ("agent2", "profiles"),
                            ("agent3", "night"), ("learning", "study")):
            def inspect(*args, **kw):
                self.assertEqual(self.notices(), expected)
                self.assertIsNone(self.book.read("usage", DAY + "/" + role))
                return response()

            expected.extend([(stage, "started", None), (role, "started", None)])
            self.child.communicate.side_effect = inspect
            service._dispatch(self.book, SETTINGS, self.revision, self.now, self.runtime, self.stop)
            expected.extend([(role, "completed", None), (stage, "waiting", "evidence")])
            self.assertEqual(self.notices(), expected)
            self.assertEqual(self.invoke(role)["status"], "leads")
            self.assertTrue(self.book.read("research_notes", DAY + "/" + role)["checks"])
            self.assertEqual(self.notices(), expected)
        self.assertEqual(self.spawn.call_count, 4)
        self.book.verify()

    def test_individual_switches_before_reservation_and_after_preflight(self):
        self.runtime["search_roles"] = ["agent2"]
        self.assertEqual(self.invoke("agent1")["status"], "DEFERRED")
        self.preflight.assert_not_called()
        self.preflight.side_effect = lambda: self.runtime.update(search_roles=["agent3"])
        self.assertEqual(self.invoke("agent2")["status"], "DEFERRED")
        self.spawn.assert_not_called()
        self.assertFalse(self.book.has("request/" + DAY + "/agent2"))
        self.preflight.side_effect = None
        service._dispatch(self.book, SETTINGS, self.revision, self.now, self.runtime, self.stop)
        self.assertEqual(self.spawn.call_count, 1)
        self.assertTrue(self.book.has("request/" + DAY + "/agent3"))
        self.assertFalse(self.book.has("request/" + DAY + "/agent1"))
        self.assertFalse(self.book.has("request/" + DAY + "/learning"))
        self.runtime["subscription"] = False
        self.assertEqual(self.invoke("learning")["status"], "DEFERRED")

    def test_denied_preflight_or_spawn_error_is_not_a_started_call(self):
        self.state["roster"] = None
        self.assertEqual(self.invoke()["status"], "DEFERRED")
        self.preflight.assert_not_called()
        self.preflight.side_effect = ValueError("SUBSCRIPTION_HOLD")
        with self.assertRaisesRegex(ValueError, "SUBSCRIPTION_HOLD"):
            self.invoke("agent1")
        self.spawn.assert_not_called()
        self.preflight.side_effect = None
        self.spawn.side_effect = OSError("no child")
        self.assertEqual(self.invoke("learning")["status"], "failed")
        self.assertEqual(self.notices(), [])

    def test_no_evidence_and_nonzero_exit_do_not_complete(self):
        self.child.communicate.return_value = response(leads=False)
        self.assertEqual(self.invoke()["status"], "no_evidence")
        self.assertEqual(self.notices()[-2:], [("agent3", "waiting", "sources"),
                                               ("night", "waiting", "sources")])
        self.child.returncode = 1
        self.child.communicate.return_value = response()
        self.assertEqual(self.invoke("learning")["status"], "failed")
        self.assertEqual(self.notices()[-2:], [("learning", "failed", "error"),
                                               ("study", "failed", "error")])
        self.assertFalse(self.book.read("research_notes", DAY + "/learning"))

    def test_changed_authority_or_expired_window_cannot_deliver_leads(self):
        def withdraw(*args, **kw):
            self.state["roster"] = "replacement"
            return response()

        self.child.communicate.side_effect = withdraw
        self.assertEqual(self.invoke()["reason"], "DISPATCH_CHANGED")
        self.assertEqual(self.notices()[-2:], [("agent3", "interrupted", "changed"),
                                               ("night", "interrupted", "changed")])

        def expire(*args, **kw):
            self.now = et(DAY, "23:00")
            return response()

        self.child.communicate.side_effect = expire
        self.assertEqual(self.invoke("learning")["reason"], "DISPATCH_CHANGED")
        self.assertEqual(self.notices()[-2:], [("learning", "interrupted", "late"),
                                               ("study", "interrupted", "late")])
        self.assertIsNone(self.book.latest("research_notes", self.stamp()))

    def test_cancelled_child_is_interrupted(self):
        def cancel(*args, **kw):
            self.stop.set()
            raise TimeoutExpired("test", 1)

        self.child.communicate.side_effect = cancel
        self.child.poll.return_value = None
        self.assertEqual(self.invoke()["reason"], "SESSION_CANCELLED")
        self.child.terminate.assert_called_once()
        self.assertEqual(self.notices()[-2:], [("agent3", "interrupted", "cancelled"),
                                               ("night", "interrupted", "cancelled")])

    def test_rollback_cannot_publish_success_or_restart_reserved_provider(self):
        original = self.book.send

        def fail(topic, key, value):
            if topic == "research_notes":
                raise OSError("synthetic loss")
            return original(topic, key, value)

        with patch.object(self.book, "send", side_effect=fail), self.assertRaises(OSError):
            self.invoke()
        self.assertIsNone(self.book.read("usage", DAY + "/agent3"))
        self.assertEqual(self.invoke()["status"], "INTERRUPTED")
        self.spawn.assert_called_once()
        self.assertEqual(self.notices()[-2:], [("agent3", "failed", "incomplete"),
                                               ("night", "failed", "incomplete")])
        self.book.verify()
