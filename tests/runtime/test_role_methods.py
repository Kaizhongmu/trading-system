"""Offline role routing. The provider, quota reader, HTTP server and review files are fixtures."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from trading_system.core import canonical, decode
from trading_system.runtime import brief_material, briefs, service, subscription, workspace
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et
from trading_system.runtime.engine import Engine
from trading_system.runtime.research_evidence import ref
import test_briefs as samples
from test_research_runtime import DAY, SETTINGS, TARGET, clock


def grants():
    return dict(
        due=True,
        proposal="batch",
        choice="owner-choice",
        needed=["UNIT", "ALT"],
        direction_refs={"UNIT": ["t1", "t2"], "ALT": ["t2"]},
        selected=[
            dict(ref="t1", category="test", article_refs=[]),
            dict(ref="t2", category="other", article_refs=[]),
        ],
        roster="owner-roster",
        members=["UNIT", "ALT"],
    )


class NightRoles(TestCase):
    def setUp(self):
        self.state = grants()
        self.enterContext(patch.object(briefs, "clearance", return_value=self.state))

    def test_no_owner_no_private_calls_independent_roster_and_due_date(self):
        state = self.state
        self.assertTrue(subscription.allowed("agent1", state, "UNKNOWN"))
        self.assertFalse(subscription.allowed("agent1", dict(state, due=False), "UNIT"))
        for key in ("proposal", "choice", "selected", "needed", "direction_refs"):
            missing = dict(state)
            missing.pop(key)
            self.assertFalse(subscription.allowed("agent2", missing, "UNIT"))
            self.assertTrue(subscription.allowed("agent3", missing, "UNIT"))
        for key in ("roster", "members"):
            missing = dict(state)
            missing.pop(key)
            self.assertFalse(subscription.allowed("agent3", missing, "UNIT"))
            self.assertTrue(subscription.allowed("agent2", missing, "UNIT"))
        for role in ("agent2", "agent3"):
            self.assertFalse(subscription.allowed(role, state, "UNKNOWN"))

    def test_blocked_before_preflight_and_withdrawn_before_response(self):
        tmp = self.enterContext(TemporaryDirectory())
        book = Book(Path(tmp).resolve() / "local", "local")
        self.addCleanup(book.close)
        book.select(clock("20:00"), **SETTINGS)
        state = self.state
        self.enterContext(patch.object(subscription, "_now", return_value=clock("20:01")))
        pre = self.enterContext(patch.object(subscription, "preflight"))
        state.update(choice=None, roster=None, due=False)
        for role in ("agent1", "agent2", "agent3"):
            self.assertEqual(subscription.run(book, SETTINGS, role)["status"], "DEFERRED")
            self.assertFalse(book.has("request/" + DAY + "/" + role))
        pre.assert_not_called()
        state.update(grants())
        pre.side_effect = lambda: state.update(choice="different")
        self.assertEqual(subscription.run(book, SETTINGS, "agent2")["status"], "DEFERRED")
        self.assertFalse(book.has("request/" + DAY + "/agent2"))
        pre.side_effect = None

        def withdraw(prompt, entry, stop, *, launch):
            with launch():
                state.update(choice="replacement")
                entry.update(tokens=dict(total=19))
                return dict(items=[{}], gaps=[])

        with patch.object(subscription, "_invoke", side_effect=withdraw):
            result = subscription.run(book, SETTINGS, "agent2")
        self.assertEqual(result["reason"], "DISPATCH_CHANGED")
        self.assertEqual(result["tokens"]["total"], 19)
        self.assertFalse(book.latest("research_notes", clock("20:02")))
        self.assertFalse(book.latest("research_draft", clock("20:02")))
        book.verify()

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

    def test_discovery_survives_stock_change_but_not_owner_restart(self):
        tmp = self.enterContext(TemporaryDirectory())
        book = Book(Path(tmp).resolve() / "local", "local")
        self.addCleanup(book.close)
        book.select(clock("20:00"), **SETTINGS)
        self.enterContext(patch.object(subscription, "_now", return_value=clock("20:01")))
        pre = self.enterContext(patch.object(subscription, "preflight"))
        pre.side_effect = lambda: self.state.update(restart="new")
        self.assertEqual(subscription.run(book, SETTINGS, "agent1")["status"], "DEFERRED")
        self.assertFalse(book.has("request/" + DAY + "/agent1"))
        pre.side_effect = lambda: book.select(clock("20:01"), **dict(SETTINGS, symbol="NEXT"))

        def invoke(prompt, entry, stop, *, launch):
            with launch():
                self.assertNotIn("NEXT", prompt)
                self.assertNotIn("UNIT", prompt)
                return dict(items=[], gaps=[])

        with patch.object(subscription, "_invoke", side_effect=invoke):
            self.assertEqual(subscription.run(book, SETTINGS, "agent1")["status"], "no_evidence")
        self.assertEqual(book.latest("research_notes", clock("20:02"))["context"]["restart"], "new")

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
            self.assertNotIn("owner-choice", prompt)
            self.assertNotIn("ALT", prompt)
            self.assertNotIn(".codex", prompt)
            if role != "learning":
                self.assertIn("skill1-intake", prompt)
                self.assertIn(
                    "skill2-trend-research" if role == "agent1" else "skill3-company-research", prompt
                )
            if role == "agent1":
                self.assertIn("5 周", prompt)
                self.assertIn("短期与未来约一季度", prompt)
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
                self.assertEqual(notes["context"]["roster"], "owner-roster")
                self.assertNotIn("choice", notes["context"])
            if role == "agent2":
                self.assertEqual(notes["context"]["choice"], "owner-choice")
                self.assertEqual(notes["context"]["directions"], ["t1", "t2"])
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

    def authorized(self, role, report, symbol="UNIT", **pins):
        path = self.file(role, report)
        return samples.write(path, dict(decode(path.read_bytes()), symbol=symbol, authorization=pins))

    def test_manual_scope_cannot_borrow_category_or_other_company(self):
        manual = self.send("agent2")
        context = self.b.read("research_draft", manual)["context"]
        self.assertTrue(context["manual"])
        self.assertFalse({"choice", "proposal", "directions", "roster"} & context.keys())
        unrelated = samples.report("agent2")
        unrelated["company"][0]["symbol"] = "OTHERA"
        peer = self.b.read("research_draft", self.send("agent2", unrelated))
        self.assertEqual(peer["symbol"], "OTHERA")
        self.assertTrue(peer["context"]["manual"])
        unrelated["company"][0]["symbol"] = "OUTSIDE"
        with self.assertRaisesRegex(ValueError, "MANUAL_SCOPE"):
            self.send("agent2", unrelated)
        unrelated["company"].append(samples.report("agent2")["company"][0])
        with self.assertRaisesRegex(ValueError, "MANUAL_SINGLE_COMPANY"):
            self.send("agent2", unrelated)

    def test_local_work_order_subject_must_match_census_and_survive_review(self):
        state = grants()
        self.enterContext(patch.object(briefs, "clearance", return_value=state))
        body = samples.report("agent2")
        body["company"][0].update(symbol="ALT")
        for reading in body["readings"]:
            reading["symbols"] = ["ALT"]

        def submit():
            path = self.authorized("agent2", body, "ALT", proposal="batch", choice="owner-choice")
            return briefs.submit(self.b, "agent2", path, clock=lambda: clock("13:04"))

        with self.assertRaisesRegex(ValueError, "INCOMPLETE_DRAFT"):
            submit()
        body["company"][0].update(category="other")
        for reading in body["readings"]:
            reading["domains"] = ["other"]
        sent = submit()["drafts"][0]
        self.assertEqual(self.b.read("research_draft", sent)["context"]["directions"], ["t2"])
        self.material()
        self.material(1)
        self.review(self.row(sent, "13:06")["packet"])
        state.update(choice="new")
        self.assertEqual(self.row(sent, "13:09")["reason"], "OWNER_VERSION_CHANGED")
        self.assertFalse(self.b.read("research_delivery", sent))
        with self.assertRaisesRegex(ValueError, "OWNER_VERSION_CHANGED"):
            submit()
        self.b.verify()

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
        state = grants()
        first_subject = self.b.read("research_delivery", first)["subject"]
        state["direction_refs"] = {"UNIT": [first_subject]}
        state["selected"] = [
            t for t in self.b.read("research", friday)["trends"] if t["ref"] == first_subject
        ]
        self.assertTrue(state["selected"][0]["article_refs"])
        self.enterContext(patch.object(briefs, "clearance", return_value=state))
        sat = "2026-12-26"
        second = briefs.submit(
            self.b,
            "agent2",
            self.authorized("agent2", samples.report("agent2"), proposal="batch", choice="owner-choice"),
            clock=lambda: clock("13:10", sat),
        )["drafts"][0]
        company = self.b.read("research_draft", second)
        self.assertEqual(company["context"]["choice"], "owner-choice")
        self.assertEqual(
            company["context"]["directions"], [self.b.read("research_delivery", first)["subject"]]
        )
        self.assertEqual(company["method"]["skills"], ["skill1-intake", "skill3-company-research"])
        pending = briefs.advance(self.b, clock("13:11", sat))["rows"][0]
        self.assertEqual(pending["context"], company["context"])
        self.review(pending["packet"], reviewed_at=clock("13:12", sat))
        briefs.advance(self.b, clock("13:13", sat))
        prepare("2026-12-27")
        state["company_versions"] = {"UNIT": self.b.read("research_delivery", second)["subject"]}
        events = samples.report("agent3")
        events["event"].append(dict(events["event"][0], symbol="OTHERA"))
        events["readings"][0]["symbols"].append("OTHERA")
        with self.assertRaisesRegex(ValueError, "INCOMPLETE_DRAFT"):
            briefs.submit(
                self.b,
                "agent3",
                self.authorized("agent3", events, roster="owner-roster"),
                clock=lambda: clock("06:00", TARGET),
            )
        third = briefs.submit(
            self.b,
            "agent3",
            self.authorized("agent3", samples.report("agent3"), roster="owner-roster"),
            clock=lambda: clock("06:00", TARGET),
        )["drafts"][0]
        handoff = self.b.read("research_draft", third)["context"]
        self.assertEqual(handoff["roster"], "owner-roster")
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
