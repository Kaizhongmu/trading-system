"""Exercise the original Agent 3, approval, Part 1 and minute paths with synthetic sources."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import test_briefs as packets
import test_company_handoff as handoff
import test_research_runtime as lab
import test_sec_disclosures as sec
from trading_system.core import instant
from trading_system.runtime import brief_material, briefs, day_segments, desk, result
from trading_system.runtime.book import Book
from trading_system.runtime.engine import Engine
from trading_system.runtime.research_evidence import ref

DAY = lab.TARGET
STAMP = handoff.et(DAY, "09:38:08").isoformat()
PUBLISHED = lab.clock("11:55")
BODY = b"<html><body>Unit reports completed quarter sales of 12 units.</body></html>"


def proposal(root, *, late=False, kind="earnings", mirrored=False):
    root.mkdir(exist_ok=True)
    p = packets.Packets()
    p.root = root
    p.b = Book(root / "fixture", "fixture")
    try:
        p.b.select(lab.clock("13:00"), **lab.SETTINGS)
        p.f = Engine(p.b, handoff.first, DAY).feed
        s = sec.Disclosures()
        s.home, s.book, s.feed = root, p.b, p.f
        packets.write(p.b.root / "sources.json", sec.CONFIG)
        s.filing()
        primary = ref(s.primary)
        release = s.lead(s.primary["source_url"].rsplit("/", 1)[0] + "/release.htm")
        p.articles = [release, primary]
        report = packets.report("agent3")
        event = report["event"][0]
        event.update(type=kind, reason="Reported results")
        body, fact = BODY, "Company reported 12 units."
        if kind == "guidance":
            body = body.replace(
                b"</body>", b" The company projects 15 units for the next quarter.</body>"
            )
            fact = "Company projects 15 units for next quarter."
            event.update(reason="Issuer outlook")
        if mirrored:
            ir = s.lead("https://example.org/quarter")
            p.articles[1] = ir
            report["readings"] = packets.readings(2)
            s.material(ir, body, "13:11", PUBLISHED)
            event.update(sources=[0, 1])
        for item in report["readings"]:
            item.update(facts=[fact], topic="SEC")
        p.source, p.release, p.primary = s, release, primary
        if not late:
            s.material(release, body, "13:11", PUBLISHED)
        p.key = p.send("agent3", report, when="13:12")
        return p
    except BaseException:
        p.b.close()
        raise


def complete(p, **review):
    step = p.row(p.key, "13:13")
    assert step["status"] == "awaiting_review", step
    p.review(step["packet"], "13:14", **review)
    step = p.row(p.key, "13:15")
    assert step["status"] == "awaiting_blind_votes", step
    for i in (1, 2, 3):
        p.vote(step["poll"], i, at=lab.clock("13:16"), intensity=0.3 + 0.08 * i)
    final = p.row(p.key, "13:17")
    assert final.get("stage") == "poll", final
    p.review(final["packet"], "13:18", **review)
    delivered = p.row(p.key, "13:19")
    assert delivered["status"] == "delivered", delivered


def run(root, *, late=False, mirrored=False):
    p = proposal(root, late=late, mirrored=mirrored)
    try:
        if late:
            assert p.row(p.key, "13:13")["status"] == "awaiting_source"
        else:
            complete(p)
        engine = Engine(p.b, handoff.first, DAY)
        handoff.populate(engine, amplitude=True, include_event=False)
        bar = engine.feed.panel(lab.SETTINGS, lab.clock("14:00"), DAY)[lab.DAY]["UNIT"]
        close = bar["close"]
        engine.feed.put(
            dict(bar, open=close - 1, low=close - 1.1, high=close + 0.1, available_at=lab.clock("14:30"))
        )
        if late:
            received = lab.clock("08:45", DAY)
            proof = brief_material.acquire(
                p.b,
                p.release,
                clock=lambda: received,
                path=packets.write(root / "delayed.htm", BODY),
                published_at=PUBLISHED,
            )
            assert proof["at"] == received
            before = briefs.advance(p.b, lab.clock("08:30", DAY))
            assert before["rows"][0]["status"] == "awaiting_source"
            after = briefs.advance(p.b, received)
            assert after["rows"][0]["status"] == "awaiting_review"
        engine.run(through=STAMP)
        return engine
    except BaseException:
        p.b.close()
        raise


class DisclosureHandoff(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def test_primary_and_release_to_prior_and_minute(self):
        early = run(self.root / "early")
        self.addCleanup(early.b.close)
        late = run(self.root / "late", late=True)
        self.addCleanup(late.b.close)

        def read(engine):
            row = engine.b.read("daily", DAY)
            trial = day_segments.recorded("fixture", row)
            self.assertTrue(row["issued"])
            self.assertEqual(trial["status"], "research")
            detail = result.project(engine.b, STAMP, symbol="UNIT", day=DAY, slot=0)
            slot = engine.b.read("slot", DAY + "/0")
            self.assertEqual(row["checkpoint"]["card"], slot["features"]["card_digest"])
            self.assertFalse(trial["published"] or slot["prediction"]["published"])
            self.assertIsNotNone(detail["points"][0]["model"]["error_bps"])
            return trial, detail

        trial, detail = read(early)
        control, empty = read(late)
        (item,) = detail["basis"]["events"]
        proof = item["disclosure"]
        self.assertEqual(instant(proof["accepted_at"]), instant(lab.clock("12:00")))
        self.assertEqual(proof["filing_received_at"], lab.clock("13:04"))
        self.assertEqual(proof["ready_at"], lab.clock("13:11"))
        (release,) = proof["releases"]
        self.assertEqual((release["release_kind"], release["exhibit_number"]), ("exhibit", "99.1"))
        self.assertEqual(instant(release["published_at"]), instant(PUBLISHED))
        self.assertEqual(item["available_at"], lab.clock("13:19"))
        self.assertEqual(trial["event_status"], "matched")
        self.assertFalse(empty["basis"]["events"])
        self.assertEqual(control["event_status"], "missing_or_partial")
        self.assertNotEqual(trial["mu_id"], control["mu_id"])
        self.assertAlmostEqual(trial["mu_on"] - control["mu_on"], item["on"] / 2)
        self.assertAlmostEqual(trial["mu_close"], trial["mu_on"] + trial["mu_id"])
        (entry,) = desk.project(early.b, at=STAMP)["research"]["event_status"]["rows"]
        self.assertEqual(entry["disclosure"], proof)
        again = Book(early.b.root, "fixture", readonly=True)
        try:
            self.assertEqual(result.project(again, STAMP, symbol="UNIT", day=DAY, slot=0), detail)
        finally:
            again.close()

    def test_two_sources_single_effect_and_corrected_primary(self):
        engine = run(self.root, mirrored=True)
        b = engine.b
        self.addCleanup(b.close)
        daily = b.read("daily", DAY)
        trial = day_segments.recorded("fixture", daily)
        prior = daily["card"]
        (one,) = prior["events"]["impacts"]
        # Direction and intensity are blind medians, not the number of copies.
        self.assertAlmostEqual(one["on"], -2 * 0.2 * 0.46 * one["decay"])
        self.assertAlmostEqual(one["id"], 6 * 0.2 * 0.46 * one["decay"])
        result_at = result.project(b, STAMP, symbol="UNIT", day=DAY)
        (event,) = result_at["basis"]["events"]
        disclosure = event["disclosure"]
        self.assertEqual({r["release_kind"] for r in disclosure["releases"]}, {"issuer", "exhibit"})
        self.assertEqual(len(event["sources"]), 2)
        # The primary loses the link, while the two published article bodies have not changed.
        later = lab.clock("10:01", DAY)
        brief_material.acquire(
            b,
            disclosure["filing_ref"],
            clock=lambda: later,
            path=packets.write(self.root / "update.htm", sec.DOC.replace(b"release.htm", b"else.htm")),
        )
        board = briefs.advance(b, later)
        self.assertTrue(
            any(
                x.get("reason") == "SEC_EXHIBIT_UNLINKED" or x.get("reason") == "SEC_ISSUER_UNLINKED"
                for x in board["rows"]
            )
        )
        from datetime import timedelta
        from trading_system.runtime.research_evidence import register

        def current(at):
            jobs = register(
                engine.feed.records("news", at), at=at, start=instant(at) - timedelta(days=14)
            )[3]
            (entry,) = jobs["event"]
            return entry

        self.assertTrue(current(STAMP)["current"])
        self.assertFalse(current(later)["current"])
        self.assertEqual(instant(current(later)["support_retired_at"]), instant(later))
        self.assertEqual(result.project(b, STAMP, symbol="UNIT", day=DAY), result_at)
        self.assertEqual(day_segments.recorded("fixture", b.read("daily", DAY)), trial)

    def test_mirrored_layout_refresh_keeps_original_review_and_bridge(self):
        p = proposal(self.root, mirrored=True)
        self.addCleanup(p.b.close)
        initial = p.row(p.key, "13:13")
        changed = BODY.replace(b"<body>", b'<body class="updated"><!-- layout -->')
        p.source.material(p.release, changed, "13:14", PUBLISHED)
        current = p.row(p.key, "13:15")
        self.assertEqual(current["packet"], initial["packet"])
        p.review(initial["packet"], "13:16")
        self.assertEqual(p.row(p.key, "13:17")["status"], "awaiting_blind_votes")

    def test_same_edition_rediscovered_by_second_route_keeps_blind_poll(self):
        from trading_system.runtime.subscription import web_lead

        p = proposal(self.root, mirrored=True)
        self.addCleanup(p.b.close)
        step = p.row(p.key, "13:13")
        p.review(step["packet"], "13:14")
        before = p.row(p.key, "13:15")
        self.assertEqual(before["status"], "awaiting_blind_votes")
        original, _ = brief_material.source(p.b, p.release, lab.clock("13:15"))
        lead = web_lead(
            dict(publisher=original["publisher"], title=original["title"], url=original["source_url"]),
            "agent3",
            lab.clock("13:15"),
            lab.clock("13:16"),
        )
        p.f.put(dict(kind="news", record=lead, fixture=True, available_at=lab.clock("13:16")))
        p.source.material(ref(lead), BODY, "13:17", PUBLISHED)
        after = p.row(p.key, "13:18")
        self.assertEqual(after["status"], "awaiting_blind_votes")
        self.assertEqual(after["poll"], before["poll"])
        p.source.material(ref(lead), BODY.replace(b"12 units", b"18 units"), "13:20", PUBLISHED)
        corrected = p.row(p.key, "13:21")
        self.assertEqual(corrected["status"], "superseded")
        self.assertNotEqual(corrected["replacement"], p.key)
        self.assertIsNone(p.b.read("research_delivery", p.key))

    def test_disclosed_outlook_reaches_research_only_after_both_reviews(self):
        p = proposal(self.root, kind="guidance")
        self.addCleanup(p.b.close)
        complete(p, issuer_guidance_confirmed=True)
        engine = Engine(p.b, handoff.first, DAY)
        handoff.populate(engine, include_event=False)
        (entry,) = desk.project(p.b, at=lab.clock("14:02"))["research"]["event_status"]["rows"]
        self.assertEqual((entry["status"], entry["type"]), ("eligible", "guidance"))
        self.assertEqual(entry["disclosure"]["accession"], p.source.primary["accession"])

    def test_guidance_requires_explicit_issuer_fact_check(self):
        p = proposal(self.root, kind="guidance")
        self.addCleanup(p.b.close)
        initial = p.row(p.key, "13:13")
        p.review(initial["packet"], "13:14")
        self.assertEqual(p.row(p.key, "13:15")["reason"], "SEC_GUIDANCE_UNVERIFIED")
        self.assertIsNone(p.b.read("research_poll", p.key))
        self.assertFalse(
            any(r.get("kind") == "event" for _, r in p.f.envelopes("news", lab.clock("14:00")))
        )

    def test_primary_only_no_fact_and_conflicting_disclosure(self):
        p = proposal(self.root)
        self.addCleanup(p.b.close)
        p.articles.reverse()
        key = p.send("agent3", when="13:13")
        self.assertEqual(p.row(key, "13:14")["reason"], "SEC_RELEASE_REQUIRED")
        p.articles.reverse()
        info = packets.report("agent3")
        info["readings"][0].update(facts=[], opinions=[dict(speaker="editor", opinion="opinion")])
        key = p.send("agent3", info, when="13:15")
        self.assertEqual(p.row(key, "13:16")["reason"], "SEC_RELEASE_FACT_REQUIRED")
        info = packets.report("agent3")
        info["event"][0]["document_id"] = "sec-2.02:0000000002-26-999999"
        wrong = p.send("agent3", info, when="13:17")
        self.assertEqual(p.row(wrong, "13:18")["reason"], "SEC_CONFLICTING_FILINGS")
