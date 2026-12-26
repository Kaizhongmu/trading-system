"""Legacy Learning leads stay distinct from filings, decisions and the PDF clock."""
from pathlib import Path
import os
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system.core import canonical, digest, instant
from trading_system.runtime import brief_material, briefs, desk, subscription
from trading_system.runtime.book import Book
from trading_system.runtime.engine import Engine
from trading_system.runtime.clock import et
from trading_system.runtime.inputs import Feed
from test_application import FIRST, LAST, SETTINGS, fill
from test_learn import evidence

DAY = "2026-11-26"
KEY = DAY + "/learning"
WORK = "Anonymous synthetic reference"
URL = "https://arxiv.org/pdf/0000.00000"
START = et(DAY, "20:05").isoformat()
END = et(DAY, "20:07").isoformat()
VERIFIED = et(DAY, "20:08").isoformat()
AVAILABLE = et(DAY, "20:09").isoformat()
TRAIN = et(FIRST, "00:01").isoformat()
LATER = et(FIRST, "00:03").isoformat()


class Handoff(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.open()
        self.b.select(et(DAY, "00:00").isoformat(), **SETTINGS)

    def open(self):
        self.b = Book(self.home / "fixture", "fixture")
        self.addCleanup(self.b.close)
        self.feed = Feed(self.b)

    def lead(self, *, url=URL, wrong=False, legacy=False, changed=False):
        item = dict(
            title=WORK,
            publisher="Synthetic authors",
            url=url,
            finding="draft only",
            limitation="fixture",
            date="",
        )
        lead = subscription.web_lead(item, "learning", START, END)
        if changed:
            lead["publisher"] = "Different source"
        self.ident = digest(canonical(lead))

        def finish():
            self.b.send(
                "usage",
                KEY,
                dict(
                    role="learning",
                    production=False,
                    mode="subscription",
                    requested_at=START,
                    finished_at=END,
                    status="leads",
                ),
            )
            self.feed.put(dict(kind="news", record=lead, available_at=END, fixture=True))
            note = dict(
                role="learning", usable=False, status="awaiting_source_check", at=END, items=[item]
            )
            if not legacy:
                note["checks"] = [
                    dict(
                        role="learning",
                        article_ref="0" * 64 if wrong else self.ident,
                        title=WORK,
                        at=END,
                        status="awaiting_source_check",
                    )
                ]
            self.b.send("research_notes", KEY, note)

        self.b.once("response/" + KEY, END, finish)

    def prior(self, **changes):
        row = dict(
            evidence("ofi"),
            work=WORK,
            first_known_at=END,
            verified_at=VERIFIED,
            qualitative=False,
            evidence_key="arXiv:0000.00000/2.1",
        )
        self.feed.put(
            dict(kind="learning", record=dict(row, **changes), fixture=True, available_at=AVAILABLE)
        )

    def papers(self, at=LATER):
        return briefs.queue(self.b, at)["papers"]

    def file(self, name, raw):
        p = self.home / name
        p.write_bytes(raw)
        p.chmod(0o600)
        second = instant(START).timestamp()
        os.utime(p, (second, second))
        return p

    def test_legacy_lead_original_and_old_candidate_have_separate_clocks(self):
        self.lead(legacy=True)
        self.prior()
        engine = Engine(self.b, FIRST, LAST)
        fill(engine, n=0)
        engine.run(through=TRAIN)
        self.assertEqual(self.papers(START), [])
        self.assertNotIn("previous", self.papers(VERIFIED)[0])
        before = self.papers(AVAILABLE)[0]["previous"]
        self.assertEqual(before["checked"], VERIFIED)
        self.assertEqual(instant(before["available"]), instant(AVAILABLE))
        self.assertEqual(before["decisions"], [])
        pending = self.papers(TRAIN)[0]
        self.assertEqual(pending["status"], "awaiting_material")
        self.assertNotIn("edition", pending)
        (decision,) = pending["previous"]["decisions"]
        self.assertEqual(decision["status"], "PENDING")
        self.assertEqual(decision["reasons"], ["S31_S34_WARMUP"])
        self.assertFalse(decision["adopted"])
        view = desk.project(self.b, at=TRAIN)
        self.assertEqual(view["briefs"]["papers"], [pending])
        self.assertEqual(view["learning"]["cards"][0]["rule_key"], decision["rule"])
        self.assertEqual(view["training"]["model_ref"], decision["model_ref"])
        self.assertEqual(view["training"]["decisions"][0]["status"], decision["status"])
        pdf = self.file("source", b"%PDF-fixture\nstartxref\n1\n%%EOF")
        receipt = brief_material.acquire(self.b, self.ident, path=pdf, clock=lambda: LATER)
        self.assertEqual(self.papers(TRAIN), [pending])
        (item,) = self.papers()
        self.assertEqual(item["previous"], pending["previous"])
        self.assertIsNone(item["previous"]["same_edition"])
        self.assertEqual(item["edition"], receipt["version_ref"])
        self.assertEqual(item["received"], LATER)
        self.assertEqual(item["status"], "awaiting_proposal")
        self.assertEqual(len(item["missing"]), 6)
        self.assertFalse(item["usable"])
        self.assertEqual(len(self.feed.records("learning", LATER)), 1)
        self.assertEqual(briefs.advance(self.b, LATER)["counts"], {})
        self.b.verify()
        self.b.close()
        self.open()
        self.assertEqual(self.papers(), [item])
        changed = et(FIRST, "00:04").isoformat()
        self.b.select(changed, **dict(SETTINGS, symbol="ZZZ"))
        self.assertEqual(self.papers(changed)[0]["previous"]["decisions"], [])
        self.assertEqual(self.papers(), [item])

    def test_only_a_submitted_and_independently_checked_paper_can_feed_a_new_candidate(self):
        from test_briefs import report

        self.lead()
        doc = self.file("source", b"%PDF-fixture\nstartxref\n1\n%%EOF")
        receipt = brief_material.acquire(self.b, self.ident, path=doc, clock=lambda: AVAILABLE)
        (item,) = self.papers(AVAILABLE)
        self.assertEqual(item["status"], "awaiting_proposal")
        self.assertEqual(self.feed.records("learning", AVAILABLE), [])
        research = report("learning")
        research["paper"][0]["work"] = item["title"]
        draft = dict(
            mode="fixture",
            role="learning",
            symbol=SETTINGS["symbol"],
            lead_refs=[item["lead"]],
            findings=["synthetic limitation"],
            research=research,
        )
        path = self.file("submission", canonical(draft))
        draft_time = et(DAY, "20:10").isoformat()
        sent = briefs.submit(self.b, "learning", path, clock=lambda: draft_time)
        queue = briefs.advance(self.b, draft_time)
        self.assertEqual(queue["papers"], [])
        self.assertEqual(self.papers(AVAILABLE), [item])
        (waiting,) = queue["rows"]
        self.assertEqual(waiting["draft"], sent["drafts"][0])
        self.assertEqual(waiting["status"], "awaiting_review")
        self.assertEqual(waiting["support"][0]["edition"], receipt["version_ref"])
        self.assertFalse(self.feed.records("learning", draft_time))
        review = et(DAY, "20:11").isoformat()
        vote = dict(
            mode="fixture",
            packet=waiting["packet"],
            reviewer="independent_fixture",
            decision="approved",
            reviewed_at=review,
            complete_originals=True,
            evidence_matches=True,
            note="only for anonymous flow test",
        )
        self.file(self.b.root / "research-reviews" / (waiting["packet"] + ".json"), canonical(vote))
        self.assertEqual(briefs.advance(self.b, review)["rows"][0]["status"], "delivered")
        (record,) = self.feed.records("learning", review)
        self.assertEqual(record["document_ref"], receipt["version_ref"])
        engine = Engine(self.b, FIRST, LAST)
        fill(engine, n=0)
        engine.run(through=TRAIN)
        view = desk.project(self.b, at=TRAIN)
        (proposal,) = view["learning"]["cards"]
        self.assertEqual(proposal["source"]["verified_ref"], record["verified_ref"])
        self.assertEqual(view["training"]["decisions"][0]["candidate_id"], proposal["candidate_id"])
        self.assertEqual(view["training"]["decisions"][0]["status"], "PENDING")
        self.assertEqual(view["briefs"]["papers"], [])
        self.b.verify()

    def test_equal_first_seen_instants_have_the_same_disposition_but_nearby_instants_do_not(self):
        self.lead(legacy=True)
        self.prior(first_known_at=instant(END).isoformat(), source_url=URL.replace("/pdf/", "/abs/"))
        self.prior(first_known_at=et(DAY, "20:07:01").isoformat(), verified_ref="other")
        self.prior(verified_ref="bad clock", verified_at=AVAILABLE, original_verified_at="?")
        self.prior(verified_ref="wrong edition", source_url=URL + "v3")
        engine = Engine(self.b, FIRST, LAST)
        fill(engine, n=0)
        engine.run(through=TRAIN)
        prior = self.papers(TRAIN)[0]["previous"]
        self.assertEqual(prior["first_known_at"], instant(END).isoformat())
        self.assertEqual(prior["reference"], "test-check")
        # Even a broken optional clock in one legacy record cannot hide the desk.
        view = desk.project(self.b, at=TRAIN)
        self.assertEqual(view["briefs"]["papers"][0]["previous"], prior)

    def test_cannot_complete_an_earlier_decision_with_a_different_transaction(self):
        self.lead(legacy=True)
        self.prior(first_known_at=et(DAY, "20:07").isoformat(timespec="microseconds"))
        engine = Engine(self.b, FIRST, LAST)
        fill(engine, n=0)
        engine.run(through=TRAIN)
        self.assertEqual(self.papers(TRAIN)[0]["previous"]["decisions"][0]["status"], "PENDING")
        ((key, _, _),) = self.b.rows("training", TRAIN)
        cp = self.b.read("checkpoint", key)
        contents = {
            t: (i, self.b.read(t, i))
            for t, i in (
                ("prior", cp["card"]),
                ("model", cp["model"]),
                ("learning", key),
                ("training", key),
                ("checkpoint", key),
            )
        }
        for shifted in ("prior", "model", "learning", "checkpoint"):
            for late in (TRAIN, LATER):
                with self.subTest(shifted=shifted, when=late):
                    other = Handoff()
                    other.setUp()
                    try:
                        other.lead(legacy=True)
                        other.prior(first_known_at=et(DAY, "20:07").isoformat(timespec="microseconds"))

                        def emit(t):
                            other.b.send(t, *contents[t])

                        other.b.once(key, TRAIN, lambda: [emit(t) for t in contents if t != shifted])
                        other.b.once(key + "/separate", late, lambda: emit(shifted))
                        for cutoff in (TRAIN, LATER):
                            self.assertFalse(other.papers(cutoff)[0]["previous"]["decisions"])
                            self.assertEqual(other.b.training_parts(key), (None, None))
                        other.b.verify()
                    finally:
                        other.doCleanups()

    def test_same_title_and_date_do_not_conflate_arxiv_editions(self):
        self.lead(url=URL + "v2")
        self.prior()
        self.assertEqual(self.papers()[0]["citation_count"], 0)
        self.assertNotIn("previous", self.papers()[0])

    def test_same_title_and_date_do_not_assign_ambiguous_prior_sources(self):
        self.lead()
        self.prior()
        self.prior(verified_ref="different", evidence_key="arXiv:0000.00000/3")
        self.assertEqual(self.papers()[0]["citation_count"], 2)
        self.assertNotIn("previous", self.papers()[0])

    def test_explicit_mismatched_check_does_not_fall_back_to_legacy_matching(self):
        self.lead(wrong=True)
        self.assertEqual(self.papers(), [])

    def test_modified_publisher_cannot_acquire_unrelated_check(self):
        self.lead(legacy=True, changed=True)
        self.assertEqual(self.papers(), [])
