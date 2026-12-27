"""Temporary local journal with anonymous index rows. All downloads are intercepted."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import call, patch

from test_briefs import readings, report, write
from test_research_runtime import clock, SETTINGS
from test_sec_disclosures import CONFIG, DOC, discovery
from trading_system.runtime import brief_material, briefs, research_sources, workspace, connections
from trading_system.core import instant
from trading_system.runtime.book import Book
from trading_system.runtime.inputs import Feed
from trading_system.runtime.research_evidence import ref, register

RELEASE = (
    b'<meta property="article:published_time" content="2026-12-24T13:01:00-05:00"><body>Sample</body>'
)
IR = "https://example.org/sample"


class Night(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.book = Book(self.home / "isolated", "local")
        self.addCleanup(self.book.close)
        self.book.select(clock("13:00"), **SETTINGS)
        self.config = write(self.home / "sources.json", CONFIG)
        self.index = discovery()
        self.url = self.index["source_url"]
        self.exhibit = self.url.rsplit("/", 1)[0] + "/release.htm"
        self.document = "sec-2.02:" + self.index["accession"]
        self.loader = brief_material.NightIntake()
        self.enterContext(patch.object(workspace, "configure_ca"))
        self.get = self.enterContext(
            patch.object(
                research_sources, "_get", side_effect=lambda url, _: DOC if url == self.url else RELEASE
            )
        )

    def put(self, row, when="13:03"):
        Feed(self.book).put(dict(kind="news", record=row, available_at=clock(when)))

    def draft(self, url, document="source", *, kind="earnings", when="19:00", extra=()):
        keys = []
        for link in (url, *extra):
            lead = research_sources._lead(
                "Publisher", "Sample", link, "SEC", clock("13:01"), clock("13:02")
            )
            self.put(lead)
            keys.append(ref(lead))
        body = report("agent3")
        body["readings"] = readings(len(keys))
        body["event"][0].update(type=kind, document_id=document, sources=list(range(len(keys))))
        packet = dict(
            mode="local",
            symbol="UNIT",
            role="agent3",
            lead_refs=keys,
            findings=["sample"] * len(keys),
            research=body,
        )
        file = write(self.home / "draft", packet)
        briefs.submit(self.book, "agent3", file, clock=lambda: clock(when))
        return keys[0]

    def tick(self, when):
        return self.loader.tick(self.book, SETTINGS, clock=lambda: clock(when))

    def test_announcements_before_primary_once_only_without_inferred_publication(self):
        self.put(self.index)
        other = self.draft(IR)
        release = self.draft(self.exhibit, when="19:01")
        self.assertIsNone(self.tick("19:59"))
        self.assertEqual(self.tick("20:00")["lead"], release)
        self.assertEqual(self.tick("20:01")["lead"], other)
        hit = self.tick("20:02")
        self.assertEqual((hit["purpose"], hit["lead"]), ("filing_link", ref(self.index)))
        proof = self.book.read("research_material", hit["material"])
        self.assertIsNone(proof["published_at"])
        self.assertFalse(proof["approved"])
        self.assertEqual(proof["sec_exhibits"], [dict(number="99.1", url=self.exhibit)])
        self.loader = brief_material.NightIntake()
        self.assertIsNone(self.tick("20:03"))
        self.assertIsNone(self.tick("23:00"))
        self.assertEqual(
            self.get.call_args_list,
            [
                call(self.exhibit, CONFIG["agent"]),
                call(IR, "LocalResearch/1"),
                call(self.url, CONFIG["agent"]),
            ],
        )

    def test_no_index_never_relabels_exhibit_as_generic_guidance(self):
        self.draft(self.exhibit, kind="guidance")
        self.tick("20:00")

        def status(when):
            (row,) = briefs.advance(self.book, clock(when))["rows"]
            return row

        self.assertEqual(status("20:01")["reason"], "SEC_FILING_REQUIRED")
        self.put(self.index, "20:02")
        self.assertEqual(status("20:03")["reason"], "SEC_MATERIAL_REQUIRED")
        self.assertEqual(self.tick("20:04")["purpose"], "filing_link")
        self.assertEqual(status("20:05")["status"], "awaiting_review")

    def test_incomplete_legacy_index_upgraded_once_with_new_receipt(self):
        old = dict(self.index)
        for field in ("form", "cik", "item_202", "items", "sec_tickers"):
            old.pop(field)
        self._upgrade(old)

    def test_new_ticker_metadata_recovers_one_usable_primary(self):
        self._upgrade(dict(self.index, sec_tickers=None))

    def test_new_item_metadata_recovers_one_usable_primary(self):
        self._upgrade(dict(self.index, items=None, item_202="unknown"))

    def _upgrade(self, old):
        self.put(old)
        self.draft(self.exhibit)
        self.tick("20:00")
        self.assertEqual(
            briefs.advance(self.book, clock("20:01"))["rows"][0]["reason"], "SEC_FILING_REQUIRED"
        )
        feed = Feed(self.book)
        upgraded = dict(self.index, available_at=clock("20:02"), first_seen_at=clock("20:02"))
        with patch.object(connections, "public_filings", return_value=[upgraded]), patch.object(
            connections, "stamp", side_effect=[clock("20:03"), clock("20:04")]
        ):
            connections.receive_public(feed, self.home, clock("20:02"))
            self.assertEqual(connections.receive_public(feed, self.home, clock("20:04"))["rows"], 0)

        def index(when):
            return [
                r for _, r in feed.envelopes("news", clock(when)) if r.get("method") == "sec_submissions"
            ]

        self.assertEqual(index("20:02"), [old])
        self.assertEqual(index("20:04"), [old, dict(upgraded, revision=2)])
        checked = register(
            feed.records("news", clock("20:04")), at=clock("20:04"), start=instant(clock("13:00"))
        )
        self.assertFalse(checked[-1])
        self.assertEqual(self.tick("20:05")["purpose"], "filing_link")
        self.assertEqual(
            briefs.advance(self.book, clock("20:06"))["rows"][0]["status"], "awaiting_review"
        )

    def test_old_or_absent_index_does_not_clear_archive_primary(self):
        self.get.side_effect = lambda url, agent: RELEASE  # Even a web copy with a publication timestamp.
        self.draft(self.url)
        self.tick("20:00")
        self.assertEqual(
            briefs.advance(self.book, clock("20:01"))["rows"][0]["reason"], "SEC_FILING_REQUIRED"
        )
        self.put(self.index, "20:02")
        self.assertEqual(
            briefs.advance(self.book, clock("20:03"))["rows"][0]["reason"], "SEC_RELEASE_REQUIRED"
        )

    def test_ordinary_indexed_quarterly_report_preserves_existing_path(self):
        self.get.side_effect = lambda url, agent: RELEASE
        self.put(discovery(form="10-Q", items=None))
        self.draft(self.url)
        self.tick("20:00")
        self.assertEqual(
            briefs.advance(self.book, clock("20:01"))["rows"][0]["status"], "awaiting_review"
        )

    def test_named_guidance_waits_for_index_and_explicit_permission(self):
        self.draft(IR, self.document, kind="guidance")
        self.put(self.index, "20:02")
        self.tick("20:00")
        self.assertIsNone(self.tick("20:01"))
        write(self.config, dict(CONFIG, financials={}))
        self.assertIsNone(self.tick("20:02"))
        write(self.config, CONFIG)
        self.assertEqual(self.tick("20:03")["lead"], ref(self.index))
        self.assertEqual(
            self.get.call_args_list, [call(IR, "LocalResearch/1"), call(self.url, CONFIG["agent"])]
        )

    def test_no_guess_or_unauthorized_switch(self):
        self.put(self.index)
        self.draft(IR)
        self.tick("20:00")
        self.assertIsNone(self.tick("20:01"))
        self.draft(IR, self.document, when="20:02")
        self.book.select(clock("20:02"), **dict(SETTINGS, symbol="DIFF"))
        self.assertIsNone(self.tick("20:03"))
        self.get.assert_called_once_with(IR, "LocalResearch/1")

    def test_amendment_mismatch_and_ambiguous_index(self):
        self.draft(self.exhibit)
        self.tick("20:00")
        for n, change in enumerate(
            [
                dict(form="8-K/A", item_202="amendment"),
                dict(sec_tickers=["OTHER"]),
                dict(cik="0000000050"),
                dict(items=None, item_202="unknown"),
            ],
            1,
        ):
            self.put(dict(self.index, **change))
            self.assertIsNone(self.tick(f"20:0{n}"))
        self.put(self.index)
        self.put(dict(self.index, title="second indexed entry"))
        self.assertIsNone(self.tick("20:05"))
        self.get.assert_called_once_with(self.exhibit, CONFIG["agent"])

    def test_unavailable_other_reference_does_not_prevent_linking_the_release(self):
        self.put(self.index)
        self.draft(self.exhibit, extra=("https://other.org/unapproved",))
        self.tick("20:00")
        self.assertEqual(self.tick("20:01")["reason"], "SOURCE_HOST_NOT_APPROVED")
        self.assertEqual(self.tick("20:02")["lead"], ref(self.index))
        self.assertEqual(
            self.get.call_args_list,
            [call(self.exhibit, CONFIG["agent"]), call(self.url, CONFIG["agent"])],
        )

    def test_failed_supplement_not_retried_on_restart(self):
        self.put(self.index)
        self.draft(self.exhibit)
        self.tick("20:00")
        self.get.side_effect = OSError("not available")
        attempt = self.tick("20:01")
        self.assertEqual(attempt["status"], "unavailable")
        self.assertFalse(attempt["approved"])
        self.loader = brief_material.NightIntake()
        self.assertIsNone(self.tick("20:02"))
        self.assertEqual(self.get.call_count, 2)
        self.assertEqual(len(list(self.book.rows("research_material", clock("20:02")))), 1)

    def test_conflicting_explicit_accession_and_exhibit_never_fetch_primary(self):
        self.put(self.index)
        self.draft(self.exhibit, "sec-2.02:0000000002-26-000002")
        self.tick("20:00")
        self.assertIsNone(self.tick("20:01"))
        self.get.assert_called_once_with(self.exhibit, CONFIG["agent"])
