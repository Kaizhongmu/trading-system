"""No user-supplied topic, symbol, provider or real review. Temporary journals only."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from trading_system.core import instant
from trading_system.runtime import briefs, desk, owner_flow, service, subscription, workspace
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et
from trading_system.runtime.inputs import Feed
from trading_system.runtime.research_sources import _lead
from trading_system.runtime.research_evidence import ref

import test_briefs as samples
from test_research_runtime import DAY, clock


class OpenDiscovery(TestCase):
    material = samples.Packets.material
    review = samples.Packets.review
    row = samples.Packets.row

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.b = self.enterContext(closing(Book(self.root / "fixture", "fixture")))
        self.f = Feed(self.b)
        self.articles = []

    def display(self, when):
        return desk.display(self.root, {"view": ["current"]}, None,
                            lambda: et(DAY, when), "fixture")

    def submit(self, *, repeated=False):
        research = samples.report("agent1")
        category = "市政管网改造"
        for i, article in enumerate(research["readings"]):
            lead = _lead("outlet" + str(i), "Report " + str(i),
                         f"https://paper{i}.example.org/work", "Breaking",
                         clock("13:01"), clock("13:02"))
            self.f.put(dict(kind="news", fixture=self.b.mode == "fixture", record=lead, available_at=clock("13:03")))
            self.articles.append(ref(lead))
            # Different publishers and source bytes alone do not establish a second event.
            article.update(domains=[category], symbols=[], originator="observer" + str(i),
                           source_event="River Works A" if not i else
                           "River-Works A" if repeated else "Canal contract B",
                           facts=["bid planned" if not i else "procurement postponed"])
        research["trend"][0].update(
            sector="公用设施", subsector="输水", category=category,
            logic="观察。首个项目仅有意向，另一处招标延后，不能据此推断全面扩张或付款。",
            drivers=["采购计划", "工期推迟"], falsifiers=["若项目取消则撤回"],
            expected_window="短期至下月，约一季度后复查", duration="short_term",
        )
        payload = dict(mode=self.b.mode, role="agent1", symbol=None, lead_refs=self.articles,
                       findings=["announced", "delayed"], research=research)
        path = samples.write(self.root / "intake.json", payload)
        item = briefs.submit(self.b, "agent1", path, clock=lambda: clock("13:04"))
        self.material()
        self.material(1)
        return item["drafts"][0]

    def test_two_distinct_sites_reprinting_a_single_announcement_are_one_origin(self):
        key = self.submit(repeated=True)
        self.assertEqual(self.row(key, "13:07")["reason"], "TREND_CROSSCHECK")
        owner_flow.refresh(self.b, clock("13:08"))
        view = self.display("13:09")
        self.assertFalse(view["owner_flow"]["proposal"])
        self.assertFalse(self.b.latest("desk_notice", clock("13:09")))

    def test_archived_web_draft_has_no_selection_context_or_approval_and_is_pinned(self):
        from trading_system.core import canonical
        from trading_system.shadow_exchange import store_new

        folder = self.root / ("自主发现-" + DAY.replace("-", ""))
        folder.mkdir(mode=0o700)
        self.b = self.enterContext(closing(Book(folder / "local", "local")))
        self.f = Feed(self.b)
        pending = self.row(self.submit(), "13:07")
        pin = dict(as_of=clock("13:08"), packets=[pending["packet"]])
        path = self.root / owner_flow.PREVIEW_INDEX
        store_new(path, canonical(pin))
        before = self.b.verify()
        with self.assertRaisesRegex(ValueError, "FUTURE_PREVIEW"):
            owner_flow.saved_drafts(self.root, clock("13:07"))
        data = owner_flow.saved_drafts(self.root, clock("13:09"))
        self.assertEqual(data.keys(), {"as_of", "read_only", "pending"})
        self.assertTrue(data["read_only"])
        self.assertEqual([r["packet"] for r in data["pending"]], pin["packets"])
        self.assertFalse(any(x in str(data) for x in ("<html>", "body_sha256", str(self.root))))
        self.assertEqual(before, self.b.verify())
        samples.write(path, dict(pin, packets=["0" * 64]))
        with self.assertRaisesRegex(ValueError, "PREVIEW_CHANGED"):
            owner_flow.saved_drafts(self.root, clock("13:10"))
        samples.write(path, dict(pin, path="../"))
        with self.assertRaisesRegex(ValueError, "PREVIEW_INDEX"):
            owner_flow.saved_drafts(self.root, clock("13:10"))

    def test_a_pilot_does_not_prove_later_delivery_or_two_projects(self):
        from datetime import timedelta
        from trading_system.runtime.research_evidence import register
        from trading_system.runtime.source_rules import count_origins
        from test_research_runtime import article, checked

        # Synthetic as-of clocks, distinct parties describing a single installation.
        pilot = article(article_id="pilot", source_event="Site A", facts=["well test complete"])
        delivered = article(article_id="delivery", source_event="Site A",
                            publisher="customer", body_sha256=ref("power"),
                            source_url="https://customer.example.org/project",
                            facts=["power reaches grid"], available_at=clock("15:00"))
        rows = checked(pilot) + checked(delivered, clock("15:05"))
        def visible(when):
            at = clock(when)
            return register(rows, at=at, start=instant(at) - timedelta(days=1))[1]

        for when in ("14:00", "15:04"):
            self.assertEqual(list(visible(when)), [ref(pilot)])
        current = visible("15:05")
        self.assertEqual(current[ref(delivered)]["facts"], ["power reaches grid"])
        self.assertEqual(count_origins(current.values()), 1)
        self.assertEqual(list(visible("14:00")), [ref(pilot)])

    def test_source_gate_then_automatic_handoff_without_owner_or_stock_input(self):
        key = self.submit()
        pending = self.row(key, "13:07")
        owner_flow.refresh(self.b, clock("13:07"))
        first = self.display("13:07")
        self.assertIsNone(first["selection"])
        local = first["owner_flow"]
        self.assertIsNone(local["proposal"])
        self.assertEqual(local["coverage"]["received_originals"], 2)
        self.assertEqual(local["coverage"]["reviewed"], 0)
        self.assertEqual(local["pending"][0]["packet"], pending["packet"])
        self.assertEqual(local["pending"][0]["origin_count"], 2)
        self.assertIn("工期推迟", local["pending"][0]["trends"][0]["drivers"])
        self.assertEqual(first["agent_flow"]["events"][0]["state"], "review")
        self.review(pending["packet"])
        self.assertEqual(self.row(key, "13:09")["status"], "delivered")
        owner_flow.refresh(self.b, clock("13:10"))
        self.assertFalse(self.display("13:07")["owner_flow"]["proposal"])
        ballot = self.display("13:11")["owner_flow"]
        self.assertEqual(ballot["status"], "awaiting-directory")
        self.assertTrue(ballot["automatic"])
        self.assertEqual([d["category"] for d in ballot["directions"]], ["市政管网改造"])
        self.assertEqual(ballot["coverage"]["reviewed"], 2)
        self.assertFalse(ballot["pending"])
        self.assertIsNone(self.b.latest("company_census", clock("13:07")))
        self.assertIsNone(self.b.latest("direction_handoff", clock("13:07")))
        self.assertEqual(self.b.latest("company_census", clock("13:11"))["choice"], ballot["handoff"])
        choice = dict(proposal=ballot["proposal"], directions=[ballot["directions"][0]["ref"]])
        handoff = self.b.read("direction_handoff", ballot["handoff"])
        self.assertEqual(handoff["directions"], choice["directions"])
        self.assertEqual(handoff["proposal"], choice["proposal"])
        self.assertEqual(handoff["actor"], "communicate")
        with closing(Book(self.root / "fixture", "fixture")) as reopened:
            owner_flow.refresh(reopened, clock("13:12"))
            with self.assertRaisesRegex(ValueError, "OWNER_REQUEST"):
                owner_flow.decide(reopened, choice, lambda: instant(clock("13:13")), "empty")
        last = self.display("13:14")
        self.assertIsNone(last["selection"])
        self.assertEqual(last["owner_flow"]["status"], "awaiting-directory")
        self.assertTrue(last["owner_flow"]["gaps"])
        self.assertFalse(last["owner_flow"]["roster"])
        self.assertEqual(last["owner_flow"]["handoff"], ballot["handoff"])
        self.assertEqual(last["owner_flow"]["census"], ballot["census"])
        for topic in ("direction_handoff", "company_census"):
            self.assertEqual(len(list(self.b.rows(topic, clock("13:14")))), 1)
        for topic in ("direction_choice", "owner_receipt", "company_roster"):
            self.assertIsNone(self.b.latest(topic, clock("13:14")))
        self.assertEqual([r["status"] for _, r, _ in self.b.rows("desk_notice", clock("13:14"))],
                         ["reviewed", "handed-to-agent2"])
        self.b.verify()

    def test_existing_service_can_discover_unseeded_without_creating_a_price_or_daily_plan(self):
        now = et(DAY, "21:15")
        calls = []
        runtime = {}
        data = samples.report("agent1")
        for doc in data["readings"]:
            doc.update(domains=["Municipal materials"], symbols=[])
        data["trend"][0].update(category="Municipal materials")
        items = [dict(title="Public observation", publisher=f"publisher{i}",
                      url=f"https://issuer{i}.example.org/news", date=clock("13:01"),
                      finding="observed", limitation="pending") for i in range(2)]

        def server(*args, stopped, notify, **options):
            nonlocal runtime
            runtime = options["runtime"]
            notify.wait = lambda seconds: stopped.set()
            return Mock()

        def invoke(prompt, entry, stop, *, launch):
            with launch():
                calls.append(entry["role"])
                for word in ("UNIT", "private-topic", "Municipal materials", "网络安全", "数据中心供电"):
                    self.assertNotIn(word, prompt)
                self.assertIn("skill2-trend-research", prompt)
                self.assertIn("后续只循", prompt)
                view = desk.display(self.root, {"view": ["current"]}, None, lambda: now,
                                    "local", runtime=runtime)
                node = next(n for n in view["agent_flow"]["nodes"] if n["id"] == "agent1")
                self.assertEqual((node["scope"], node["state"]), ("全局", "running"))
                return dict(items=items, research=data, gaps=[], overview="pending")

        with patch.object(service, "now", return_value=now), patch.object(
            workspace, "now", return_value=now
        ), patch.object(service.signal, "signal"), patch.object(
            service, "server", side_effect=server
        ), patch.object(subscription, "_invoke", side_effect=invoke), patch.object(
            subscription, "_now", return_value=now.isoformat()
        ), patch.object(subscription, "preflight") as quota:
            for enabled in (False, True, True):
                service.serve(self.root, 0, self.root / "empty", reader=False, fetch=False,
                              subscription=enabled)
                with closing(Book(self.root / "local", "local", readonly=True)) as b:
                    self.assertIsNone(b.latest("fault", now.isoformat()))
                    for topic in ("selection", "direction_proposal", "company_roster", "checkpoint", "daily"):
                        self.assertIsNone(b.latest(topic, now.isoformat()))
                    self.assertEqual(calls, ["agent1"] if enabled else [])
            self.assertEqual(quota.call_count, 1)
        view = desk.display(self.root, {"view": ["current"]}, None, lambda: now, "local")
        self.assertEqual(view["selection_revision"], "empty")
        self.assertEqual(view["owner_flow"]["pending"][0]["trends"][0]["category"],
                         "Municipal materials")
        self.assertFalse(view["owner_flow"]["due"])
        self.assertFalse(view["production"] or view["orders"])

    def test_stockless_scheduler_receives_news_and_checks_roster_without_prices(self):
        times = ["07:09", "07:10", "23:50", "23:59"]
        seen, states = [], []
        now = et(DAY, times[0])

        def server(*args, stopped, notify, runtime, **options):
            def tick(seconds):
                nonlocal now
                states.append((runtime["job"], runtime["next"], runtime["status"]))
                if len(states) == len(times):
                    stopped.set()
                else:
                    now = et(DAY, times[len(states)])
            notify.wait = tick
            return Mock()

        def receipt(feed, settings, at, **kwargs):
            self.assertIsNone(settings["symbol"])
            self.assertFalse(kwargs.get("filings") or kwargs.get("local_daily"))
            if kwargs.get("scheduled"):
                seen.append(at)
            return workspace.intake(feed, settings, at, **kwargs)

        with patch.object(service, "now", side_effect=lambda: now), patch.object(
            workspace, "now", side_effect=lambda: now
        ), patch.object(service.signal, "signal"), patch.object(
            service, "server", side_effect=server
        ), patch.object(service, "intake", side_effect=receipt):
            service.serve(self.root, 0, self.root / "empty", reader=False, fetch=False)
        self.assertEqual(seen, [clock("07:10"), clock("23:50")])
        self.assertEqual([s[:2] for s in states[:3]], [
            ("intake", clock("07:10")), ("intake", clock("23:50")), ("agent3", clock("23:59")),
        ])
        with closing(Book(self.root / "local", "local", readonly=True)) as b:
            self.assertIsNone(b.latest("fault", clock("23:59")))
            jobs = [r for _, r, _ in b.rows("task", clock("23:59"))]
            self.assertEqual([j["status"] for j in jobs],
                             ["DISCOVERY_INTAKE", "DISCOVERY_INTAKE", "WAITING_OWNER"])
            for topic in ("selection", "daily", "checkpoint", "roster_gate"):
                self.assertIsNone(b.latest(topic, clock("23:59")))

    def test_earlier_draft_reviewed_late_does_not_reopen_after_restart(self):
        key = self.submit()
        pending = self.row(key, "13:07")
        settings = owner_flow.discovery_settings()
        revision = owner_flow.project(self.b, settings, clock("13:07"))["revision"]
        owner_flow.decide(self.b, dict(restart=revision), lambda: et(DAY, "13:07"), "empty")
        self.review(pending["packet"])
        self.assertEqual(self.row(key, "13:09")["status"], "delivered")
        owner_flow.refresh(self.b, clock("13:10"))
        owner = self.display("13:11")["owner_flow"]
        self.assertEqual(owner["coverage"]["reviewed"], 2)
        self.assertIsNone(owner["proposal"])
        self.assertTrue(owner["due"])
        self.assertFalse(owner["pending"])

    def test_original_decision_time_qualifies_unpacked_research_not_late_review(self):
        from test_company_census import census_records
        from test_research_runtime import checked

        rows = census_records()
        original = next(r for r in rows if r.get("kind") == "trend")
        revision = self.display("14:00")["owner_flow"]["revision"]
        owner_flow.decide(self.b, dict(restart=revision), lambda: et(DAY, "14:00"), "empty")
        for row in [r for r in rows if r != original and r.get("source_sha256") != ref(original)] + checked(
            original, when=clock("15:30")
        ):
            self.f.put(dict(fixture=True, kind="news", available_at=row["available_at"], record=row))
        owner_flow.refresh(self.b, clock("15:31"))
        self.assertIsNone(self.display("15:32")["owner_flow"]["proposal"])
        for row in checked(dict(original, available_at=clock("15:33"), logic="new analysis")):
            self.f.put(dict(fixture=True, kind="news", available_at=row["available_at"], record=row))
        owner_flow.refresh(self.b, clock("15:34"))
        self.assertEqual([t["logic"] for t in self.display("15:35")["owner_flow"]["directions"]],
                         ["new analysis"])
