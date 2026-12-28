"""Synthetic, isolated packets. No genuine opinions, reviewers, network, subscription or market."""
from __future__ import annotations

from pathlib import Path
import os
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import canonical, decode, instant
from trading_system.runtime import brief_schema, briefs, brief_material, subscription, learn
from trading_system.runtime.book import Book
from trading_system.runtime.inputs import Feed
from trading_system.runtime.research_sources import _lead
from trading_system.runtime.research_evidence import ref
from trading_system.runtime.research_companies import _AMOUNTS
from test_research_runtime import clock, SETTINGS, CAL, run, article, company


def write(path, value, at="13:00"):
    raw = value if type(value) is bytes else canonical(value)
    path.write_bytes(raw)
    path.chmod(0o600)
    ts = instant(clock(at)).timestamp()
    os.utime(path, (ts, ts))
    return path


def readings(n):
    return [
        dict(
            item=i,
            translated_title="资料" + str(i),
            domains=["test"],
            symbols=["UNIT"],
            topic="Issuer IR",
            credibility="official",
            facts=["fact"],
            opinions=[],
        )
        for i in range(n)
    ]


def report(role):
    if role == "learning":
        return dict(
            paper=[
                dict(
                    source=0,
                    work="Test work",
                    year=2025,
                    chapter_or_page="p1",
                    applicability="Synthetic only",
                    qualitative=True,
                    factor="c2_marubozu",
                )
            ]
        )
    if role == "agent1":
        return dict(
            readings=readings(2),
            trend=[
                dict(
                    sources=[0, 1],
                    category="test",
                    sector="one",
                    subsector="two",
                    logic="three",
                    demand_scale="four",
                    expected_window="five",
                    duration="structural",
                    topic="technology",
                    drivers=["driver"],
                    falsifiers=["counter"],
                    impact=0.2,
                    probability=0.3,
                    confidence=0.4,
                )
            ],
            indicator=[],
        )
    if role == "agent2":
        q = []
        for item in company([article()])["quarters"]:
            row = {k: item[k] for k in ("quarter", "period_end", "unit", "disclosed_at")}
            q.append(dict(row, source=0, **{k: str(item[k]) for k in _AMOUNTS}))
        batch = dict(
            sources=[0, 1],
            symbol="UNIT",
            name="Synthetic Company",
            category="test",
            status="active",
            exchange="NYSE",
            instrument="common",
            status_source=0,
            liquidity_source=None,
            valid_until=clock("14:00", "2027-01-03"),
            basis=[
                dict(
                    dimension=k,
                    stage="repeat_commercial",
                    reason="check",
                    sources=[0, 1],
                    customers=[],
                    advantage=None,
                )
                for k in ("barrier", "maturity", "demand_fit")
            ],
            claims=[],
            invalidations=[],
            quarters=q,
        )
        return dict(readings=readings(2), company=[batch])
    return dict(
        readings=readings(1),
        event=[
            dict(
                sources=[0],
                symbol="UNIT",
                type="earnings",
                document_id="synthetic-document",
                window_ref="window",
                reason="reported",
                major=False,
                transmission=None,
                expiration=False,
                same_tier_conflict=False,
                expectation=None,
            )
        ],
        upcoming=[],
        indicator=[],
        related=[],
        structure=[],
    )


