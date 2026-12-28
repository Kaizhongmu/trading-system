"""Pre-open receipts can retire event evidence, never the owner's frozen choices."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import test_research_runtime as lab
from test_company_handoff import news_in
from test_owner_flow import SUNDAY, seed
from trading_system.core import instant
from trading_system.runtime import owner_flow
from trading_system.runtime.engine import opening_choice


def morning(time):
    return lab.clock(time, lab.TARGET)


class RosterRevision(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.engine = seed(Path(tmp.name))
        b = self.book = self.engine.b
        self.addCleanup(b.close)
        at = lab.clock("23:51")

        def choose(**body):
            owner_flow.decide(b, body, lambda: instant(at), b.selection_revision())

        view = owner_flow.project(b, lab.SETTINGS, at)
        self.assertTrue(view["automatic"])
        self.assertCountEqual(view["selected"], [d["ref"] for d in view["directions"]])
        self.assertIsNone(view["roster"])
        group = next(g for g in view["groups"] if g["category"] == "test")
        symbols = ["UNIT", "OTHERA"]
        choose(census=view["census"], symbols=symbols,
               profiles={r["symbol"]: r["score_version"] for r in group["companies"]
                         if r["symbol"] in symbols})
        self.extra = lab.article(article_id="extra", source_url="https://example.invalid/extra",
                                 body_sha256=lab.ref("EXTRA"))
        event = lab.event([self.extra], document_id="event-2", window_ref="segment2", type="product")
        news_in(self.engine, lab.checked(self.extra) + lab.checked(event))
        for task in self.engine.tasks(SUNDAY, lab.SETTINGS):
            if task.name in ("agent3", "prepare"):
                self.engine.execute(task)
        self.base = b.latest("checkpoint", lab.clock("23:59", SUNDAY))
        self.assertEqual(self.base["revision"], "v1")
        self.assertEqual(len(b.read("prior", self.base["card"])["events"]["impacts"]), 2)

    def revise(self, when, *, prices=True):
        b = self.book
        correction = dict(self.extra, revision=2, updated_at=morning("07:01"),
                          body_seen_at=morning("07:02"), first_knowable_at=morning("07:03"),
                          available_at=morning(when), body_sha256=lab.ref("changed"))
        news_in(self.engine, lab.checked(correction))
        if prices:
            with b.transaction():
                for symbol in ("UNIT", "MKT", "SECT"):
                    self.engine.feed.put(dict(
                        kind="pre", fixture=True, symbol=symbol, day=lab.TARGET, source="fixture",
                        observed_at=morning("08:28"), available_at=morning("08:29"), pre_bps=12,
                    ))
        task = next(t for t in self.engine.tasks(lab.TARGET, lab.SETTINGS) if t.part == "v2")
        self.assertTrue(self.engine.execute(task))
        revision = b.read("checkpoint", task.key)
        self.assertEqual(revision["parent"], self.base["card"])
        self.assertEqual(lab.ref(b.read("prior", self.base["card"])), self.base["card"])
        self.assertEqual(lab.ref(b.read("research", self.base["research"])), self.base["research"])
        for key in ("settings", "roster", "roster_cutoff", "baseline", "model"):
            self.assertEqual(revision[key], self.base[key])
        current = b.read("research", revision["research"])
        self.assertEqual(current["at"], morning("08:30"))
        self.assertEqual(current["review"]["reviewed_at"], current["at"])
        choice, reasons = opening_choice(b, lab.TARGET, morning("09:00"))
        self.assertEqual(choice, revision)
        self.assertEqual(reasons, revision["holds"])
        return current, revision

    def test_revised_support_removed_from_rechecked_card(self):
        report, revision = self.revise("07:04")
        self.assertEqual([e["type"] for e in report["events"]], ["earnings"])
        self.assertTrue(revision["eligible"])
        impacts = self.book.read("prior", revision["card"])["events"]["impacts"]
        self.assertEqual([e["event_id"] for e in impacts], [report["events"][0]["event_id"]])

    def test_no_price_fallback_to_withdrawn_support(self):
        _, revision = self.revise("07:04", prices=False)
        self.assertFalse(revision["eligible"])
        self.assertIn("EVENT_SUPPORT_WITHDRAWN", revision["holds"])

    def test_after_cutoff_receipt_never_changes_morning_card(self):
        report, revision = self.revise("08:31")
        self.assertEqual({e["type"] for e in report["events"]}, {"earnings", "product"})
        self.assertTrue(revision["eligible"])

    def test_morning_packets_must_match_frozen_roster(self):
        b = self.book
        at = morning("07:15")
        for name, context in (
            ("manual", dict(manual=True)),
            ("obsolete", dict(roster=lab.ref("other roster"))),
            ("approved", dict(roster=self.base["roster"])),
        ):
            packet = dict(role="agent3", context=context, at=at)
            b.once("packet/" + name, at, lambda: b.send("research_packet", name, packet))
            source = lab.article(article_id=name, source_url="https://example.invalid/" + name,
                                 body_sha256=lab.ref(name))
            event = lab.event([source], document_id=name, window_ref=name, type="product",
                              available_at=at, packet_ref=lab.ref(packet))
            news_in(self.engine, lab.checked(source) + lab.checked(event))
        report, revision = self.revise("07:04")
        self.assertTrue(revision["eligible"])
        products = [e for e in report["events"] if e["type"] == "product"]
        self.assertEqual(len(products), 1)
        self.assertEqual(products[0]["article_refs"], [lab.ref(source)])
