"""Synthetic source fixtures exercise the product worker, journal and desk projection."""
from copy import deepcopy
from datetime import timedelta
from functools import partial
import unittest
from unittest.mock import patch

from trading_system.core import canonical
from trading_system.runtime import buyer_news as news, public_company as companies
from trading_system.runtime import public_discovery as discovery, public_headlines, public_research as research
from trading_system.runtime.research_evidence import ref

import test_public_company as example
import test_public_cycle as cycle

_DATE = "2026-12-19T10:00:00Z"
_KEY = "11111111-2222-4333-a444-555555555555"
_SALE = "The District Office has awarded a contract to Test Lantern Corporation for acoustic panels."
_USE = "District Office has deployed a new display system."


def release(body, **fields):
    issuer = dict(content_id=_KEY, title="District Office", withdrawn=False,
                  base_path="/government/organisations/sample", details=dict(acronym="DO"))
    row = dict(document_type="press_release", schema_name="news_article", locale="en", phase="live",
               withdrawn_notice={}, title="New contract signed", first_published_at=_DATE,
               public_updated_at=_DATE, links=dict(primary_publishing_organisation=[issuer], organisations=[issuer]),
               details=dict(body="<p>" + body + "</p>"))
    return dict(row, **fields)


def pages(articles):
    records, files = [], {}
    for i, item in enumerate(articles):
        path = "/government/news/example-" + str(i)
        records.append(dict(title=item["title"], link=path, public_timestamp=_DATE))
        files[news._CONTENT + path] = canonical(dict(dict(base_path=path, content_id=_KEY[:-3]+f"{i:03}"), **item))
    files[news._INDEX] = canonical(dict(results=records))
    return files