class Packets(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.b = Book(self.root / "mock", "fixture")
        self.addCleanup(self.b.close)
        self.f = Feed(self.b)
        self.b.select(clock("13:00"), **SETTINGS)
        self.articles = []
        for n in (0, 1):
            lead = _lead(
                "unit" + str(n),
                "sample" + str(n),
                ("https://example.org/fiction1" if n else "https://other.example.org/fiction0"),
                "Issuer IR",
                clock("13:01"),
                clock("13:02"),
            )
            self.f.put(dict(kind="news", fixture=True, record=lead, available_at=clock("13:03")))
            self.articles.append(ref(lead))

    def material(self, i=0, when="13:05", body=None):
        raw = ("<html><body>synthetic " + (body or str(i)) + "</body></html>").encode()
        path = write(self.root / ("m" + str(i)), raw)
        return brief_material.acquire(
            self.b, self.articles[i], clock=lambda: clock(when), path=path, published_at=clock("13:01")
        )

    def file(self, role, body):
        return write(
            self.root / (role + ".json"),
            dict(
                mode="fixture",
                role=role,
                symbol="UNIT",
                lead_refs=self.articles,
                findings=["finding", "other"],
                research=body,
            ),
        )

    def send(self, role, body=None, when="13:04"):
        return briefs.submit(
            self.b, role, self.file(role, body or report(role)), clock=lambda: clock(when)
        )["drafts"][0]

    def row(self, ident, when):
        board = briefs.advance(self.b, clock(when))
        return next(x for x in board["rows"] if x["draft"] == ident)

    def review(self, key, when="13:08", **changes):
        folder = self.b.root / "research-reviews"
        blank = decode((folder / (key + ".template")).read_bytes())
        item = dict(
            blank,
            reviewer="independent_qa",
            decision="approved",
            note="Synthetic check",
            reviewed_at=clock(when),
            complete_originals=True,
            evidence_matches=True,
        )
        return write(folder / (key + ".json"), dict(item, **changes), when)

    def vote(self, key, i, **changes):
        folder = self.b.root / "research-ballots"
        stem = key + "-" + str(i)
        blank = decode((folder / (stem + ".template")).read_bytes())
        data = dict(
            blank,
            judge="judge" + str(i),
            isolation="solo" + str(i),
            at=clock("13:13"),
            independent=True,
            direction=i / 10,
            intensity=i / 5,
        )
        return write(folder / (stem + ".json"), dict(data, **changes), "13:13")

    def test_trend_requires_receipts_real_arrival_and_idempotence(self):
        key = self.send("agent1")
        self.assertEqual(self.row(key, "13:05")["status"], "awaiting_source")
        self.material()
        self.assertEqual(self.row(key, "13:05")["status"], "awaiting_source")
        proof = self.material(1)
        self.assertEqual(proof, self.material(1, "13:06"))
        packet = self.row(key, "13:07")["packet"]
        self.assertFalse(run(self.f.records("news", clock("13:07")))["trends"])
        self.review(packet)
        result = self.row(key, "13:12")
        self.assertEqual(result["status"], "delivered", result)
        self.assertFalse(run(self.f.records("news", clock("13:11")))["trends"])
        result = run(self.f.records("news", clock("13:12")))
        self.assertEqual(result["trends"][0]["publisher_count"], 2)
        self.assertEqual(instant(result["trends"][0]["available_at"]), instant(clock("13:12")))
        previous = self.b.verify()
        self.assertEqual(key, self.send("agent1", when="13:13"))
        self.row(key, "13:14")
        self.assertEqual(self.b.verify(), previous)

    def test_draft_readings_show_only_bound_summaries_then_yield_to_reviewed_records(self):
        jobs = report("agent1")
        words = dict(speaker="Example issuer", opinion="Outlook conditional")
        jobs["readings"][0]["opinions"] = [words]
        jobs["readings"][1]["facts"] = ["second source"]
        key = self.send("agent1", jobs)

        def current(t):
            return briefs.queue(self.b, clock(t), show_readings=True)["rows"][0]

        self.assertFalse(any("reading" in src for src in current("13:04")["support"]))
        self.material()
        self.row(key, "13:05")
        self.assertFalse(any("reading" in src for src in current("13:05")["support"]))
        self.material(1)
        dry = self.row(key, "13:07")
        self.assertNotIn("reading", dry["support"][0])
        start = self.b.verify()
        item = current("13:07")
        a, b = (x["reading"] for x in item["support"])
        self.assertEqual((a["facts"], a["opinions"]), (["fact"], [words]))
        self.assertEqual((b["facts"], b["opinions"]), (["second source"], []))
        self.assertEqual(a["reference"]["url"], "https://other.example.org/fiction0")
        self.assertFalse(a["usable"])
        self.assertEqual(a["first_seen"], clock("13:02"))
        self.assertEqual(a["first_knowable"], clock("13:05"))
        self.assertEqual(a["submitted"], clock("13:07"))
        self.assertNotIn("synthetic", str(a))
        self.assertFalse(run(self.f.records("news", clock("13:07")))["trends"])
        self.assertEqual(self.b.verify(), start)
        self.review(dry["packet"])
        self.assertEqual(self.row(key, "13:12")["status"], "delivered")
        self.assertNotIn("support", current("13:12"))
        self.assertEqual(current("13:07"), item)
        prior = run(self.f.records("news", clock("13:11")))
        admitted = run(self.f.records("news", clock("13:12")))
        self.assertFalse(prior["trends"])
        self.assertEqual(admitted["trends"][0]["publisher_count"], 2)

    def test_rejected_visible_lead_stays_closed_outside_queue_page(self):
        key = self.send("agent1")
        self.material()
        self.material(1)
        packet = self.row(key, "13:07")["packet"]
        self.review(packet, decision="rejected", complete_originals=False)
        self.assertEqual(self.row(key, "13:12")["status"], "rejected")
        current = briefs.queue(self.b, clock("13:12"), limit=0, lead_refs=self.articles)
        self.assertEqual(current["rows"], [])
        self.assertEqual([(x["draft"], x["status"]) for x in current["linked"]], [(key, "rejected")])
        self.assertFalse(briefs.queue(self.b, clock("13:12"), limit=0, lead_refs=["other"])["linked"])

    def test_company_uses_four_independent_quarters_and_reuses_prior_article_receipts(self):
        key = self.send("agent1")
        self.material()
        self.material(1)
        self.review(self.row(key, "13:06")["packet"])
        self.row(key, "13:09")
        key = self.send("agent2", when="13:10")
        self.review(self.row(key, "13:11")["packet"], "13:12")
        status = self.row(key, "13:13")
        self.assertEqual(status["status"], "delivered", status)
        a = run(self.f.records("news", clock("13:15")))
        entity = next(r for r in a["companies"] if r["symbol"] == "UNIT")
        self.assertEqual(len(entity["detail"]["quarters"]), 4)
        self.assertEqual(entity["scores"]["barrier"], 4)
        self.assertEqual(entity["status"], "active")
        self.assertEqual(len(a["trends"]), 1)
        self.assertEqual(
            sum(row.get("kind") == "verification" for _, row in self.f.envelopes("news", clock("13:15"))),
            4,
        )

    def test_receipt_cannot_be_self_reviewed_changed_or_backdated(self):
        key = self.send("learning")
        self.material()
        packet = self.row(key, "13:07")["packet"]
        for opts in (
            dict(reviewer="agent1"),
            dict(reviewer="learning"),
            dict(packet="0" * 64),
            dict(complete_originals=False),
            dict(reviewed_at=clock("13:04")),
            dict(reviewed_at=clock("13:14")),
            dict(mode="local"),
        ):
            self.review(packet, **opts)
            self.assertEqual(self.row(key, "13:10")["status"], "blocked")
        self.assertFalse(self.f.records("learning", clock("13:10")))
        self.review(packet, decision="rejected", complete_originals=False)
        self.assertEqual(self.row(key, "13:12")["status"], "rejected")
        self.review(packet)
        self.assertEqual(self.row(key, "13:13")["status"], "rejected")

    def test_paper_has_no_business_vote_and_can_reach_learning(self):
        key = self.send("learning")
        self.material()
        self.review(self.row(key, "13:06")["packet"])
        self.assertEqual(self.row(key, "13:12")["status"], "delivered")
        self.assertFalse(self.f.records("learning", clock("13:11")))
        cards = learn.propose(
            settings=SETTINGS,
            previous=None,
            at=clock("13:13"),
            calendar=CAL,
            sources=self.f.records("learning", clock("13:13")),
        )
        self.assertEqual(len(cards), 1)
        self.assertEqual(len(self.f.records("news", clock("13:13"))), 2)
        self.material(0, "13:14", "changed paper")
        self.assertFalse(self.f.records("learning", clock("13:15")))
        self.assertEqual(len(self.f.records("learning", clock("13:13"))), 1)
        newer = self.row(key, "13:16")["replacement"]
        self.review(self.row(newer, "13:16")["packet"], "13:17")
        self.assertEqual(self.row(newer, "13:18")["status"], "delivered")
        self.assertEqual(len(self.f.records("learning", clock("13:19"))), 1)
        self.assertEqual(len(self.f.envelopes("learning", clock("13:19"))), 2)

    def test_independent_poll_freeze_and_second_review(self):
        key = self.send("agent3")
        self.material()
        first = self.row(key, "13:06")["packet"]
        self.review(first)
        poll = self.row(key, "13:11")["poll"]
        self.vote(poll, 1)
        self.vote(poll, 2)
        self.assertEqual(self.row(key, "13:14")["status"], "awaiting_blind_votes")
        for bad in (
            dict(judge="JUDGE2"),
            dict(isolation="SOLO1"),
            dict(kind="model"),
            dict(judge="independent_qa"),
            dict(at=clock("13:10")),
            dict(at=clock("13:36")),
        ):
            self.vote(poll, 3, **bad)
            self.assertEqual(self.row(key, "13:15")["status"], "blocked")
        self.vote(poll, 3)
        waiting = self.row(key, "13:16")
        self.assertEqual(waiting["stage"], "poll")
        self.assertNotEqual(waiting["packet"], first)
        self.assertFalse(run(self.f.records("news", clock("13:17")))["event_ledger"])
        self.review(waiting["packet"], "13:17", reviewer="judge1")
        self.assertEqual(self.row(key, "13:18")["status"], "blocked")
        self.review(waiting["packet"], "13:19")
        self.assertEqual(self.row(key, "13:20")["status"], "delivered")
        self.assertFalse(run(self.f.records("news", clock("13:19")))["event_ledger"])
        result = run(self.f.records("news", clock("13:20")))
        self.assertEqual(result["event_ledger"][0]["direction"], 0.2)
        self.assertAlmostEqual(result["event_ledger"][0]["intensity"], 0.4)
        self.assertNotIn("judge1", canonical(result).decode())

    def test_new_edition_invalidates_old_pending_packet(self):
        key = self.send("agent1")
        self.material()
        self.material(1)
        packet = self.row(key, "13:06")["packet"]
        self.review(packet)
        self.material(1, "13:09", "replacement")
        state = self.row(key, "13:10")
        self.assertNotEqual(state["packet"], packet)
        self.assertEqual(state["status"], "awaiting_review")
        self.assertFalse(run(self.f.records("news", clock("13:10")))["trends"])

    def test_dated_update_enters_new_review_and_preserves_original_publication(self):
        url = "https://other.example.org/fiction0"
        published = clock("13:01", "2026-12-23")
        modified = clock("13:12")

        def article(at, when, n):
            schema = {
                "@context": "https://schema.org",
                "@type": "NewsArticle",
                "url": url,
                "datePublished": published,
                "dateModified": when,
            }
            raw = (
                f'<html><head><link rel="canonical" href="{url}">'
                f'<meta property="og:url" content="{url}"><meta property="article:published_time" content="{published}">'
                f'<meta property="article:modified_time" content="{when}">'
                f'<script type="application/ld+json">{canonical(schema).decode()}</script></head>'
                f"<body><article>Inventory {when[:10]} now {n} units.</article></body></html>"
            ).encode()
            return brief_material.acquire(
                self.b, self.articles[0], clock=lambda: clock(at), path=write(self.root / "item", raw)
            )

        def propose(at, day, n):
            b = report("agent3")
            b["event"] = []
            b["readings"][0]["facts"] = [f"Inventory {day} now {n} units"]
            b["indicator"] = [
                dict(
                    sources=[0],
                    symbol="UNIT",
                    metric="inventory",
                    value=n,
                    unit="units",
                    observed_on=day,
                    category="test",
                    scope="security",
                    purpose="measurement",
                    period=None,
                    sector=None,
                    subsector=None,
                    metric_type=None,
                )
            ]
            return self.send("agent3", b, at)

        original = article("13:05", published, 19)
        before = propose("13:06", published[:10], 19)
        self.review(self.row(before, "13:07")["packet"])
        self.assertEqual(self.row(before, "13:09")["status"], "delivered")
        with self.assertRaisesRegex(ValueError, "SOURCE_MODIFICATION"):
            article("13:10", modified, 3)
        latest = article("13:15", modified, 3)
        self.assertNotEqual(latest["edition"], original["edition"])
        current = propose("13:16", modified[:10], 3)
        pending = self.row(current, "13:17")
        self.assertEqual(pending["status"], "awaiting_review")
        self.assertEqual(
            (pending["support"][0]["published"], pending["support"][0]["updated"]), (published, modified)
        )
        self.assertFalse(any(x["usable"] for x in run(self.f.records("news", clock("13:17")))["news"]))
        self.review(pending["packet"], "13:18")
        self.assertEqual(self.row(current, "13:19")["status"], "delivered")
        rec = run(self.f.records("news", clock("13:20")))
        (entry,) = (x for x in rec["news"] if x["usable"])
        self.assertEqual(
            (entry["published_at"], entry["updated_at"], entry["body_seen_at"], entry["revision"]),
            (published, modified, clock("13:15"), 2),
        )
        self.assertEqual(entry["facts"], ["Inventory 2026-12-24 now 3 units"])
        self.assertNotIn("INDICATOR_INVALID", rec["gaps"])

    def test_visible_html_and_publication_instant_define_the_edition(self):
        key = self.send("agent1")
        self.material()
        first = self.material(1)
        packet = self.row(key, "13:06")["packet"]

        def snapshot(t, html, stamp=clock("13:01")):
            path = write(self.root / "refresh", html.encode())
            return brief_material.acquire(
                self.b, self.articles[1], clock=lambda: clock(t), path=path, published_at=stamp
            )

        head = snapshot(
            "13:07", "<html><head><script>count=1</script></head><body>synthetic 1</body></html>"
        )
        self.assertNotEqual(first["version_ref"], head["version_ref"])
        self.assertEqual(first["edition"], head["edition"])
        shown = self.row(key, "13:07")
        self.assertEqual(shown["packet"], packet)
        self.assertEqual(shown["support"][1]["edition"], first["version_ref"])
        self.review(packet)
        self.assertEqual(self.row(key, "13:09")["status"], "delivered")
        bare = "<html>\n<body>synthetic 1</body>\n</html>"
        extra = snapshot("13:10", bare)
        same = snapshot("13:11", bare, "2026-12-24T18:01:00+00:00")
        self.assertEqual(extra["edition"], first["edition"])
        self.assertEqual(same["edition"], first["edition"])
        self.assertEqual(same, extra)
        self.assertEqual(self.row(key, "13:12")["status"], "delivered")
        self.assertEqual(len(run(self.f.records("news", clock("13:12")))["trends"]), 1)
        earlier = snapshot("13:13", bare, clock("13:00"))
        self.assertNotEqual(earlier["edition"], first["edition"])
        self.assertEqual(self.row(key, "13:14")["status"], "superseded")
        self.assertFalse(run(self.f.records("news", clock("13:14")))["trends"])

    def test_reordered_cells_revoke_approval_even_if_text_follows_same_sequence(self):
        key = self.send("agent1")
        self.material()

        def table(at, first, second):
            return self.material(
                1,
                at,
                "<table><tr><th>Q1</th><th>Q2</th></tr>"
                f"<tr><td>{first}</td><td>{second}</td></tr></table>",
            )

        original = table("13:05", "10", "")
        packet = self.row(key, "13:06")["packet"]
        self.review(packet)
        self.assertEqual(self.row(key, "13:09")["status"], "delivered")
        self.assertEqual(table("13:10", "1<b>0</b>", "")["edition"], original["edition"])
        self.assertEqual(self.row(key, "13:11")["status"], "delivered")
        self.assertNotEqual(table("13:12", "", "10")["edition"], original["edition"])
        self.assertEqual(self.row(key, "13:13")["status"], "superseded")
        self.assertFalse(run(self.f.records("news", clock("13:13")))["trends"])

    def test_preformatted_column_move_reopens_review(self):
        key = self.send("agent1")
        self.material()
        before = self.material(1, "13:05", "<pre>Q1       Q2\n0.61</pre>")
        packet = self.row(key, "13:06")["packet"]
        self.review(packet)
        self.assertEqual(self.row(key, "13:09")["status"], "delivered")
        after = self.material(1, "13:10", "<pre>Q1       Q2\n         0.61</pre>")
        self.assertNotEqual(before["edition"], after["edition"])
        self.assertEqual(self.row(key, "13:11")["status"], "superseded")
        self.assertFalse(run(self.f.records("news", clock("13:11")))["trends"])

    def test_authorized_direct_origin_does_not_extend_to_all_event_sources(self):
        doc = report("agent3")
        doc["readings"] = readings(2)
        doc["readings"][0]["credibility"] = "media"
        doc["readings"][1]["symbols"] = ["WRONG"]
        doc["event"][0]["sources"] = [0, 1]
        key = self.send("agent3", doc)
        self.material()
        self.material(1)
        row = self.row(key, "13:06")
        self.assertEqual(row["reason"], "NO_EVENT_LINK", row)
        self.assertNotIn("packet", row)

    def test_reversion_is_an_edition_and_closes_earlier_pending_work(self):
        key = self.send("agent1")
        self.material()
        first = self.material(1)
        packet = self.row(key, "13:06")["packet"]
        self.review(packet)
        other = self.material(1, "13:09", "revised")
        third = self.material(1, "13:10")
        self.assertNotEqual(first["edition"], third["edition"])
        self.assertEqual(first["body_sha256"], third["body_sha256"])
        self.assertEqual(third["prior"], other["id"])
        self.assertEqual(self.material(1, "13:11"), third)
        updated = self.row(key, "13:11")
        self.assertNotEqual(updated.get("packet"), packet)
        self.assertEqual(updated["status"], "awaiting_review")
        self.assertFalse(run(self.f.records("news", clock("13:11")))["trends"])

    def test_same_url_under_another_lead_cannot_release_stale_packet(self):
        key = self.send("agent1")
        self.material()
        self.material(1)
        packet = self.row(key, "13:06")["packet"]
        self.review(packet)
        lead = _lead(
            "unit1",
            "corrected",
            "https://example.org/fiction1",
            "Issuer IR",
            clock("13:01"),
            clock("13:07"),
        )
        self.f.put(dict(kind="news", fixture=True, record=lead, available_at=clock("13:08")))
        self.articles[1] = ref(lead)
        self.material(1, "13:09", "correction")
        self.assertEqual(self.row(key, "13:10")["reason"], "SOURCE_SUPERSEDED")
        self.assertFalse(run(self.f.records("news", clock("13:10")))["trends"])

    def test_delivered_research_reopens_on_new_edition_and_has_no_gap_leak(self):
        key = self.send("agent1")
        self.material()
        self.material(1)
        packet = self.row(key, "13:06")["packet"]
        self.review(packet)
        self.assertEqual(self.row(key, "13:09")["status"], "delivered")
        self.material(1, "13:10", "replacement")
        self.assertTrue(run(self.f.records("news", clock("13:09")))["trends"])
        self.assertFalse(run(self.f.records("news", clock("13:10")))["trends"])
        new = self.send("agent1", when="13:11")
        self.assertNotEqual(key, new)
        self.assertEqual(self.row(key, "13:12")["status"], "superseded")
        state = self.row(new, "13:12")
        self.assertEqual(state["status"], "awaiting_review", state)
        self.assertNotEqual(packet, state["packet"])
        current = briefs.queue(self.b, clock("13:12"), show_readings=True)["rows"][0]
        self.assertEqual(current["draft"], new)
        self.assertNotIn("reading", current["support"][0])
        self.assertTrue(current["support"][1]["reading"]["inherited"])
        self.review(state["packet"], "13:13")
        result = self.row(new, "13:14")
        self.assertEqual(result["status"], "delivered", result)
        visible = run(self.f.records("news", clock("13:14")))
        self.assertEqual(len(visible["trends"]), 1)
        self.assertEqual(new, self.send("agent1", when="13:15"))
        self.assertFalse(run(self.f.records("news", clock("13:11")))["trends"])

    def test_publisher_equivalence_does_not_manufacture_independent_sources(self):
        from trading_system.runtime.source_rules import count_origins

        doc = article(publisher="Reuters", source_url="https://www.reuters.com/study")

        def other(**changes):
            return dict(
                article(publisher="other", body_sha256=ref("other"), source_url="https://example.org/2"),
                **changes,
            )

        for title in ("reuters", "REUTERS ", "ＲＥＵＴＥＲＳ", "R e u t e r s", "Reu\u200bters", "Reuters News"):
            self.assertEqual(count_origins([doc, other(publisher=title)]), 1, title)
        self.assertEqual(count_origins([doc, other(source_url="https://reuters.com/another")]), 1)
        self.assertEqual(count_origins([doc, other(body_sha256=doc["body_sha256"])]), 1)
        self.assertEqual(count_origins([doc, other()]), 2)
        lead = _lead(
            "ＵＮＩＴ０", "another", "https://example.org/second", "Issuer IR", clock("13:01"), clock("13:02")
        )
        self.f.put(dict(kind="news", fixture=True, record=lead, available_at=clock("13:03")))
        self.articles[1] = ref(lead)
        key = self.send("agent1")
        self.material()
        self.material(1)
        self.assertEqual(self.row(key, "13:06")["reason"], "TREND_CROSSCHECK")

    def test_related_clock_blocks_handoff_until_source_proves_its_own_instant(self):
        key = self.send("agent1")
        self.material(1)
        other = '<aside><article><meta property="article:published_time" content="2026-12-24T18:01:00Z"></article></aside>'

        def receipt(head, t):
            raw = f"<html><head>{head}</head><body>original{other}</body></html>".encode()
            path = write(self.root / ("source" + t), raw)
            return brief_material.acquire(self.b, self.articles[0], path=path, clock=lambda: clock(t))

        self.assertIsNone(receipt("", "13:05")["published_at"])
        self.assertEqual(self.row(key, "13:06")["reason"], "BRIEF_PUBLICATION")
        stamp = "2026-12-24T10:01:00-08:00"
        doc = receipt(f'<meta property="article:published_time" content="{stamp}">', "13:07")
        self.assertEqual(doc["source_timestamps"], [stamp])
        self.assertEqual(instant(doc["published_at"]), instant(clock("13:01")))
        ready = self.row(key, "13:08")
        self.assertEqual(ready["status"], "awaiting_review")
        self.assertEqual(ready["support"][0]["edition"], doc["version_ref"])
        self.assertIsNone(self.b.read("research_delivery", key))
        self.b.verify()

    def test_repaired_domains_match_every_reported_clock_in_the_correct_edition(self):
        baseline = report("agent1")
        for row in baseline["readings"]:
            row["domains"] = ["example.org"]
        refs = []
        for i, when in enumerate((clock("13:01"), "2026-12-24T18:01:00Z", clock("13:03"), "bad")):
            notes = [dict(finding="finding"), dict(finding="other", date=when)]

            def post():
                sent = briefs.dispatch(
                    self.b,
                    "agent1",
                    clock("13:04"),
                    baseline,
                    self.articles,
                    notes,
                    origin="request-" + str(i),
                    symbol="UNIT",
                )
                refs.extend(sent["drafts"])

            self.b.once("research/original/" + str(i), clock("13:04"), post)
        self.material()
        self.material(1)
        for prev in refs:
            self.assertEqual(self.row(prev, "13:06")["reason"], "SUBJECT_MISMATCH")
        current = self.send("agent1", when="13:07")
        self.row(current, "13:08")
        selected = briefs.queue(self.b, clock("13:08"), show_readings=True)["rows"][0]
        self.assertCountEqual(selected["earlier_topics"], refs[:2])
        self.material(1, "13:09", "correction")
        self.row(current, "13:10")
        later = briefs.queue(self.b, clock("13:10"), show_readings=True)["rows"][0]
        self.assertNotIn("earlier_topics", later)
        self.assertTrue(later["support"][1]["reading"]["inherited"])

    def test_blocked_draft_can_complete_its_references_but_not_replace_them(self):
        bad = report("agent1")
        for item in bad["readings"]:
            item["domains"] = ["example.org"]
        orig = self.send("agent1", bad)
        self.material()
        self.assertEqual(self.row(orig, "13:06")["reason"], "SUBJECT_MISMATCH")
        self.material(1, "13:07")
        self.assertEqual(self.row(orig, "13:07")["at"], clock("13:06"))
        fixed = self.send("agent1", when="13:08")
        self.row(fixed, "13:09")
        self.assertEqual(
            briefs.queue(self.b, clock("13:09"), show_readings=True)["rows"][0]["earlier_topics"], [orig]
        )
        self.material(1, "13:10", "changed")
        self.row(fixed, "13:11")
        self.assertNotIn(
            "earlier_topics", briefs.queue(self.b, clock("13:11"), show_readings=True)["rows"][0]
        )

    def test_same_clock_replacement_after_rejection_cannot_replace_first_edition(self):
        bad = report("agent1")
        bad["readings"][0]["domains"] = ["example.org"]
        orig = self.send("agent1", bad)
        self.material()
        self.material(1)
        self.assertEqual(self.row(orig, "13:06")["reason"], "SUBJECT_MISMATCH")
        self.material(1, "13:06", "amended")
        fixed = self.send("agent1", when="13:08")
        self.row(fixed, "13:09")
        v = briefs.queue(self.b, clock("13:09"), show_readings=True)["rows"][0]
        self.assertNotIn("earlier_topics", v)

    def test_only_changed_editions_offer_fresh_summaries_after_a_decision(self):
        key = self.send("agent1")
        self.material()
        self.material(1)
        packet = self.row(key, "13:07")["packet"]
        self.review(packet, decision="rejected", complete_originals=False)
        self.assertEqual(self.row(key, "13:12")["status"], "rejected")
        new = self.material(1, "13:13", "amended report")
        jobs = report("agent1")
        change = dict(speaker="Other issuer", opinion="Revised assessment")
        jobs["readings"][1].update(facts=["Revised results"], opinions=[change])
        jobs["trend"][0]["logic"] = "New proposal"
        updated = self.send("agent1", jobs, "13:14")
        self.assertEqual(self.row(updated, "13:15")["status"], "awaiting_review")
        rows = briefs.queue(self.b, clock("13:15"), limit=2, show_readings=True)["rows"]
        self.assertEqual(len(rows), 2)
        current = next(row for row in rows if row["draft"] == updated)
        prior = next(row for row in rows if row["draft"] != updated)
        self.assertTrue(prior["support"][1]["reading"]["inherited"])
        self.assertEqual(prior["support"][1]["reading"]["facts"], ["fact"])
        self.assertNotEqual(prior["packet"], current["packet"])
        self.assertNotIn("reading", current["support"][0])
        revised = current["support"][1]
        self.assertEqual(revised["edition"], new["version_ref"])
        self.assertEqual(revised["reading"]["facts"], ["Revised results"])
        self.assertEqual(revised["reading"]["opinions"], [change])
        self.assertFalse(revised["reading"]["inherited"])
        self.assertFalse(run(self.f.records("news", clock("13:15")))["trends"])
        self.assertEqual(
            briefs.queue(self.b, clock("13:12"), show_readings=True)["rows"][0]["status"], "rejected"
        )

    def test_industry_proposal_keeps_initial_rejection_and_corrected_source_times(self):
        jobs = dict(
            readings=readings(2),
            trend=[],
            indicator=[
                dict(
                    sources=[0, 1],
                    purpose="measurement",
                    scope="category",
                    sector="test",
                    subsector="parts",
                    period="week",
                    metric_type="demand",
                    category="test",
                    symbol="*",
                    metric="orders",
                    unit="units",
                    observed_on="2026-12-21",
                    value=120,
                )
            ],
        )
        for i, v in enumerate(jobs["readings"]):
            v["domains"] = ["example.org"]
            v["symbols"] = []
        original = self.send("agent1", jobs)
        pending = briefs.queue(self.b, clock("13:04"))["rows"][0]
        self.assertEqual(pending["status"], "pending")
        self.assertNotIn("value", pending["measurement"])
        waiting = self.row(original, "13:04")
        self.assertEqual(waiting["status"], "awaiting_source")
        self.assertNotIn("value", waiting["measurement"])
        a = self.material()
        b = self.material(1)
        rejected = self.row(original, "13:06")
        self.assertEqual(rejected["reason"], "SUBJECT_MISMATCH")
        self.assertNotIn("packet", rejected)
        self.assertTrue(all(x["host_in_topics"] for x in rejected["support"]))
        self.assertNotIn("value", rejected["measurement"])
        self.assertEqual(self.b.read("research_draft", original)["proposal"]["value"], 120)
        jobs["readings"][0]["domains"] = ["test"]
        partial = self.send("agent1", jobs, "13:07")
        self.assertEqual(self.row(partial, "13:08")["status"], "blocked")
        jobs["readings"][1]["domains"] = ["other"]
        wrong = self.send("agent1", jobs, "13:09")
        self.assertEqual(self.row(wrong, "13:10")["reason"], "SUBJECT_MISMATCH")
        jobs["readings"][1]["domains"] = ["test"]
        key = self.send("agent1", jobs, "13:11")
        item = self.row(key, "13:12")
        self.assertEqual(item["status"], "awaiting_review")
        self.assertNotEqual(original, key)
        self.assertEqual(self.send("agent1", jobs, "13:13"), key)
        self.assertEqual(self.row(original, "13:14"), rejected)
        for detail, file in zip(item["support"], [a, b]):
            self.assertEqual(detail["received"], file["at"])
            self.assertEqual(detail["published"], file["published_at"])
            self.assertEqual(detail["edition"], file["version_ref"])
            self.assertFalse(detail["host_in_topics"])
        shown = briefs.queue(self.b, clock("13:12"), show_readings=True)["rows"]
        self.assertEqual(shown[0]["earlier_topics"], [original, partial][::-1])
        self.assertTrue(all(not src.get("reading") for row in shown[1:] for src in row["support"]))
        self.assertEqual(item["measurement"]["value"], 120)
        self.assertFalse(self.b.read("research_delivery", key))
        before = briefs.queue(self.b, clock("13:04"))
        self.assertEqual(len(before["rows"]), 1)
        self.assertNotIn("edition", before["rows"][0]["support"][0])
        self.material(0, "13:15", body="corrected")
        stale = next(x for x in briefs.queue(self.b, clock("13:16"))["rows"] if x["draft"] == key)
        self.assertEqual(stale["reason"], "DRAFT_SOURCE_CHANGED")
        self.assertNotIn("packet", stale)
        self.assertNotIn("measurement", stale)
        changed = briefs.queue(self.b, clock("13:16"), show_readings=True)["rows"][0]
        self.assertNotIn("earlier_topics", changed)
        self.assertNotIn("support", changed)
        self.assertNotEqual(self.row(key, "13:17")["packet"], item["packet"])
        self.b.verify()

    def test_measurements_can_establish_category_only_trends_with_two_originals(self):
        self.material()
        self.material(1)
        for i, day in enumerate(("2026-12-11", "2026-12-17", "2026-12-23")):
            jobs = dict(
                readings=readings(2),
                trend=[],
                indicator=[
                    dict(
                        sources=[0, 1],
                        purpose="measurement",
                        scope="category",
                        sector="test",
                        subsector="equipment",
                        period="week",
                        metric_type="demand",
                        category="test",
                        symbol="*",
                        metric="orders",
                        unit="units",
                        observed_on=day,
                        value=i + 10,
                    )
                ],
            )
            for row in jobs["readings"]:
                row["symbols"] = []
            t = 6 + 4 * i
            key = self.send("agent1", jobs, f"13:{t:02}")
            waiting = self.row(key, f"13:{t+1:02}")
            self.assertEqual(waiting["status"], "awaiting_review", waiting)
            self.review(waiting["packet"], f"13:{t+2:02}")
            receipt = self.row(key, f"13:{t+3:02}")
            self.assertEqual(receipt["status"], "delivered", receipt)
        trends = run(self.f.records("news", clock("13:20")))["trends"]
        self.assertEqual(len(trends), 1)
        self.assertEqual(trends[0]["scope"], "*")
        self.assertEqual(trends[0]["observations"], 3)
        self.assertAlmostEqual(trends[0]["probability"], 0.75)

    def test_poll_is_frozen_to_a_single_original(self):
        key = self.send("agent3")
        self.material()
        self.review(self.row(key, "13:06")["packet"])
        first = self.row(key, "13:11")["poll"]
        for i in (1, 2, 3):
            self.vote(first, i)
        self.material(0, "13:14", "replacement")
        new = self.row(key, "13:15")["replacement"]
        state = self.row(new, "13:15")
        self.assertEqual(state["stage"], "editorial")
        self.review(state["packet"], "13:16")
        state = self.row(new, "13:17")
        self.assertNotEqual(first, state["poll"])
        self.assertEqual(state["status"], "awaiting_blind_votes")

    def test_schema_and_reference_isolation(self):
        data = report("agent3")
        data["event"][0]["ballots"] = [{}]
        with self.assertRaisesRegex(ValueError, "BRIEF_SCHEMA"):
            self.send("agent3", data)
        job = report("agent2")
        job["company"][0]["status_source"] = -1
        with self.assertRaisesRegex(ValueError, "BRIEF_REFERENCE"):
            self.send("agent2", job)
        with self.assertRaisesRegex(ValueError, "MATERIAL_MODE"):
            brief_material.acquire(
                type("Example", (), dict(mode="replay"))(), "x", clock=lambda: clock("13:00")
            )
        self.assertFalse(briefs.queue(self.b, clock("23:00"))["rows"])

    def test_four_typed_subscription_routes_and_corrupt_response_ledger(self):
        from jsonschema import Draft202012Validator
        from trading_system.runtime import desk

        b = Book(self.root / "isolated", "local")
        self.addCleanup(b.close)
        b.select(clock("13:00"), **SETTINGS)
        result = []

        def invoke(prompt, entry, stop, *, launch=None):
            from contextlib import nullcontext

            with (launch or nullcontext)():
                return provider(entry)

        def provider(entry):
            role = entry["role"]
            items = [
                dict(
                    title="sample" + str(n),
                    publisher="unit" + str(n),
                    url="https://example.org/" + str(n),
                    date=clock("13:01"),
                    finding="example",
                    limitation="fixture",
                )
                for n in range(2)
            ]
            data = dict(overview="sample", items=items, gaps=[], research=report(role))
            Draft202012Validator(brief_schema.output_schema(role, subscription.SCHEMA)).validate(data)
            messages = [
                dict(type="item.completed", item=dict(type="web_search")),
                dict(
                    type="item.completed", item=dict(type="agent_message", text=canonical(data).decode())
                ),
                dict(
                    type="turn.completed",
                    usage=dict(input_tokens=10, output_tokens=7, cached_input_tokens=1),
                ),
            ]
            return subscription._response(b"\n".join(map(canonical, messages)), entry)

        state = dict(
            due=True,
            proposal="batch",
            choice="choice",
            needed=["UNIT"],
            direction_refs={"UNIT": ["trend"]},
            selected=[dict(ref="trend", category="test", article_refs=[])],
            roster="freeze",
            members=["UNIT"],
        )
        with patch.object(briefs, "clearance", return_value=state), patch.object(
            subscription, "preflight"
        ), patch.object(
            subscription, "_invoke", side_effect=invoke
        ), patch.object(subscription, "_now", return_value=clock("21:30")):
            for role in subscription.ROLES:
                result.append(subscription.run(b, SETTINGS, role))
        self.assertEqual(len(result), 4)
        self.assertTrue(all(x["tokens"]["total"] == 17 for x in result))
        self.assertEqual(len(b.history("usage", clock("21:31"), 10)), 4)
        board = desk.project(b, at=clock("21:31"))
        self.assertEqual(board["briefs"]["counts"], {"awaiting_source": 4})
        self.assertFalse(Feed(b).records("learning", clock("21:31")))
        self.assertEqual(len(run(Feed(b).records("news", clock("21:31")))["news"]), 6)
        self.assertTrue(b.verify()["messages"])

    def test_apple_and_web_two_distinct_origins_expired_rights_block_release(self):
        from test_apple_material import make_material

        folder = self.root / "owner"
        lead = make_material(folder, at=clock("13:05"), reader=True)
        self.f.put(dict(kind="news", record=lead, fixture=True, available_at=clock("13:05")))
        self.articles[0] = ref(lead)
        proof = brief_material.acquire(self.b, ref(lead), path=folder, clock=lambda: clock("13:06"))
        self.assertEqual(proof["format"], "apple")
        self.material(1)
        body = report("agent1")
        body["readings"][0]["credibility"] = "media"
        key = self.send("agent1", body, "13:07")
        row = self.row(key, "13:08")
        self.assertEqual(row["status"], "awaiting_review", row)
        self.review(row["packet"], "13:09")
        expired = briefs.advance(self.b, clock("13:11", "2026-12-25"))["rows"][0]
        self.assertEqual(expired["reason"], "APPLE_MATERIAL_EXPIRED")
        self.assertFalse(self.b.read("research_delivery", key))

    def test_public_material_rejects_opaque_files_mismatched_locations_and_future_observations(self):
        key = self.articles[0]
        for data in (
            b"%PDF-1.3 missing trailer",
            b"<html><body>x",
            b'<link rel="canonical" href="https://example.org/wrong"/><body>y</body>',
            b"<body><script>x</script></body>",
        ):
            path = write(self.root / "input", data)
            with self.assertRaises(ValueError):
                brief_material.acquire(self.b, key, path=path, clock=lambda: clock("13:07"))
        with self.assertRaisesRegex(ValueError, "SOURCE_FUTURE"):
            brief_material.acquire(
                self.b, key, path=write(self.root / "input", b"x", "13:10"), clock=lambda: clock("13:07")
            )
        with self.assertRaisesRegex(ValueError, "OFFLINE_ONLY"):
            brief_material.acquire(self.b, key, download=True, clock=lambda: clock("13:07"))
        self.assertFalse(self.b.latest("research_material", clock("13:20")))

    def test_standalone_reading_can_be_reviewed_but_does_not_manufacture_a_signal(self):
        self.material()
        key = self.send("agent1", dict(readings=readings(1), trend=[], indicator=[]))
        state = self.row(key, "13:06")
        self.assertEqual(state["kind"], "article")
        self.review(state["packet"])
        self.assertEqual(self.row(key, "13:09")["status"], "delivered")
        a = run(self.f.records("news", clock("13:10")))
        self.assertEqual(len([r for r in a["news"] if r["usable"]]), 1)
        self.assertFalse(a["event_ledger"] or a["trends"])

    def test_consensus_must_precede_publication_and_match_unit(self):
        self.material()
        self.material(1)
        indicator = dict(
            sources=[0, 1],
            purpose="consensus",
            scope="security",
            sector=None,
            subsector=None,
            period=None,
            metric_type=None,
            category="test",
            symbol="UNIT",
            metric="test EPS",
            unit="USD",
            observed_on="2026-12-24",
            value=0.55,
        )
        key = self.send("agent1", dict(readings=readings(2), trend=[], indicator=[indicator]))
        self.review(self.row(key, "13:06")["packet"])
        self.assertEqual(self.row(key, "13:12")["status"], "delivered")

        ids = []

        def make_report(seed, unit, minute, body=None):
            lead = _lead(
                "unit",
                "sample" + seed,
                "https://example.org/item" + seed,
                "Issuer IR",
                clock("13:13"),
                clock("13:15"),
            )
            k = ref(lead)
            self.f.put(dict(kind="news", record=lead, available_at=clock("13:15"), fixture=True))
            self.articles[0] = k
            path = write(self.root / seed, f"<body>{body or seed}</body>".encode())
            brief_material.acquire(
                self.b, k, path=path, published_at=clock(minute), clock=lambda: clock("13:16")
            )
            doc = report("agent3")
            doc["event"][0]["expectation"] = dict(
                expected_metric="test EPS", unit=unit, observed_on="2026-12-24", actual="0.61"
            )
            sid = self.send("agent3", doc, "13:17")
            ids.append(sid)
            item = self.row(sid, "13:18")["packet"]
            return decode((self.b.root / "research-packets" / (item + ".json")).read_bytes())["job"]

        for k, u, t in [("late", "USD", "13:11"), ("equal", "USD", "13:12"), ("units", "EUR", "13:14")]:
            self.assertEqual(make_report(k, u, t)["surprise"], "no_baseline")
        # Only the second supporting article is reprinted under a new publisher and URL.
        copy = make_report("copy", "USD", "13:13", body="synthetic 1")
        self.assertEqual(copy["surprise"], "no_baseline")
        self.assertEqual(copy["expectation_gap"], "CONSENSUS_REPRINT")
        self.assertNotIn("comparison", copy)
        self.assertNotIn("consensus_ref", copy)
        compatible = make_report("early", "USD", "13:13")
        self.assertEqual(compatible["surprise"], "above")
        self.assertEqual(compatible["comparison"]["expected"], 0.55)
        self.assertNotIn(compatible["consensus_ref"], compatible["article_refs"])
        sid = ids[-1]
        self.review(self.row(sid, "13:19")["packet"], "13:20")
        poll = self.row(sid, "13:21")["poll"]
        for i in (1, 2, 3):
            self.vote(poll, i, at=clock("13:22"))
        package = self.row(sid, "13:23")["packet"]
        self.review(package, "13:24")
        delivered = self.row(sid, "13:25")
        self.assertEqual(delivered["status"], "delivered", delivered)
        result = run(self.f.records("news", clock("13:26")))
        event = result["event_ledger"][0]
        self.assertEqual(event["surprise"], "above")
        self.assertEqual(event["first_published_at"], clock("13:13"))
        self.assertEqual(event["first_known_at"], clock("13:16"))
        self.assertEqual(event["available_at"], clock("13:25"))

    def _withdraw_proof(self, delivered):
        self.material()
        self.material(1)
        entries = dict(
            readings=readings(2),
            trend=[],
            indicator=[
                dict(
                    sources=[0, 1],
                    purpose="consensus",
                    scope="security",
                    sector=None,
                    subsector=None,
                    period=None,
                    metric_type=None,
                    category="test",
                    symbol="UNIT",
                    metric="EPS",
                    unit="USD",
                    observed_on="2026-12-24",
                    value=0.55,
                )
            ],
        )
        base = self.send("agent1", entries)
        self.review(self.row(base, "13:06")["packet"])
        self.assertEqual(self.row(base, "13:12")["status"], "delivered")
        lead = _lead(
            "issuer",
            "earnings day",
            "https://example.org/report",
            "Issuer IR",
            clock("13:13"),
            clock("13:15"),
        )
        self.f.put(dict(kind="news", record=lead, available_at=clock("13:15"), fixture=True))
        self.articles[0] = ref(lead)
        path = write(self.root / "report", b"<body>test filing</body>")
        brief_material.acquire(
            self.b, self.articles[0], path=path, published_at=clock("13:13"), clock=lambda: clock("13:16")
        )
        doc = report("agent3")
        doc["event"][0]["expectation"] = dict(
            expected_metric="EPS", unit="USD", observed_on="2026-12-24", actual="0.61"
        )
        sid = self.send("agent3", doc, "13:17")
        initial = self.row(sid, "13:18")["packet"]
        frozen = decode((self.b.root / "research-packets" / (initial + ".json")).read_bytes())
        self.assertEqual(len(frozen["consensus_inputs"]["articles"]), 2)
        self.assertEqual(frozen["job"]["surprise"], "above")
        self.review(initial, "13:19")
        poll = self.row(sid, "13:20")["poll"]
        previous = None
        if delivered:
            for i in (1, 2, 3):
                self.vote(poll, i, at=clock("13:21"))
            self.review(self.row(sid, "13:22")["packet"], "13:23")
            self.assertEqual(self.row(sid, "13:24")["status"], "delivered")
            previous = run(self.f.records("news", clock("13:24")), at=clock("13:24"))
            self.assertEqual(previous["event_ledger"][0]["surprise"], "above")
        # Only the second consensus article changes. The primary and the event have identical bytes.
        self.material(1, "13:25", "corrected forecast")
        new = self.send("agent3", doc, "13:26")
        self.assertNotEqual(sid, new)
        self.assertEqual(self.row(sid, "13:26")["replacement"], new)
        self.assertEqual(self.row(base, "13:26")["status"], "superseded")
        packet = self.row(new, "13:27")
        self.assertEqual(packet["stage"], "editorial")
        proposed = decode((self.b.root / "research-packets" / (packet["packet"] + ".json")).read_bytes())
        self.assertEqual(proposed["job"]["surprise"], "no_baseline")
        self.assertNotIn("consensus_inputs", proposed)
        interim = run(self.f.records("news", clock("13:27")), at=clock("13:27"), previous=previous)
        self.assertFalse(interim["events"])
        if delivered:
            self.assertEqual(
                interim["event_ledger"][0]["version"], previous["event_ledger"][0]["version"]
            )
            self.assertIn("superseded", interim["event_ledger"][0]["exclusions"])
            self.assertNotIn("EVENT_INPUT_REMOVED", interim["gaps"])
            self.assertNotIn("EVENT_BASELINE_NOT_VERIFIED", interim["gaps"])
        self.review(packet["packet"], "13:28")
        replacement = self.row(new, "13:29")
        self.assertEqual(replacement["status"], "awaiting_blind_votes")
        self.assertNotEqual(poll, replacement["poll"])
        for i in (1, 2, 3):
            self.vote(replacement["poll"], i, at=clock("13:30"), intensity=0.74)
        self.review(self.row(new, "13:31")["packet"], "13:32")
        self.assertEqual(self.row(new, "13:33")["status"], "delivered")
        current = run(self.f.records("news", clock("13:34")), at=clock("13:34"), previous=interim)
        self.assertEqual(len(current["event_ledger"]), 1, current["gaps"])
        result = current["event_ledger"][0]
        self.assertEqual(result["surprise"], "no_baseline")
        self.assertEqual(result["intensity"], 0.74)
        self.assertEqual(result["revision"], 2 if delivered else 1)
        self.assertNotIn("superseded", result["exclusions"])
        if delivered:
            self.assertEqual(result["prior_revision_ref"], previous["event_ledger"][0]["version"])
            old = run(self.f.records("news", clock("13:24")), at=clock("13:24"))
            self.assertEqual(previous["version"], old["version"])

    def test_consensus_edition_invalidates_a_frozen_poll(self):
        self._withdraw_proof(False)

    def test_consensus_edition_invalidates_a_delivered_event_without_rewriting_history(self):
        self._withdraw_proof(True)

    def test_related_is_watch_only_and_cannot_revise_core_scores(self):
        self.material()
        self.material(1)
        body = report("agent3")
        entity = report("agent2")["company"][0]
        body.update(
            readings=readings(2),
            event=[],
            related=[
                dict(
                    entity, symbol="EXTRA", link="supply_chain", transmission="supply", related_to="UNIT"
                )
            ],
        )
        for r in body["readings"]:
            r["symbols"].append("EXTRA")
        watch = self.send("agent3", body)
        self.review(self.row(watch, "13:06")["packet"])
        self.assertEqual(self.row(watch, "13:09")["status"], "delivered")
        related = next(
            x for x in run(self.f.records("news", clock("13:09")))["companies"] if x["symbol"] == "EXTRA"
        )
        self.assertTrue(related["start"])
        self.assertIsNone(related["rank"])
        body["related"][0].update(symbol="OTHERA")
        wrong = self.send("agent3", body, when="13:10")
        self.assertEqual(self.row(wrong, "13:11")["reason"], "RELATED_SCOPE")

    def test_opt_in_auto_original_obeys_clocks_hosts_and_keeps_approval_separate(self):
        from trading_system.runtime import research_sources

        b = Book(self.root / "isolated", "local")
        self.addCleanup(b.close)
        b.select(clock("13:00"), **SETTINGS)
        approved = "https://example.org/item"
        write(
            self.root / "sources.json",
            dict(
                ciks=[],
                issuers=[
                    dict(publisher="issuer", url="https://example.org/news", approved_host="example.org")
                ],
                agent="No contact transmitted",
            ),
        )
        refs = []
        for url in (approved, "https://forbidden.example.org/item"):
            lead = _lead("unit", "example", url, "Issuer IR", clock("13:01"), clock("13:02"))
            Feed(b).put(dict(kind="news", record=lead, available_at=clock("13:03")))
            refs.append(ref(lead))
        p = write(
            self.root / "draft",
            dict(
                mode="local",
                symbol="UNIT",
                role="agent1",
                lead_refs=refs,
                findings=["one", "two"],
                research=report("agent1"),
            ),
        )
        briefs.submit(b, "agent1", p, clock=lambda: clock("19:00"))
        raw = b'<meta property="article:published_time" content="2026-12-24T13:01:00-05:00"><body>original</body>'
        loader = brief_material.NightIntake()
        with patch.object(research_sources, "_get", return_value=raw) as get:

            def tick(t):
                return loader.tick(b, SETTINGS, clock=lambda: clock(t))

            self.assertIsNone(tick("19:59"))
            hit = tick("20:00")
            self.assertEqual(hit["status"], "pending_review")
            get.assert_called_once_with(approved, "LocalResearch/1")
            self.assertEqual(tick("20:01")["reason"], "SOURCE_HOST_NOT_APPROVED")
            self.assertIsNone(tick("20:02"))
            self.assertIsNone(tick("23:00"))
            self.assertEqual(get.call_count, 1)
        self.assertFalse(b.latest("research_delivery", clock("23:02")))
        self.assertEqual(len(b.history("material_attempt", clock("23:03"), 10)), 2)
        self.assertFalse(b.latest("research_material", clock("20:02"))["approved"])
