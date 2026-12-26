"""Isolated Web Search receipts and existing research consumers. No model, online service or trading."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import instant
from trading_system.runtime import brief_material, research_sources, search_index, workspace
from trading_system.runtime.inputs import Feed
from trading_system.runtime.book import Book
from trading_system.runtime.research_evidence import ref, register
from test_research_runtime import clock, SETTINGS
from test_briefs import write


def reply(topic="SEC", *, when="13:09", status="index", details=None):
    default = [dict(title="Sample result", url="https://example.org/news")]
    return dict(
        topic=topic,
        request=dict(
            system2_search_query=[dict(q="Public question", domains=["example.org"])],
            n_results=4,
            n_tokens=1900,
        ),
        started_at=clock("13:07"),
        observed_at=clock(when),
        status=status,
        hits=(default if details is None else details) if status == "index" else [],
    )


class Index(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.folder = workspace.private(self.home / "inbox")
        self.book = Book(self.home / "journal", "fixture")
        self.addCleanup(self.book.close)
        self.book.select(clock("13:00"), **SETTINGS)
        self.feed = Feed(self.book)

    def send(self, *replies, at="13:15", name="release", fixture=True):
        file = write(
            self.folder / (name + search_index.SUFFIX),
            dict(schema="web-search/1", engine="Web Search", replies=list(replies), fixture=fixture),
        )
        return search_index.receive(self.feed, file, clock=lambda: clock(at))

    def visible(self, at="13:20"):
        t = clock(at)
        news, active, _, _, _, errors = register(
            self.feed.records("news", t), at=t, start=instant(clock("13:00"))
        )
        self.assertFalse(active)
        self.assertFalse(errors.get("ARTICLE_CHAIN_INVALID"))
        return news, search_index.display(self.book, t, news)

    def test_repeat_topics_first_seen_receipt_clock_restart_and_material_lookup(self):
        early, late = reply(), reply("Issuer IR", when="13:12")
        result = self.send(late, early)
        self.assertEqual(result["rows"], 1)
        self.assertEqual(self.visible("13:14"), ([], None))
        old, screen = self.visible()
        self.assertEqual(len(old), 1)
        self.assertEqual(instant(old[0]["transport_at"]), instant(clock("13:15")))
        self.assertEqual(old[0]["first_seen_at"], clock("13:09"))
        self.assertFalse(old[0]["usable"])
        self.assertIsNone(old[0]["body_seen_at"])
        self.assertEqual(screen["hits"], 2)
        self.assertEqual(screen["unique"], 1)
        self.assertEqual(screen["visible"], 1)
        first, second = screen["topics"][:2]
        self.assertEqual(first["results"][0]["lead"], second["results"][0]["lead"])
        self.assertTrue(first["results"][0]["added"])
        self.assertFalse(second["results"][0]["added"])
        a, available = brief_material.source(self.book, old[0]["ref"], clock("13:16"))
        self.assertEqual(ref(a), old[0]["ref"])
        self.assertEqual(instant(available), instant(clock("13:15")))
        self.assertEqual(a["topic"], "SEC")
        before = self.book.verify()
        self.assertEqual(self.send(late, early, at="13:17", name="copy")["status"], "duplicate")
        self.assertEqual(before, self.book.verify())
        self.assertEqual(self.send(reply(when="13:17"), at="13:18")["rows"], 0)
        self.assertEqual(self.visible()[0], old)
        with_book = Book(self.home / "journal", "fixture", readonly=True)
        try:
            self.assertEqual(search_index.display(with_book, clock("13:16"), old), screen)
            self.assertEqual(with_book.verify(), self.book.verify())
        finally:
            with_book.close()

    def test_same_title_distinct_address_and_unusable_result_are_not_collapsed(self):
        hits = [
            dict(title="Same", url="https://example.org/" + suffix)
            for suffix in ("one", "two", "search?q=term")
        ]
        self.send(
            reply(details=hits),
            reply("Breaking", status="blocked"),
            reply("Exchange", status="failed"),
            reply("Premarket", status="empty"),
            reply("DIGITIMES", status="unreadable"),
        )
        articles, data = self.visible()
        self.assertEqual((len(articles), data["unique"], data["attempted"], data["hits"]), (2, 2, 5, 3))
        states = {r["topic"]: r["status"] for r in data["topics"]}
        self.assertEqual(
            [states[t] for t in research_sources.WEB_TOPICS[:6]],
            ["index", "not_requested", "failed", "blocked", "empty", "unreadable"],
        )
        self.assertEqual(data["topics"][0]["unlinked"], ["Same"])
        self.assertNotIn("search?q", str(data))
        self.assertEqual(search_index.display(self.book, clock("13:20"), [])["visible"], 0)
        self.book.verify()

    def test_offsite_and_private_link_titles_never_reach_news_or_screen(self):
        results = [
            dict(title="Unrelated page", url="https://example.org.example.net/"),
            dict(title="Private page", url="https://user@example.org/"),
            dict(title="Accepted", url="https://press.example.org/notice"),
        ]
        self.send(reply(details=results))
        articles, data = self.visible()
        self.assertEqual([r["title"] for r in articles], ["Accepted"])
        self.assertEqual(data["topics"][0]["gaps"], ["SEARCH_SITE_MISMATCH"])
        self.assertEqual(data["topics"][0]["unlinked"], [])
        self.assertNotIn("Private page", str(data))
        self.assertNotIn("Unrelated page", str(self.book.latest(search_index.TOPIC, clock("13:20"))))
        self.book.verify()

    def test_unsafe_or_postdated_files_never_partially_import(self):
        base = self.book.verify()
        for wrong in [
            reply("Breaking", when="13:17"),
            reply("Other"),
            dict(reply("Exchange"), request=dict(reply()["request"], system2_search_query=[])),
            reply(),
            dict(reply("Exchange"), body="unsupported"),
        ]:
            with self.assertRaises(ValueError):
                self.send(reply(), wrong)
        with self.assertRaisesRegex(ValueError, "MIXED_DATA"):
            self.send(reply(), fixture=False)
        self.assertEqual(self.book.verify(), base)

    def test_automatic_inbox_propagates_only_current_index_entries(self):
        write(
            self.folder / ("initial" + search_index.SUFFIX),
            dict(schema="web-search/1", engine="Web Search", replies=[reply()], fixture=True),
        )
        with patch.object(workspace, "stamp", return_value=clock("13:15")):
            receipt = workspace.inbox(self.feed, self.home)
            self.assertEqual(receipt[0]["rows"], 1)
            self.assertEqual(workspace.inbox(self.feed, self.home), [])
        self.assertEqual(self.visible()[1]["batch"], receipt[0]["batch"])
        self.book.verify()