class PressTest(unittest.TestCase):
    def setUp(self):
        desk = self.desk = cycle.PublicCycleTest()
        desk.setUp()
        self.addCleanup(desk.doCleanups)
        self.home = desk.source.home
        self.access = []
        self.files = desk.source.files.copy()

        def directory(url):
            self.access.append(url)
            return self.files[url]

        # No federal contracts, no media titles and no controlled feeds.
        # Only the two read transports and the receipt clock are fixtures.
        self.enterContext(patch.object(public_headlines, "collect", return_value=None))
        self.enterContext(patch.object(discovery, "collect", partial(
            discovery.collect, clock=example.clock,
            fetch=lambda q: canonical(dict(results=[], page_metadata=dict(page=1, hasNext=False))))))
        self.enterContext(patch.object(companies, "collect", partial(
            companies.collect, clock=example.clock, fetch=directory)))

    def collect(self, articles):
        files = pages(articles)
        with patch.object(news, "fetch", files.__getitem__), patch.object(news.time, "sleep"):
            return research._collect(self.home, 3, None)

    def through(self, articles):
        desk = self.desk
        previous = desk.book.latest("selection", desk.at)
        self.assertEqual(desk.tick()["status"], "running-agent1")
        result = self.collect(articles)
        desk.pending[0][0].set_result(result)
        state = desk.tick()
        self.assertEqual(state["status"], "running-agent2")
        job, data = desk.pending[1]
        self.assertEqual(data, result[0])
        self.assertTrue(all(d.get("origin") == "buyer_news" for d in data["directions"]))
        response = research._collect(self.home, 3, data)
        job.set_result(response)
        final = desk.tick()
        desk.worker = research.PublicCycle(desk.root)
        self.assertEqual(desk.tick(), final)
        self.assertEqual(len(desk.pending), 2)
        self.assertEqual(set(self.access), set(companies._URLS.values()))
        self.assertEqual(len(self.access), 2)
        view = desk.front()["owner_flow"]["public_research"]
        self.assertEqual(view["handoff"]["proposal"], data["version"])
        self.assertEqual(view["proposal"]["version"], response[0]["proposal"])
        self.assertNotIn("buyer_receipts", view["proposal"])
        self.assertEqual(desk.book.latest("selection", desk.at), previous)
        for topic in ("direction_choice", "company_roster", "public_preference"):
            self.assertIsNone(desk.book.latest(topic, desk.at))
        desk.book.verify()
        return view

    def test_news_only_automatic_same_version_no_score_or_roster(self):
        view = self.through([release(_SALE), release(_SALE, title="Contract reprint"), release(_USE)])
        self.assertEqual(view["buyer_news"]["duplicates"], 1)
        self.assertEqual(view["buyer_news"]["accepted"], 2)
        self.assertEqual(view["status"], "ready")
        result, = view["census"]["companies"]
        self.assertTrue(all(value is None for value in result["scores"].values()))
        self.assertEqual(result["symbol"], "TLA")
        self.assertEqual(result["evidence"][0]["origin"], "buyer_news")
        proof = {row["direction"]: row for row in view["news_review"]}
        self.assertEqual(proof[result["direction"]]["matched"], ["TLA"])
        self.assertEqual(sum(r["unknown"] for r in proof.values()), 1)
        use = self.desk.book.latest("public_consumed", self.desk.at)
        self.assertEqual(use["proposal"], view["proposal"]["version"])
        self.assertEqual(use["census"], view["census"]["version"])

    def test_no_named_or_matching_supplier_is_an_empty_check_not_a_delivery(self):
        self.desk.book.select(self.desk.at, symbol="UNIT", market="MARK", sector="SECT")
        self.desk.settings = self.desk.book.latest("selection", self.desk.at)
        revision = self.desk.book.selection_revision()
        view = self.through([release(_USE), release(_SALE.replace("Test Lantern", "Unknown"))])
        self.assertEqual(view["status"], "blocked")
        self.assertNotIn("census", view)
        self.assertFalse(any(r["matched"] for r in view["news_review"]))
        self.assertEqual(len(view["news_review"]), 2)
        self.assertIsNone(self.desk.book.latest("public_consumed", self.desk.at))
        record = self.desk.book.read("public_news_checked", view["news_checked"])
        self.assertEqual(record["proposal"], view["proposal"]["version"])
        self.assertEqual(record["census"], view["checked_census"])
        flow = self.desk.front(True)["agent_flow"]
        self.assertTrue(any(e["version"] == record["handoff"] and e["state"] == "delivered"
                            for e in flow["edges"]))
        self.assertEqual(next(n for n in flow["nodes"] if n["id"] == "agent2")["state"], "blocked")
        self.assertEqual(self.desk.book.selection_revision(), revision)

    def test_no_eligible_body_keeps_coverage_and_sends_nothing(self):
        desk = self.desk
        desk.tick()
        items = [release("The agency plans to procure panels."),
                 release("The vendor said: “" + _SALE + "”"),
                 release("A consultation.</p><blockquote><p>" + _USE + "</p></blockquote><p>No award yet."),
                 release(_USE, withdrawn_notice={"explanation": "removed"}),
                 release(_USE, public_updated_at="2026-12-28T16:00:01Z"),
                 release(_USE, first_published_at="2026-11-01T00:00:00Z"),
                 release(_USE, base_path="/government/news/not-the-record"),
                 release(_USE.replace("new", "pilot"))]
        result = self.collect(items)
        self.assertFalse(discovery.verify(self.home, result[0]))
        desk.pending[0][0].set_result(result)
        self.assertEqual(desk.tick()["status"], "blocked")
        summary = desk.front()["owner_flow"]["public_research"]["buyer_news"]
        self.assertEqual(summary["accepted"], 0)
        self.assertEqual(summary["unconfirmed"], 4)
        self.assertEqual(summary["withdrawn"], 1)
        self.assertIn("修订时间不合 2 项", "".join(summary["gaps"]))
        self.assertIsNone(desk.book.latest("direction_handoff", desk.at))
        self.assertEqual(len(desk.pending), 1)

    def test_one_failed_federal_read_keeps_the_news_check_and_existing_six_hour_retry(self):
        def query(q):
            if q["order"] == "asc":
                raise ValueError("SOURCE_TRANSPORT")
            return canonical(dict(results=self.desk.source.rows, page_metadata=dict(page=1, hasNext=True)))

        with patch.object(discovery, "collect", partial(discovery.collect, fetch=query)):
            view = self.through([release(_USE)])
        self.assertIn("asc/SOURCE_TRANSPORT", view["proposal"]["gaps"])
        self.assertEqual(view["proposal"]["coverage"]["contracts"], 3)
        self.assertEqual(len(view["proposal"]["directions"]), 1)
        self.assertEqual(view["news_review"][0]["unknown"], 1)
        self.assertIn("部分来源未收齐", view["reason"])
        desk = self.desk
        desk.now += timedelta(hours=6)
        self.assertEqual(desk.at, view["next_at"])
        self.assertEqual(desk.tick(opened=True)["version"], view["version"])
        waiting = desk.front()["owner_flow"]["public_research"]
        self.assertEqual(waiting["status"], "blocked")
        self.assertEqual(waiting["news_checked"], view["news_checked"])
        self.assertEqual(waiting["source_retry_at"], view["next_at"])
        self.assertEqual(len(desk.pending), 2)
        self.assertEqual(desk.tick()["status"], "running-agent1")
        self.assertEqual(len(desk.pending), 3)
        self.assertIsNone(desk.pending[2][1])

    def test_receipt_origin_time_digest_and_review_scope(self):
        data, verified, _ = self.collect([release(_SALE)])
        self.assertTrue(verified)
        for key, value in (("url", "https://example.org/news"), ("observed_at", "2026-12-29T00:00:00Z")):
            changed = deepcopy(data)
            changed["buyer_receipts"][1][key] = value
            discovery._save(self.home, canonical(changed))
            self.assertFalse(discovery.verify(self.home, changed))
        raw = self.home / (data["buyer_receipts"][1]["sha256"] + ".json")
        raw.write_bytes(b"{}")
        self.assertFalse(discovery.verify(self.home, data))
        with self.assertRaisesRegex(ValueError, "PUBLIC_PROPOSAL"):
            companies.collect(self.home, data, clock=example.clock)
        with self.assertRaisesRegex(ValueError, "ORIGIN"):
            news.fetch(news._CONTENT + "/government/news/ab?x=1")

    def test_publisher_is_not_always_a_customer_and_actions_do_not_join_across_projects(self):
        items = [release(s) for s in (
            "District Office has signed a contract with City Hospital to supply masks to City Hospital. "
            "District Office is the supplier.",
            "Acme has won a contract to supply oxygen to City Hospital. A road contract signed today covers "
            "pavements. The bridge project District Office is delivering runs for two years.",
            "District Office purchased no vehicles.",
            "District Office deployed scanners. This is only a pilot.",
            "District Office signed a contract with Example for an option to buy batteries. No order has been placed.",
            "District Office has awarded a contract to Example for a trial of remote archiving.",
        )]
        data, _, _ = self.collect(items)
        self.assertEqual(data["directions"], [])
        self.assertEqual(data["buyer_news"]["unconfirmed"], len(items))

    def test_request_cap_and_foreign_links(self):
        data, verified, _ = self.collect([release(_SALE)] * 11)
        self.assertTrue(verified)
        self.assertEqual(len(data["buyer_receipts"]), 9)
        self.assertEqual(data["buyer_news"]["duplicates"], 7)
        self.assertIn("未读", "".join(data["buyer_news"]["gaps"]))
        index = dict(results=[dict(link=x, title="Signed contract", public_timestamp=_DATE)
                              for x in ("https://example.org/test", "/government/news/../foreign",
                                        "/government/news/mixed?next=outside", "/government/news/x#more")])
        files = {news._INDEX: canonical(index)}
        data = discovery.collect(self.home, clock=example.clock, fetch=lambda q: b"{}",
                                 buyer_fetch=files.__getitem__)
        self.assertEqual(len(data["buyer_receipts"]), 1)
        self.assertFalse(data["directions"])

    def test_standfirst_alone_or_different_award_is_not_enough(self):
        intro = "District Office awards a £12 million contract to install public transport signage."
        proof = "The government awards a £12 million contract for improved transport signage."
        articles = [release(proof, description=intro),
                    release(proof.replace("12", "14"), description=intro),
                    release(proof.replace("transport signage", "art exhibits"), description=intro),
                    release("The outcome is yet to be determined.", description=intro)]
        data, _, _ = self.collect(articles)
        direction, = data["directions"]
        self.assertEqual(direction["segment"], "install public transport signage")
        self.assertEqual(data["buyer_news"]["unconfirmed"], 3)
        self.assertIsNone(direction["evidence"][0]["supplier"])

    def test_cross_paragraph_speaker_cancellation_and_pilot_do_not_make_a_company(self):
        desk = self.desk
        desk.tick()
        result = self.collect([release("Our supplier said:</p><p>" + _SALE),
                               release(_SALE + " The contract has since been cancelled."),
                               release(_USE + " This deployment is for a pilot only.")])
        self.assertEqual(result[0]["directions"], [])
        desk.pending[0][0].set_result(result)
        self.assertEqual(desk.tick()["status"], "blocked")
        self.assertEqual(len(desk.pending), 1)
        self.assertNotIn("census", desk.front()["owner_flow"]["public_research"])

    def test_withdrawal_or_supplier_removed_cannot_reuse_old_named_supplier(self):
        early = release(_SALE, content_id=_KEY)
        for newer in [release(_SALE, withdrawn_notice={"explanation": "removed"}),
                      release("District Office has purchased acoustic panels.")]:
            newer.update(content_id=_KEY, public_updated_at="2026-12-21T10:00:00Z")
            data, _, _ = self.collect([early, newer])
            self.assertEqual(data["directions"], [])
            self.assertGreater(data["buyer_news"]["conflicts"], 0)
            self.assertFalse(discovery.verify(self.home, data))
            with self.assertRaisesRegex(ValueError, "PUBLIC_PROPOSAL"):
                companies.collect(self.home, data, clock=example.clock)
            data, _, _ = self.collect([early, dict(newer, public_updated_at="2026-12-29T10:00:00Z")])
            self.assertEqual(data["buyer_news"]["accepted"], 1)
        unrelated = release(_USE, withdrawn_notice={"explanation": "other"})
        self.assertEqual(self.collect([early, unrelated])[0]["buyer_news"]["accepted"], 1)

    def test_malformed_news_does_not_veto_federal_or_change_its_evidence(self):
        data = discovery.collect(self.home, clock=example.clock, buyer_fetch=lambda u: b"not json",
                                 fetch=lambda q: canonical(dict(results=self.desk.source.rows
                                                              if q["order"] == "desc" else [],
                                                              page_metadata=dict(page=1, hasNext=False))))
        self.assertTrue(discovery.verify(self.home, data))
        self.assertEqual(data["directions"], self.desk.source.proposal["directions"])
        self.assertIn("原件格式不符", "".join(data["buyer_news"]["gaps"]))
        self.assertEqual(data["buyer_news"]["sources"], ref(data["buyer_receipts"]))

    def test_mixed_sources_do_not_grant_a_second_score_or_accept_a_stale_census(self):
        desk = self.desk
        files = pages([release(_SALE)])
        data = discovery.collect(self.home, clock=example.clock, buyer_fetch=files.__getitem__,
                                 fetch=lambda q: canonical(dict(results=desk.source.rows
                                                              if q["order"] == "desc" else [],
                                                              page_metadata=dict(page=1, hasNext=False))))
        old = desk.source.collect()
        result = companies.collect(self.home, data, clock=example.clock, fetch=desk.source.files.__getitem__)
        self.assertTrue(companies.verify(self.home, data, result))
        self.assertFalse(companies.verify(self.home, data, old))
        self.assertEqual(data["directions"][:-1], desk.source.proposal["directions"])
        self.assertEqual(result["news_review"][0]["matched"], ["TLA"])
        self.assertEqual(result["coverage"]["matched_contracts"], old["coverage"]["matched_contracts"])
        direct = next(c for c in result["companies"] if c["symbol"] == "TLA")
        self.assertEqual(len(direct["evidence"]), 3)
        self.assertEqual(direct["scores"], next(c for c in old["companies"] if c["symbol"] == "TLA")["scores"])
        desk.tick()
        desk.pending[0][0].set_result((data, True, None))
        desk.tick()
        desk.pending[1][0].set_result((old, True, None))
        self.assertEqual(desk.tick()["status"], "blocked")
        self.assertIsNone(desk.book.latest("public_consumed", desk.at))
        self.assertNotIn("news_review", desk.front()["owner_flow"]["public_research"])
