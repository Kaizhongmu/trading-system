"""One authorized idle-window supplement to a still-valid procurement publication."""
from datetime import timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import ET, canonical, instant
from trading_system.runtime import buyer_news, owner_flow, public_company, public_discovery
from trading_system.runtime import public_research as research

import test_buyer_news as news
import test_public_cycle as cycle


class PublicSupplement(TestCase):
    def setUp(self):
        f = self.f = cycle.PublicCycleTest()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.first()
        f.pending[-1][0].set_result((f.source.collect(), True, None))
        self.old = f.tick()
        self.bookmark = dict(public_census=self.old["census"], symbols=["TLA"], previous=None)
        self.original = owner_flow.decide(f.book, self.bookmark, lambda: f.now, "empty")
        f.now += timedelta(hours=5, minutes=20)
        f.worker = research.PublicCycle(f.root)

    def report(self):
        return self.f.front()["owner_flow"]["public_research"]

    def previous(self):
        f, old = self.f, self.old
        r = self.report()
        self.assertEqual((r["status"], r["version"], r["next_at"]), ("ready", old["version"], old["next_at"]))
        self.assertEqual(r["census"]["version"], old["census"])
        self.assertEqual(r["proposal"]["version"], old["proposal"])
        self.assertEqual(r["handoff"]["version"], old["handoff"])
        self.assertEqual(r["preference"]["version"], self.original["version"])
        self.assertEqual(owner_flow.decide(f.book, self.bookmark, lambda: f.now, "empty"), self.original)
        return r

    def start(self):
        f = self.f
        state = f.tick()
        self.assertEqual(state["status"], "running-agent1")
        self.assertEqual(state["refresh_of"], self.old["version"])
        self.assertEqual(state["scope"], self.old["scope"])
        self.assertEqual(len(f.pending), 3)
        return state

    def advance(self, *, sale=news._SALE, federal=False, outage=False):
        f = self.f
        self.start()
        with patch.object(news, "_DATE", f.at):
            files = news.pages([news.release(sale)] if sale else [])

        def fetch(url):
            if outage:
                raise OSError("synthetic outage")
            return files[url]

        rows = f.source.rows if federal else []
        with patch.object(buyer_news.time, "sleep"):
            proposal = public_discovery.collect(
                f.source.home, clock=lambda: f.at, buyer_fetch=fetch,
                fetch=lambda q: canonical(dict(results=rows if q["order"] == "desc" else [],
                                                page_metadata=dict(page=1, hasNext=False))))
        self.assertTrue(public_discovery.verify(f.source.home, proposal))
        f.pending[2][0].set_result((proposal, True, None))
        state = f.tick()
        if outage or not sale:
            self.assertEqual(state["status"], "blocked")
            self.assertEqual(len(f.pending), 3)
            return state
        self.assertEqual(state["status"], "running-agent2")
        self.assertEqual(f.pending[3][1], proposal)
        return state

    def finish(self, *, missing=False, parent_only=False):
        f = self.f

        def fetch(url):
            if missing:
                raise OSError("offline")
            raw = f.source.files[url]
            if parent_only:
                raw = raw.replace(b"Test Lantern Corporation", b"Other Example")
            stamp = f.now.strftime("%m%d%Y%H:%M").encode()
            return raw.replace(b"1228202610:01", stamp)

        proposal = f.pending[-1][1]
        census = public_company.collect(f.source.home, proposal, fetch=fetch, clock=lambda: f.at)
        self.assertTrue(public_company.verify(f.source.home, proposal, census, unavailable=missing,
                                             empty=census["status"] == "no_match"))
        f.pending[-1][0].set_result((census, True, None))
        return f.tick()

    def test_idle_only_live_activity_then_atomic_replacement_and_no_auto_selection(self):
        f = self.f
        self.assertTrue(self.previous()["refresh_due"])
        self.assertEqual(f.tick(opened=True), self.old)
        self.assertEqual(f.tick(queue=[SimpleNamespace(when=f.now + timedelta(seconds=179))]), self.old)
        f.worker.tick(f.book, f.settings, f.now, [], False, dict(public_research=False))
        self.assertEqual(len(f.pending), 2)
        follow = self.advance()
        self.assertEqual(self.previous()["refresh"]["status"], "waiting")
        f.pending[-1][0].set_running_or_notify_cancel()
        page = f.front()
        activity = self.previous()["refresh"]
        self.assertEqual((activity["status"], activity["version"]), ("running-agent2", follow["version"]))
        self.assertEqual(self.previous()["refresh_at"], follow["started_at"])
        self.assertEqual(activity["news"]["opened"], 1)
        self.assertNotIn("buyer_news", self.previous())
        self.assertEqual(f.front(True)["owner_flow"]["public_research"]["refresh"], activity)
        node = next(n for n in page["agent_flow"]["nodes"] if n["id"] == "agent2")
        self.assertEqual((node["state"], node["input"]), ("running", follow["version"]))
        complete = self.finish()
        self.assertEqual(complete["status"], "ready")
        report = self.report()
        self.assertNotIn("refresh", report)
        self.assertIsNone(report["preference"])
        self.assertEqual(report["handoff"]["version"], follow["handoff"])
        self.assertEqual(report["census"]["proposal"], follow["proposal"])
        self.assertNotEqual(report["census"]["version"], self.old["census"])
        used = f.book.read("public_consumed", complete["consumed"])
        self.assertEqual((used["handoff"], used["census"]), (follow["handoff"], complete["census"]))
        self.assertEqual(report["buyer_news"]["accepted"], 1)
        with self.assertRaisesRegex(ValueError, "CHOICE_CHANGED"):
            owner_flow.decide(f.book, self.bookmark, lambda: f.now, "empty")
        f.worker = research.PublicCycle(f.root)
        f.now += timedelta(days=1)
        self.assertEqual(f.tick(), complete)
        self.assertEqual(len(f.pending), 4)
        for topic in ("company_roster", "direction_choice", "selection", "roster_handoff"):
            self.assertIsNone(f.book.latest(topic, f.at))
        f.book.verify()

    def test_failed_lookup_does_not_renew_original_or_repeat_after_restart(self):
        f = self.f
        self.start()
        f.runtime["public_error"] = "OSError"
        self.assertTrue(self.previous()["refresh_error"])
        f.runtime.pop("public_error")
        f.pending[-1][0].set_exception(OSError("offline"))
        failure = f.tick()
        self.assertEqual(self.previous()["refresh"]["status"], "blocked")
        f.worker = research.PublicCycle(f.root)
        f.now += timedelta(hours=7)
        self.assertEqual(f.tick(), failure)
        self.assertEqual(len(f.pending), 3)
        f.now = instant(self.old["next_at"]).astimezone(ET) - timedelta(microseconds=1)
        self.previous()
        f.now += timedelta(microseconds=1)
        self.assertNotIn("census", self.report())
        with self.assertRaisesRegex(ValueError, "CHOICE_CHANGED"):
            owner_flow.decide(f.book, self.bookmark, lambda: f.now, "empty")
        self.assertEqual(f.tick()["status"], "running-agent1")
        self.assertEqual(len(f.pending), 4)

    def test_no_buyer_supplier_or_empty_result_is_not_a_publication(self):
        self.advance(sale=news._USE)
        checked = self.finish()
        self.assertEqual(self.previous()["refresh"]["status"], "blocked")
        self.assertEqual(self.f.book.read("public_news_checked", checked["checked"])["proposal"],
                         checked["proposal"])
        self.assertEqual(len(list(self.f.book.rows("public_consumed", self.f.at))), 1)

    def test_empty_agent1_receipt_keeps_existing_companies_and_expires_on_time(self):
        self.start()
        f = self.f
        proposal = public_discovery.collect(
            f.source.home, clock=lambda: f.at, buyer_fetch=news.pages([]).__getitem__,
            fetch=lambda q: canonical(dict(results=[], page_metadata=dict(page=1, hasNext=False))))
        self.assertTrue(public_discovery.verify(f.source.home, proposal, empty=True))
        f.pending[-1][0].set_result((proposal, True, None))
        f.tick()
        attempt = self.previous()["refresh"]
        self.assertEqual(attempt["status"], "blocked")
        self.assertEqual(attempt["news"]["opened"], 0)
        self.assertEqual(len(f.pending), 3)
        f.now = instant(self.old["next_at"]).astimezone(ET)
        self.assertNotIn("census", self.report())

    def test_parent_only_directory_does_not_replace_direct_choices(self):
        self.advance(federal=True, sale=news._USE)
        result = self.finish(parent_only=True)
        self.assertEqual(result["status"], "blocked")
        self.assertIn("待核关系", self.previous()["refresh"]["reason"])

    def test_restart_with_only_a_start_receipt_never_recollects_agent1(self):
        work = self.start()
        f = self.f
        f.runtime.pop("_public_work", None)
        f.now += timedelta(seconds=60)
        f.worker = research.PublicCycle(f.root)
        interrupted = f.tick()
        self.assertEqual(interrupted["batch"], work["batch"])
        self.assertEqual(self.previous()["refresh"]["status"], "blocked")
        f.now += timedelta(hours=7)
        self.assertEqual(f.tick(), interrupted)
        self.assertEqual(len(f.pending), 3)

    def test_empty_buyer_source_does_not_republish_federal_contracts(self):
        self.advance(federal=True, sale=None)
        self.assertIn("未发现", self.previous()["refresh"]["reason"])

    def test_failed_buyer_source_does_not_republish_federal_contracts(self):
        self.advance(federal=True, outage=True)
        self.assertIn("未取齐", self.previous()["refresh"]["reason"])

    def test_unnamed_news_cannot_borrow_a_federal_match(self):
        self.advance(federal=True, sale=news._USE)
        checked = self.finish()
        self.assertEqual(checked["status"], "blocked")
        self.assertIn("具名公司", self.previous()["refresh"]["reason"])
        self.assertEqual(self.f.book.read("public_news_checked", checked["checked"])["proposal"],
                         checked["proposal"])

    def test_expiry_does_not_accelerate_the_new_directory_retry(self):
        f = self.f
        expiry = instant(self.old["next_at"]).astimezone(ET)
        f.now = expiry - timedelta(minutes=10)
        follow = self.advance()
        retry = self.finish(missing=True)
        self.assertEqual(instant(retry["next_at"]), f.now + timedelta(hours=1))
        self.assertEqual(self.previous()["refresh"]["retry_at"], retry["next_at"])
        f.now = expiry
        self.assertEqual(f.tick(), retry)
        self.assertNotIn("census", self.report())
        f.now += timedelta(minutes=50)
        self.assertEqual(f.tick()["handoff"], follow["handoff"])
        self.assertEqual(len(f.pending), 5)

    def test_retry_uses_its_own_handoff_and_never_mutates_the_old_one(self):
        follow = self.advance()
        refused = self.finish(missing=True)
        self.assertEqual(self.previous()["refresh"]["retry_at"], refused["next_at"])
        self.f.worker = research.PublicCycle(self.f.root)
        self.f.now += timedelta(hours=1)
        self.assertEqual(self.f.tick()["handoff"], follow["handoff"])
        self.previous()
        self.assertEqual(self.finish()["handoff"], follow["handoff"])
        self.assertEqual(len(list(self.f.book.rows("direction_handoff", self.f.at))), 2)

    def test_mismatched_result_and_changed_scope(self):
        f = self.f
        self.advance()
        wrong = dict(f.source.collect(), at=f.at, started_at=f.at)
        wrong.pop("version")
        wrong["version"] = research.ref(wrong)
        f.pending[-1][0].set_result((wrong, True, None))
        self.assertEqual(f.tick()["status"], "blocked")
        self.previous()
        self.assertEqual(research.project(f.book, dict(f.settings, weeks=1), f.at, f.runtime)["status"], "waiting")
        f.book.once("restart", f.at, lambda: owner_flow._send(f.book, "direction_restart",
                                                           dict(at=f.at, previous=self.old["version"])))
        self.assertNotIn("census", self.report())
        with self.assertRaisesRegex(ValueError, "CHOICE_CHANGED"):
            owner_flow.decide(f.book, self.bookmark, lambda: f.now, "empty")
