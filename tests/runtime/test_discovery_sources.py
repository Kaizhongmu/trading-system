"""Synthetic discovery receipts. No search provider, subscription or desktop."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system.news_routes import APPLE
from trading_system.runtime import search_index, workspace
from trading_system.runtime.book import Book
from trading_system.runtime.discovery_sources import coverage
from trading_system.runtime.inputs import Feed
from trading_system.runtime.research_evidence import direction_start, register
from trading_system.runtime.research_sources import WEB_TOPICS, gap
from test_briefs import write
from test_research_runtime import SETTINGS, article, checked, clock
from test_search_index import reply


class Discovery(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.folder = workspace.private(self.home / "inbox")
        self.book = Book(self.home / "journal", "fixture")
        self.addCleanup(self.book.close)
        self.book.select(clock("13:00"), **SETTINGS)
        self.feed = Feed(self.book)

    def send(self, when, *parts):
        file = write(
            self.folder / (when.replace(":", "") + search_index.SUFFIX),
            dict(schema="web-search/1", engine="Web Search", replies=list(parts), fixture=True),
        )
        search_index.receive(self.feed, file, clock=lambda: clock(when))

    def test_independent_batches_late_arrival_dedup_retry_and_restart(self):
        self.book.once("note", clock("13:05"), lambda: self.book.send(
            "research_notes", "note", dict(role="agent1", at=clock("13:05"), items=[{}] * 4)))
        self.send("13:15", reply(), reply("Issuer IR"), reply("Exchange", status="empty"),
                  reply("Breaking", status="blocked", when="13:14"))
        self.send("13:16", reply("Breaking", status="failed", when="13:10"),
                  reply("Premarket", status="unreadable"))
        first = coverage(self.book, clock("13:14"), 3)
        self.assertEqual((first["agent1_notes"], first["batches"]), (1, 0))
        self.assertEqual(first["next_topics"], list(WEB_TOPICS[:4]))
        mid = coverage(self.book, clock("13:15"), 3)
        self.assertEqual(mid["next_topics"], list(WEB_TOPICS[4:]))
        data = coverage(self.book, clock("13:16"), 3)
        self.assertEqual((data["batches"], data["unique_leads"], data["reviewed"]), (2, 1, 0))
        self.assertEqual([x["leads"] for x in data["web"][:2]], [1, 1])
        self.assertEqual([x["status"] for x in data["web"][2:5]], ["empty", "blocked", "unreadable"])
        self.assertEqual(data["web"][3]["attempts"], 2)
        self.assertEqual(data["web"][3]["started_at"], clock("13:07"))
        self.assertEqual(data["next_topics"], [*WEB_TOPICS[5:], "Premarket"])
        self.assertNotIn("example.org", str(data))
        self.assertNotIn("Public question", str(data))
        reopened = Book(self.home / "journal", "fixture", readonly=True)
        try:
            self.assertEqual(coverage(reopened, clock("13:16"), 3), data)
        finally:
            reopened.close()

    def test_review_clock_distinguishes_claims_from_observed_body(self):
        original = article(APPLE, claim_type="mixed",
                           attributed_opinions=[dict(speaker="speaker", opinion="private view")])
        for record in [*checked(original, clock("13:17")), article(),
                       gap(APPLE, "Forbes", "PRIVATE_DETAIL", observed_at=clock("13:09"))]:
            self.feed.put(dict(kind="news", record=record, fixture=True, available_at=record["available_at"]))
        early = coverage(self.book, clock("13:16"), 3)
        self.assertEqual((early["reviewed"], early["web"][1]["bodies"]), (0, 1))
        self.assertEqual(len(early["apple"]), 7)
        row = early["apple"][4]
        self.assertEqual((row["status"], row["facts"], row["opinions"]), ("body", 0, 0))
        self.assertEqual(early["apple"][0]["status"], "failed")
        self.assertNotIn("PRIVATE_DETAIL", str(early))
        at = clock("13:18")
        registered = register(self.feed.records("news", at), at=at, start=direction_start(at, 3))
        late = coverage(self.book, at, 3, registered=registered)
        self.assertEqual(late, coverage(self.book, at, 3))
        row = late["apple"][4]
        self.assertEqual((row["status"], row["facts"], row["opinions"]), ("reviewed", 1, 1))
        self.assertNotIn("private view", str(late))
        with self.assertRaisesRegex(ValueError, "DISCOVERY_WINDOW"):
            coverage(self.book, clock("13:16"), 3, registered=registered)
