"""Anonymous filings and publication receipts through the existing fixture book."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_briefs import write
from test_research_runtime import clock, SETTINGS
from test_search_index import reply
from trading_system.core import canonical
from trading_system.runtime import brief_material, research_sources as sources, search_index
from trading_system.runtime import sec_disclosures as sec
from trading_system.runtime.book import Book
from trading_system.runtime.inputs import Feed
from trading_system.runtime.research_evidence import ref

CONFIG = dict(
    agent="Fixture qa@example.org",
    ciks=["1"],
    financials={"UNIT": "1"},
    issuers=[dict(publisher="Issuer", approved_host="example.org", url="https://example.org/rss")],
)
DOC = b"""<html><body>
<p>Item 2.02 Results of Operations and Financial Condition</p>
<p>Press release attached as Exhibit 99.1.</p>
<p>Item 9.01 Financial Statements and Exhibits</p>
<table>
<tr><td>99.1</td><td><a href="release.htm">Press release</a></td></tr>
<tr><td>99.2</td><td><a href="slides.htm">Earnings slides</a></td></tr>
<tr><td>99.3</td><td><a href="other.htm">Other press release</a></td></tr>
</table></body></html>"""
BODY = b"<html><body>Sample company release</body></html>"


def discovery(*, form="8-K", items="2.02, 9.01", cik=1, tickers=("UNIT",)):
    recent = dict(
        accessionNumber=["0000000002-26-000001"],
        primaryDocument=["form.htm"],
        form=[form],
        items=[items],
        acceptanceDateTime=["2026-12-24T17:00:00.000Z"],
    )
    packet = dict(cik=cik, name="Synthetic", tickers=list(tickers), filings=dict(recent=recent))
    with patch.object(sources, "_get", return_value=canonical(packet)) as get, patch.object(
        sources, "_now", return_value=clock("13:01")
    ):
        (lead,) = sources.sec_records("1", agent="synthetic")
    get.assert_called_once_with("https://data.sec.gov/submissions/CIK0000000001.json", "synthetic")
    return lead


class Disclosures(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.book = Book(self.home / "journal", "fixture")
        self.addCleanup(self.book.close)
        self.book.select(clock("13:00"), **SETTINGS)
        self.feed = Feed(self.book)
        self.primary = discovery()
        self.folder = self.primary["source_url"].rsplit("/", 1)[0] + "/"

    def material(self, key, raw, when, published_at=None):
        return brief_material.acquire(
            self.book,
            key,
            clock=lambda: clock(when),
            path=write(self.home / "source.htm", raw),
            published_at=published_at,
        )

    def filing(self, doc=DOC, **options):
        self.primary = discovery(**options)
        self.feed.put(dict(kind="news", record=self.primary, fixture=True, available_at=clock("13:02")))
        return self.material(ref(self.primary), doc, "13:04")

    def lead(self, url):
        query = reply(details=[dict(title="Earnings and guidance", url=url)])
        query["request"]["system2_search_query"][0]["domains"] = [
            "www.sec.gov",
            "example.org",
            "other.org",
        ]
        packet = dict(schema="web-search/1", engine="Web Search", replies=[query], fixture=True)
        path = write(self.home / ("input" + search_index.SUFFIX), packet)
        got = search_index.receive(self.feed, path, clock=lambda: clock("13:10"))
        return self.book.read(search_index.TOPIC, got["batch"])["topics"][0]["links"][0]["lead"]

    def bind(self, key, when="13:20", config=CONFIG):
        return sec.bind(
            self.book,
            clock(when),
            symbol="UNIT",
            filing_ref=ref(self.primary),
            release_ref=key,
            config=config,
        )

    def test_exact_codes_and_independent_clocks(self):
        r = self.primary
        self.assertEqual((r["items"], r["form"], r["cik"]), (["2.02", "9.01"], "8-K", "0000000001"))
        self.assertEqual(r["acceptance_text"], "2026-12-24T17:00:00.000Z")
        self.assertEqual(r["available_at"], clock("13:01"))
        self.assertIsNone(r["published_at"])
        self.assertIsNone(r["body_seen_at"])
        self.assertEqual(r["admission"], "lead")
        self.assertEqual(discovery(cik=True)["kind"], "gap")
        self.assertEqual(discovery(cik=1.1)["kind"], "gap")
        for form, text, status in [
            ("8-K", "2.02,9.01", "original"),
            ("8-K/A", "2.02", "amendment"),
            ("8-K", None, "unknown"),
            ("8-K", "", "unknown"),
            ("8-K", "2.020", "unknown"),
            ("8-K", "12.02", "absent"),
            ("8-K", "7.01,9.01", "absent"),
            ("10-Q", "2.02", "absent"),
            ("8-K", ["2.02"], "unknown"),
        ]:
            self.assertEqual(discovery(form=form, items=text)["item_202"], status)

    def test_link_and_both_receipts_required_no_backdating(self):
        primary = self.filing()
        url = self.folder + "release.htm"
        self.assertEqual(primary["sec_exhibits"], [dict(number="99.1", url=url)])
        release = self.lead(url)
        receipt = self.material(release, BODY, "13:14", clock("12:30"))
        before = self.book.verify()
        with self.assertRaisesRegex(ValueError, "SEC_MATERIAL_REQUIRED"):
            self.bind(release, "13:13")
        got = self.bind(release, "13:14")
        self.assertEqual(got["release_kind"], "exhibit")
        self.assertEqual(got["filing_material_ref"], primary["id"])
        self.assertEqual(got["release_material_ref"], receipt["id"])
        self.assertEqual(got["published_at"], clock("12:30"))
        self.assertEqual(got["available_at"], clock("13:14"))
        self.assertNotIn(CONFIG["agent"], str(got))
        self.assertNotIn("direction", got)
        self.assertNotIn("approved", got)
        self.assertEqual(before, self.book.verify())
        changed = self.material(ref(self.primary), DOC.replace(b"release.htm", b"new.htm"), "13:16")
        self.assertNotEqual(changed["edition"], primary["edition"])
        with self.assertRaisesRegex(ValueError, "SEC_EXHIBIT_UNLINKED"):
            self.bind(release)
        self.assertEqual(self.bind(release, "13:15"), got)

    def test_unknown_clocks_foreign_scope_and_unrelated_exhibits(self):
        self.filing()
        release = self.lead(self.folder + "release.htm")
        self.material(release, BODY, "13:11")
        with self.assertRaisesRegex(ValueError, "SEC_RELEASE_CLOCK"):
            self.bind(release)
        self.material(release, BODY, "13:12", clock("13:10"))
        with self.assertRaisesRegex(ValueError, "SEC_RELEASE_CLOCK"):
            self.bind(release)
        with self.assertRaisesRegex(ValueError, "SEC_SYMBOL_SCOPE"):
            self.bind(release, config=dict(CONFIG, financials={}))
        for url in [
            self.folder + "slides.htm",
            self.folder + "other.htm",
            self.folder.replace("26000001", "26000002") + "release.htm",
        ]:
            wrong = self.lead(url)
            self.material(wrong, BODY, "13:15", clock("13:00"))
            with self.assertRaisesRegex(ValueError, "SEC_EXHIBIT_UNLINKED"):
                self.bind(wrong)

    def test_split_caption_resolves_only_one_identical_target(self):
        caption = b'>Press release issued on January 1, 202</a><a href="release.htm">6</a><a href="release.htm">.</a>'
        for label, valid in [
            (caption, True),
            (caption.replace(b'release.htm">6', b'other.htm">6'), False),
            (caption.replace(b"issued", b"slides issued"), False),
            (b'>Press</a> unrelated <a href="release.htm">release</a>', False),
            (b'>Press </a><a href="release.htm">release</a>', True),
        ]:
            with self.subTest(label=label):
                parser = sec.FilingProof()
                doc = DOC.replace(b">Press release</a>", label)
                brief_material._public(doc, self.primary["source_url"], None, parser=parser)
                expected = [dict(number="99.1", url=self.folder + "release.htm")] if valid else []
                self.assertEqual(parser.exhibits(self.primary), expected)

    def test_numeric_anchor_must_identify_release_and_number_must_have_one_target(self):
        row = b'<tr><td>99.1</td><td><a href="release.htm">Press release</a></td></tr>'
        numeric = b'<tr><td><a href="release.htm">99.1</a></td><td>Press release dated today</td></tr>'
        for new, ok in [
            (numeric, True),
            (numeric.replace(b"Press release", b"Presentation supplementing the press release"), False),
            (row.replace(b"Press release", b"Press release slides"), False),
            (row.replace(b"release.htm", b"other.htm").replace(b"Press release", b"Slides") + row, False),
            (row + numeric.replace(b"release.htm", b"unsafeweb.htm"), False),
            (row + row, True),
        ]:
            with self.subTest(new=new):
                parser = sec.FilingProof()
                brief_material._public(
                    DOC.replace(row, new), self.primary["source_url"], None, parser=parser
                )
                target = [dict(number="99.1", url=self.folder + "release.htm")] if ok else []
                self.assertEqual(parser.exhibits(self.primary), target)

    def test_no_inferred_foreign_or_hidden_links(self):
        for doc in [
            DOC.replace(b"release.htm", b"https://elsewhere.org/x.htm"),
            DOC.replace(b"release.htm", b"../../x.htm"),
            DOC.replace(b"<a ", b"<a hidden "),
            DOC.replace(b"2.02", b"8.01"),
            DOC.replace(b"Exhibit 99.1", b"Exhibit 99.4"),
            DOC.replace(b"release.htm", b"form.htm"),
            DOC.replace(b"release.htm", b"//[bad/something.htm"),
            DOC.replace(b">Press release</a>", b">Slides</a> for the press release"),
            DOC.replace(b"Item 2.02", b"For details see Item 2.02"),
            DOC.replace(b"Press release", b"Presentation"),
        ]:
            parser = sec.FilingProof()
            brief_material._public(doc, self.primary["source_url"], None, parser=parser)
            self.assertEqual(parser.exhibits(self.primary), [])

    def test_amendment_is_not_an_initial_event(self):
        self.filing(form="8-K/A")
        with self.assertRaisesRegex(ValueError, "SEC_AMENDMENT_REVIEW"):
            self.bind(ref(self.primary))

    def test_ticker_mismatch(self):
        self.filing(tickers=("WRONG",))
        with self.assertRaisesRegex(ValueError, "SEC_SYMBOL_MISMATCH"):
            self.bind(ref(self.primary))

    def test_authorized_issuer_requires_same_evidence_and_same_event_key(self):
        self.filing()
        issuer = self.lead("https://example.org/results")
        exhibit = self.lead(self.folder + "release.htm")
        self.material(issuer, BODY, "13:11", clock("12:15"))
        with self.assertRaisesRegex(ValueError, "SEC_ISSUER_UNLINKED"):
            self.bind(issuer)
        original = self.material(exhibit, BODY, "13:15", clock("12:30"))
        a, b = self.bind(issuer), self.bind(exhibit)
        self.assertEqual(a["event_key"], b["event_key"])
        self.assertEqual(a["bridge_material_ref"], original["id"])
        self.assertEqual(a["published_at"], clock("12:15"))
        self.assertEqual(a["release_received_at"], clock("13:11"))
        self.assertEqual(a["available_at"], clock("13:15"))
        self.assertEqual(a["release_kind"], "issuer")
        with self.assertRaisesRegex(ValueError, "SEC_ISSUER_SCOPE"):
            self.bind(issuer, config=dict(CONFIG, issuers=[]))
        changed = BODY.replace(b"Sample", b"Revised")
        self.material(issuer, changed, "13:17", clock("12:15"))
        with self.assertRaisesRegex(ValueError, "SEC_ISSUER_UNLINKED"):
            self.bind(issuer)
        self.assertEqual(self.bind(issuer, "13:16"), a)

    def test_issuer_caption_cannot_authorize_a_different_exhibit(self):
        doc = DOC.replace(
            b"Press release attached", b'<a href="https://example.org/results">Press release</a> attached'
        )
        doc = doc.replace(b">Press release</a></td>", b">Slides</a></td>")
        parsed = self.filing(doc)
        self.assertEqual(
            parsed["sec_exhibits"], [dict(issuer_url_ref=ref("https://example.org/results"))]
        )

    def test_ir_direct_link_needs_an_approved_host(self):
        url = "https://example.org/results"
        self.filing(
            DOC.replace(
                b"Press release attached",
                b'<a href="https://example.org/results">Press release</a> attached',
            )
        )
        issuer = self.lead(url)
        self.material(issuer, BODY, "13:12", clock("12:30"))
        self.assertEqual(self.bind(issuer)["release_kind"], "issuer")
        with self.assertRaisesRegex(ValueError, "SEC_ISSUER_SCOPE"):
            self.bind(issuer, config=dict(CONFIG, issuers=[]))
