"""Read-only evidence projection against the ordinary public discovery handoff."""
from copy import deepcopy
from unittest import TestCase

from trading_system.core import canonical, digest
from trading_system.runtime import issuer_evidence, owner_flow, public_discovery

import test_public_cycle as cycle


class IssuerEvidenceTest(TestCase):
    def setUp(self):
        flow = self.flow = cycle.PublicCycleTest()
        flow.setUp()
        self.addCleanup(flow.doCleanups)
        source = flow.source
        uei = "TEST00000001"
        source.rows[1]["Recipient UEI"] = source.detail["recipient"]["recipient_uei"] = uei
        source.proposal = public_discovery.collect(
            source.home, clock=lambda: flow.at, fetch=lambda query: canonical(
                dict(results=source.rows if query["order"] == "desc" else [],
                     page_metadata=dict(page=1, hasNext=False))))
        self.assertEqual(flow.first()["status"], "running-agent2")
        flow.pending[1][0].set_result((source.collect(), True, None))
        self.state = flow.tick()
        report = flow.front()["owner_flow"]["public_research"]
        self.indirect = report["pending_companies"][0]["evidence"][0]["ref"]
        self.direct = report["census"]["companies"][0]["evidence"][0]["ref"]
        self.cutoff = "2026-12-28T11:02:00-05:00"
        prefix = "https://www.sec.gov/Archives/edgar/data/123/000000012326000004/"
        self.fields = {
            "sam": dict(kind="sam_award", url="https://sam.gov/opp/" + "1" * 32 + "/view",
                        notice_type="Award Notice (Original)", award="X-123", uei=uei,
                        recipient="Test Sky Services, LLC", award_date="2026-09-08",
                        published_at="2026-09-09T08:00:00-04:00", precision="minute"),
            "index": dict(kind="sec_index", url=prefix + "0000000123-26-000004-index.htm",
                          accession="0000000123-26-000004", issuer="Test Sky, Inc.", cik="123",
                          accepted_at="2026-05-20T07:00:00-04:00", document_type="EX-21",
                          document="subsidiaries.htm"),
            "exhibit": dict(kind="sec_subsidiaries", url=prefix + "subsidiaries.htm",
                            issuer="Test Sky Inc", as_of="2026-05-19", subsidiary="Test Sky Services LLC",
                            jurisdiction="Delaware"),
        }

    def inspect(self, change=None, *, at=None, tamper=None, **overrides):
        records, pins = {}, {}
        for key, fields in self.fields.items():
            row = dict(fields, reading="official_page_fields", recorded_at=self.cutoff)
            row.update((change or {}).get(key, {}))
            raw = canonical(row)
            pins[key] = digest(raw)
            records[pins[key]] = raw + b" " if tamper == key else raw
        packet = dict(pins, evidence=self.indirect, census=self.state["census"])
        packet.update(overrides)
        return issuer_evidence.classify(self.flow.book, packet, records.__getitem__, at=at or self.cutoff)

    def test_consume_without_changing_choices_or_the_original_receipt(self):
        before = deepcopy(self.flow.front()["owner_flow"]["public_research"])
        total = self.flow.book.conn.total_changes
        result = self.inspect()
        self.assertEqual(result["status"], "listed_in_exhibit_21")
        self.assertEqual(result["scope"], "relationship_only")
        self.assertEqual(result["available_at"], self.cutoff)
        self.assertEqual(result["subsidiary_as_of"], "2026-05-19")
        self.assertEqual(result["handoff"], self.state["handoff"])
        self.assertEqual(len(result["sources"]), 3)
        self.assertTrue({"scores", "start", "tradability", "rank", "total"}.isdisjoint(result))
        self.assertEqual(result, self.inspect(at="2026-12-28T11:03:00-05:00"))
        self.assertEqual(self.flow.book.conn.total_changes, total)
        self.assertEqual(before, self.flow.front()["owner_flow"]["public_research"])
        self.assertEqual([c["symbol"] for c in before["census"]["companies"]], ["TLA"])
        self.assertEqual([c["symbol"] for c in before["pending_companies"]], [result["symbol"]])

    def test_restart_before_next_tick_supersedes_the_ready_edition(self):
        book = self.flow.book
        after = "2026-12-28T11:03:00-05:00"
        book.once("restart", after, lambda: owner_flow._send(
            book, "direction_restart", dict(at=after, previous=self.state["version"])))
        self.assertEqual(self.inspect(at=after)["reason"], "CENSUS_EDITION")
        self.assertEqual(self.inspect()["status"], "listed_in_exhibit_21")

    def test_period_change_without_new_research_invalidates_old_packet(self):
        self.flow.book.select(self.cutoff, symbol="UNIT", market="MARK", sector="SECT", weeks=2)
        self.assertEqual(self.inspect()["reason"], "CENSUS_EDITION")

    def test_index_never_substitutes_for_a_separate_exhibit(self):
        index = self.fields["index"]
        same_page = dict(index=dict(document=index["accession"] + "-index.htm"),
                         exhibit=dict(url=index["url"]))
        self.assertEqual(self.inspect(same_page)["reason"], "FILING_EDITION")
        for extra in (dict(cik="456"), dict(accession="other"), dict(document_type="EX-99")):
            self.assertEqual(self.inspect({"exhibit": extra})["reason"], "EXTRACT_KIND")

    def test_unknown_on_missing_mismatched_or_late_sources(self):
        for k, changes in (
            ("sam", dict(uei="TEST00000002")), ("sam", dict(recipient="Test Sky Inc")),
            ("sam", dict(award="B")), ("sam", dict(notice_type="Solicitation")),
            ("sam", dict(url="https://sam.gov.example/opp/" + "1" * 32 + "/view")),
            ("sam", dict(published_at="2026-12-29T10:00:00-05:00")),
            ("index", dict(cik="456")), ("index", dict(document_type="EX-99")),
            ("index", dict(document="other.htm")), ("index", dict(issuer="Test Sky Ltd")),
            ("exhibit", dict(subsidiary="Test Sky Services LLC II")),
            ("exhibit", dict(issuer="Test Sky Holdings Inc")),
            ("exhibit", dict(reading="search_snippet")), ("exhibit", dict(as_of="2026-05-21")),
            ("exhibit", dict(recorded_at="2026-12-28T11:02:00.001-05:00")),
        ):
            with self.subTest(key=k, changes=changes):
                self.assertEqual(self.inspect({k: changes})["status"], "unknown")
        for query in (dict(census="0" * 64), dict(evidence=self.direct), dict(at=self.flow.at),
                      dict(at=self.state["next_at"]), dict(tamper="index"), dict(exhibit="f" * 64)):
            with self.subTest(query=query):
                result = self.inspect(**query)
                self.assertEqual(result["status"], "unknown")
                self.assertNotIn("symbol", result)
