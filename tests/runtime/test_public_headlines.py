"""Public index metadata only. No service, article body, credentials or network."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from trading_system.core import decode
from trading_system.runtime.public_headlines import _FEEDS, collect
from trading_system.runtime.research_evidence import direction_start, register
from trading_system.runtime.search_index import visible_news

_AT = "2026-12-28T12:00:00-05:00"


def _item(link, date="Mon, 28 Dec 2026 15:00:00 GMT"):
    return (f"<item><title>Sample</title><link>{link}</link><pubDate>{date}</pubDate>"
            "<description>Not for ingestion</description></item>")


def _rss(items, channel="Forbes - Business"):
    return f"<rss><channel><title>{channel}</title>{items}</channel></rss>".encode()


class PublicHeadlines(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def test_visible_web_receipts_without_admission_or_body(self):
        requested = []

        def fetch(url):
            requested.append(url)
            item = _item("https://www.forbes.com/sites/test/a")
            items = item + item + "".join(_item("https://www.forbes.com/sites/test/" + str(i))
                                           for i in range(10))
            return _rss(items) if url == _FEEDS[0][1] else _rss("", "Wrong channel")

        result = collect(self.home, fetch=fetch, clock=lambda: _AT)
        self.assertCountEqual(requested, [feed[1] for feed in _FEEDS])
        self.assertEqual(len(result["records"]), 4)
        self.assertEqual(len(result["gaps"]), 3)
        self.assertEqual(result["coverage"]["sources"][0]["skipped"], {"DUPLICATE_URL": 1})
        saved = (self.home / (result["version"] + ".json")).read_bytes()
        self.assertEqual(result, decode(saved))
        self.assertNotIn(b"Not for ingestion", saved)
        for row in result["records"]:
            self.assertEqual((row["channel"], row["admission"]), ("Web Search", "lead"))
            self.assertIsNone(row["published_at"])
            self.assertIsNone(row["body_seen_at"])
            self.assertEqual(row["first_seen_at"], _AT)
            self.assertNotEqual(row["index_at"], _AT)
        news, evidence, _, _, _, errors = register(result["records"], at=_AT,
                                                   start=direction_start(_AT, 3))
        self.assertFalse(errors)
        self.assertFalse(evidence)
        self.assertEqual(sum(bool(row.get("reference")) for row in visible_news(news)), 4)

    def test_empty_blocked_invalid_and_no_eligible_links_are_distinct(self):
        base = "https://www.forbes.com/sites/test/a"
        invalid = (_item(base + "?mod=feed") + _item("https://www.forbes.com.other.org/sites/test/a")
                   + _item(base, "Thu, 31 Dec 2026 15:00:00 GMT")
                   + _item(base, "Sun, 01 Nov 2026 15:00:00 GMT")
                   + _item(base, "Mon, 28 Dec 2026 15:00:00"))
        payloads = {_FEEDS[0][1]: _rss(invalid), _FEEDS[1][1]: _rss("", _FEEDS[1][2]),
                    _FEEDS[2][1]: b'<!DOCTYPE rss [<!ENTITY bad "test">]><rss/>'}

        def fetch(url):
            if url not in payloads:
                raise ValueError("SEARCH_BLOCKED")
            return payloads[url]

        result = collect(self.home, fetch=fetch, clock=lambda: _AT)
        self.assertFalse(result["records"])
        sources = result["coverage"]["sources"]
        self.assertEqual([row["status"] for row in sources],
                         ["NO_ELIGIBLE_LINKS", "NO_HITS", "RSS_XML", "SEARCH_BLOCKED"])
        self.assertEqual(sources[0]["skipped"], {"NO_DIRECT_LINK": 1, "SEARCH_SITE_MISMATCH": 1,
                                                  "INVALID_OR_OUTSIDE_WINDOW": 3})
