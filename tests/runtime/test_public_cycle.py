"""Spot checks on the product controller. No HTTP server, network or production state."""
from concurrent.futures import Future
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import ET, instant
from trading_system.runtime import desk, owner_flow, public_research as research
from trading_system.runtime.book import Book
from trading_system.runtime.research_sources import _lead
from trading_system.runtime.research_evidence import ref

import test_public_company as example


class PublicCycleTest(TestCase):
    def setUp(self):
        self.source = example.PublicCompany()
        self.source.setUp()
        self.addCleanup(self.source.doCleanups)
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.book = self.enterContext(closing(Book(self.root / "local", "local")))
        self.now = instant(example.clock()).astimezone(ET)
        self.settings = owner_flow.discovery_settings()
        self.runtime = dict(public_research=True, subscription=False)
        self.worker = research.PublicCycle(self.root)
        self.pending = []

        def start(folder, weeks, proposal):
            job = Future()
            self.pending.append((job, proposal))
            return job

        self.start = self.enterContext(patch.object(research, "_background", side_effect=start))
        self.book.once("old-note", self.at, lambda: self.book.send("research_notes", "note", dict(
            at=self.at, role="agent1", items=[dict(title="a single unreviewed lead")],
        )))

    @property
    def at(self):
        return self.now.isoformat()

    def tick(self, **options):
        self.worker.tick(self.book, self.settings, self.now, options.get("queue", []),
                         options.get("opened", False), self.runtime)
        self.assertFalse(self.runtime.get("public_error"), self.runtime)
        return self.book.latest("public_cycle", self.at)

    def front(self, compact=False):
        return desk.display(self.root, {"view": ["current"]}, None, lambda:self.now,
                            "local", runtime=self.runtime, live_panel=compact)

    def news(self):
        lead = _lead("Forbes", "Local fixture", "https://www.forbes.com/sites/test/example",
                     "Breaking", self.at, self.at)
        row = dict(at=self.at, records=[lead], coverage=dict(leads=1, bodies=0), gaps=[])
        return dict(row, version=ref(row))

    def first(self, verified=True):
        self.assertEqual(self.tick()["status"], "running-agent1")
        job, proposal = self.pending[0]
        self.assertIsNone(proposal)
        job.set_result((self.source.proposal, verified, self.news()))
        return self.tick()

    def test_unreviewed_notes_do_not_block_free_research_or_release_to_quant(self):
        self.assertIsNone(self.tick(opened=True))
        self.assertIsNone(self.tick(queue=[SimpleNamespace(when=self.now + timedelta(seconds=60))]))
        second = self.first()
        self.assertEqual(second["status"], "running-agent2")
        job, proposal = self.pending[1]
        self.assertEqual(proposal, self.book.read("public_proposal", second["proposal"]))
        self.assertEqual(self.book.read("direction_handoff", second["handoff"])["proposal"], proposal["version"])
        self.assertEqual(second["headlines"]["inserted"], 1)
        job.set_result((self.source.collect(), True, None))
        ready = self.tick()
        self.assertEqual(ready["status"], "ready")
        self.worker = research.PublicCycle(self.root)
        self.assertEqual(self.tick(), ready)
        self.assertEqual(len(self.pending), 2)
        page = self.front()
        report = page["owner_flow"]["public_research"]
        self.assertEqual(report["status"], "ready")
        self.assertEqual(report["handoff"]["version"], second["handoff"])
        self.assertEqual(report["census"]["proposal"], proposal["version"])
        self.assertEqual(report["census"]["companies"][1]["scores"]["demand_fit"], 2)
        self.assertEqual(self.book.latest("public_consumed", self.at)["handoff"], second["handoff"])
        self.assertIsNone(report["preference"])
        self.assertIsNone(self.book.latest("owner_receipt", self.at))
        self.assertFalse(owner_flow.clearance(self.book,self.settings,self.at)["choice"])
        body = dict(public_census=ready["census"], previous=None, symbols=["TLA"])
        choose = lambda payload: owner_flow.decide(self.book, payload, lambda:self.now, "empty")
        reply = choose(body)
        self.assertEqual(reply, choose(body))
        self.assertEqual(self.front()["owner_flow"]["public_research"]["preference"]["symbols"], ["TLA"])
        with self.assertRaisesRegex(ValueError, "CHOICE_CHANGED"):
            choose(dict(body, symbols=["SKY"]))
        with self.assertRaisesRegex(ValueError, "INELIGIBLE_COMPANY"):
            choose(dict(body, symbols=["UNKNOWN"], previous=reply["version"]))
        choice = choose(dict(body, symbols=["SKY"], previous=reply["version"]))
        self.assertEqual(choice["effective"], "research")
        for topic in ("selection", "direction_choice", "company_roster", "research_decision", "research_delivery"):
            self.assertIsNone(self.book.latest(topic, self.at), topic)
        self.book.verify()

    def test_bad_review_no_handoff_no_claim_on_expiry(self):
        row = self.first(False)
        self.assertEqual(row["status"], "blocked")
        self.assertEqual(len(self.pending), 1)
        self.assertIsNone(self.book.latest("direction_handoff", self.at))
        self.assertFalse(self.book.latest("public_source_check", self.at)["passed"])
        self.assertEqual(self.tick(), row)

    def test_restart_invalidates_inflight_and_late_result(self):
        before = self.tick()
        self.now += timedelta(seconds=1)
        self.book.once("new-request", self.at, lambda: owner_flow._send(
            self.book, "direction_restart", dict(at=self.at, previous=before["version"])))
        self.pending[0][0].set_result((self.source.proposal, True, None))
        after = self.tick()
        self.assertNotEqual(after["batch"], before["batch"])
        self.assertIsNone(self.book.latest("direction_handoff", self.at))
        self.assertIsNone(self.pending[-1][1])

    def test_current_desk_receipts_only_when_the_actual_worker_is_active(self):
        self.book.select(self.at, symbol="UNIT", market="MARK", sector="SECT")
        self.settings = self.book.latest("selection", self.at)
        revision = self.book.selection_revision()
        self.tick()
        job, _ = self.pending[0]
        self.assertEqual(self.front()["owner_flow"]["public_research"]["status"], "waiting")
        job.set_running_or_notify_cancel()
        rendering = self.front()
        active = next(n for n in rendering["agent_flow"]["nodes"] if n["id"] == "agent1")
        self.assertEqual((active["state"], active["scope"]), ("running", "全局"))
        job.set_result((self.source.proposal, True, self.news()))
        self.tick()
        follow, _ = self.pending[1]
        follow.set_result((self.source.collect(), True, None))
        ready = self.tick()
        self.assertEqual(ready["status"], "ready")
        live = self.front(True)
        self.assertEqual(live["panel"], "live")
        self.assertNotIn("census", live["owner_flow"]["public_research"])
        self.assertEqual(live["owner_flow"]["public_research"]["matched"], 2)
        self.assertTrue(any(edge["version"] == ready["handoff"] and edge["state"] == "delivered"
                            for edge in live["agent_flow"]["edges"]))
        self.assertEqual(self.book.selection_revision(), revision)
        self.assertEqual(self.front()["owner_flow"]["public_research"]["census"]["version"], ready["census"])
        self.now = instant(ready["next_at"]).astimezone(ET)
        expired = research.project(self.book,self.settings,self.at,self.runtime)
        self.assertEqual(expired["status"], "expired")
        with self.assertRaisesRegex(ValueError, "CHOICE_CHANGED"):
            owner_flow.decide(self.book, dict(public_census=ready["census"], previous=None,
                                              symbols=["TLA"]), lambda:self.now, revision)

    def test_stale_directory_retries_same_acknowledged_proposal_after_restart(self):
        state = self.first()
        job, proposal = self.pending[1]
        result = dict(at=self.at, started_at=self.at, proposal=proposal["version"],
                      status="directory_unavailable", companies=[])
        job.set_result((dict(result, version=ref(result)), False, None))
        rejected = self.tick()
        self.assertEqual(rejected["status"], "blocked")
        self.worker = research.PublicCycle(self.root)
        self.now = instant(rejected["next_at"]).astimezone(ET)
        retry = self.tick()
        self.assertEqual(retry["handoff"], state["handoff"])
        self.assertEqual(self.pending[2][1], proposal)
        self.assertEqual(len(list(self.book.rows("direction_handoff", self.at))), 1)
        self.assertEqual(len(list(self.book.rows("public_consumed", self.at))), 0)
