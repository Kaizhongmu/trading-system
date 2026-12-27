"""Offline role routing. The provider, quota reader, HTTP server and review files are fixtures."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from trading_system.core import canonical
from trading_system.runtime import brief_material, briefs, service, subscription, workspace
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et
from trading_system.runtime.engine import Engine
from trading_system.runtime.research_evidence import ref
import test_briefs as samples
from test_research_runtime import DAY, SETTINGS, TARGET, clock


class NightRoles(TestCase):
    def test_empty_search_has_a_gap_without_a_reviewable_trend(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        book = Book(Path(tmp.name).resolve() / "local", "local")
        self.addCleanup(book.close)
        book.select(clock("20:00"), **SETTINGS)
        with patch.object(subscription, "preflight"), patch.object(
            subscription, "_now", return_value=clock("20:01")
        ), patch.object(subscription, "_invoke", return_value=dict(overview="", items=[], gaps=[])):
            entry = subscription.run(book, SETTINGS, "agent1")
        self.assertEqual(entry["status"], "no_evidence")
        notes = book.latest("research_notes", clock("20:02"))
        self.assertEqual(notes["gaps"], ["NO_PUBLIC_EVIDENCE"])
        self.assertFalse(book.latest("research_draft", clock("20:02")))
        self.assertEqual(entry["token_status"], "missing")

    def test_scheduler_typed_drafts_and_restart_without_privileged_calls(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        now = et(DAY, "21:15")
        stamp = now.isoformat()
        book = Book(root / "local", "local")
        self.addCleanup(book.close)
        selected = dict(SETTINGS, category="private-topic", weeks=5)
        book.select(clock("21:14"), **selected)
        calls = []

        def invoke(prompt, entry, stop, *, launch):
            with launch():
                return provider(prompt, entry, stop)

        def provider(prompt, entry, stop):
            role = entry["role"]
            calls.append(role)
            self.assertNotIn("private-topic", prompt)
            self.assertNotIn("OTHERA", prompt)
            self.assertNotIn(".codex", prompt)
            if role != "learning":
                self.assertIn("skill1-intake", prompt)
                self.assertIn(
                    "skill2-trend-research" if role == "agent1" else "skill3-company-research", prompt
                )
            if role == "agent1":
                self.assertIn("5 周", prompt)
                self.assertNotIn("UNIT", prompt)
            items = [
                dict(
                    title="report",
                    publisher="source" + str(i),
                    url="https://example.org/" + str(i),
                    date=clock("13:01"),
                    finding="data",
                    limitation="unreviewed",
                )
                for i in range(2)
            ]
            data = dict(items=items, gaps=[], overview="short", research=samples.report(role))
            messages = [
                dict(type="item.completed", item=dict(type="web_search")),
                dict(
                    type="item.completed", item=dict(type="agent_message", text=canonical(data).decode())
                ),
                dict(type="turn.completed", usage=dict(input_tokens=11, output_tokens=7)),
            ]
            return subscription._response(b"\n".join(map(canonical, messages)), entry)

        def server(*args, stopped, notify, **kwargs):
            turns = 0

            def wait(_):
                nonlocal turns
                turns += 1
                if turns >= 5:
                    stopped.set()

            notify.wait = wait
            return Mock()

        with patch.object(service, "now", return_value=now), patch.object(
            workspace, "now", return_value=now
        ), patch.object(service.signal, "signal"), patch.object(
            service, "server", side_effect=server
        ), patch.object(
            subscription, "preflight"
        ) as preflight, patch.object(
            subscription, "_now", return_value=stamp
        ), patch.object(
            subscription, "_invoke", side_effect=invoke
        ):
            for enabled in (False, True, True):
                service.serve(root, 0, root / "unused", reader=False, fetch=False, subscription=enabled)
                self.assertIsNone(book.latest("fault", stamp))
                self.assertEqual(calls, list(subscription.ROLES) if enabled else [])
            self.assertEqual(preflight.call_count, 4)

        self.assertEqual(briefs.queue(book, stamp)["counts"], {"awaiting_source": 4})
        for role in subscription.ROLES[:3]:
            key = DAY + "/" + role
            request = book.read("model_request", key)
            notes = book.read("research_notes", key)
            usage = book.read("usage", key)
            self.assertEqual(usage["tokens"]["total"], 18)
            self.assertEqual(request["method"], usage["method"])
            self.assertEqual(request["method"], notes["method"])
            self.assertEqual(request["context_ref"], ref(notes["context"]))
            self.assertFalse(notes["usable"])
            draft = book.read("research_draft", notes["drafts"][0])
            self.assertEqual(draft["origin"], key)
            self.assertEqual(draft["context"], notes["context"])
            self.assertEqual(draft["method"]["version"], request["method"]["version"])
            if role == "agent3":
                self.assertEqual(draft["method"]["skills"], ["skill1-intake"])
                self.assertIn("NO_FROZEN_COMPANY", notes["gaps"])
            if role == "agent2":
                self.assertIn("NO_REVIEWED_DIRECTION", notes["gaps"])
        self.assertFalse(book.latest("research_delivery", stamp))
        self.assertFalse(book.latest("research_decision", stamp))
        book.verify()


class Handoff(TestCase):
    setUp = samples.Packets.setUp
    material = samples.Packets.material
    send = samples.Packets.send
    file = samples.Packets.file
    row = samples.Packets.row
    review = samples.Packets.review

    def test_start_only_and_unrelated_subjects_do_not_share_permissions_or_versions(self):
        body = samples.report("agent3")
        candidate = samples.report("agent2")["company"][0]
        body.update(
            readings=samples.readings(2),
            related=[
                dict(candidate, symbol="EXTRA", related_to="UNIT", link="customer", transmission="orders")
            ],
        )
        for article in body["readings"]:
            article["symbols"].append("EXTRA")
        sent = briefs.submit(self.b, "agent3", self.file("agent3", body), clock=lambda: clock("13:04"))
        event, start = [self.b.read("research_draft", key) for key in sent["drafts"]]
        self.assertEqual(event["method"]["skills"], ["skill1-intake"])
        self.assertEqual(start["method"]["skills"], ["skill1-intake", "skill3-company-research"])
        self.assertTrue(start["proposal"]["start"])
        self.assertFalse(self.b.latest("research_delivery", clock("13:04")))

    def test_reviewed_weekend_handoff_and_revision_veto(self):
        first = self.send("agent1")
        self.material()
        self.material(1)
        self.review(self.row(first, "13:06")["packet"])
        self.assertEqual(self.row(first, "13:09")["status"], "delivered")
        engine = Engine(self.b, DAY, TARGET)

        def prepare(day):
            task = next(t for t in engine.tasks(day, SETTINGS) if t.name == "prepare")
            self.assertTrue(engine.execute(task))
            return self.b.read("agent3_review", task.key)["research"]

        friday = prepare("2026-12-25")
        sat = "2026-12-26"
        second = briefs.submit(
            self.b,
            "agent2",
            self.file("agent2", samples.report("agent2")),
            clock=lambda: clock("13:10", sat),
        )["drafts"][0]
        company = self.b.read("research_draft", second)
        self.assertEqual(company["context"]["assessment"], friday)
        self.assertEqual(
            company["context"]["directions"], [self.b.read("research_delivery", first)["subject"]]
        )
        self.assertEqual(company["method"]["skills"], ["skill1-intake", "skill3-company-research"])
        pending = briefs.advance(self.b, clock("13:11", sat))["rows"][0]
        self.assertEqual(pending["context"], company["context"])
        self.review(pending["packet"], reviewed_at=clock("13:12", sat))
        briefs.advance(self.b, clock("13:13", sat))
        sunday = prepare("2026-12-27")
        events = samples.report("agent3")
        events["event"].append(dict(events["event"][0], symbol="OTHERA"))
        events["readings"][0]["symbols"].append("OTHERA")
        third, unrelated = briefs.submit(
            self.b,
            "agent3",
            self.file("agent3", events),
            clock=lambda: clock("06:00", TARGET),
        )["drafts"]
        peer = self.b.read("research_draft", unrelated)["context"]
        self.assertEqual(peer["gap"], "NO_FROZEN_COMPANY")
        self.assertNotIn("originals", peer)
        handoff = self.b.read("research_draft", third)["context"]
        self.assertEqual(handoff["assessment"], sunday)
        self.assertEqual(handoff["company"], self.b.read("research_delivery", second)["subject"])
        ready = briefs.advance(self.b, clock("06:01", TARGET))
        live = next(r for r in ready["rows"] if r["draft"] == third)
        self.assertEqual(live["status"], "awaiting_review")
        # An independent upstream original, outside this event's sole direct
        # source, changes before the reviewer acts. The old packet must stop.
        path = samples.write(self.root / "revision", b"<html><body>correction</body></html>")
        brief_material.acquire(
            self.b,
            self.articles[1],
            clock=lambda: clock("06:02", TARGET),
            path=path,
            published_at=clock("13:01"),
        )
        blocked = next(
            r for r in briefs.advance(self.b, clock("06:03", TARGET))["rows"] if r["draft"] == third
        )
        self.assertEqual(blocked["reason"], "RESEARCH_CONTEXT_SUPERSEDED")
        self.assertFalse(self.b.read("research_delivery", third))
        self.assertEqual(self.b.read("research_draft", third)["context"], handoff)
        self.b.verify()
