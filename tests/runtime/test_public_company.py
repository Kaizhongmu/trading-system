"""Anonymous public-source workflow, synthetic inputs and private local originals only."""
import copy
from pathlib import Path
import tempfile
import unittest

from trading_system import symbol_status
from trading_system.core import canonical
from trading_system.runtime import public_company as company, public_discovery
from trading_system.runtime.public_research import _directory_detail


def clock():
    return "2026-12-28T11:00:00-05:00"


def directory(kind, *lines, stamp="1228202610:01"):
    return "\r\n".join([symbol_status._HEADERS[kind], *lines,
                        "File Creation Time: " + stamp + "|||||||", ""]).encode()


class PublicCompany(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()

        def transaction(key, name):
            return {"Award ID": key, "generated_internal_id": f"CONT_AWD_{key}_00_NONE",
                    "Awarding Agency": "Agency " + key, "Recipient Name": name,
                    "Recipient UEI": "TEST" + key, "Action Date": "2026-12-10",
                    "Transaction Amount": 50, "Mod": "0", "Transaction Description": "Test contract",
                    "NAICS": {"code": "999999", "description": "TEST SUBSECTOR"}}

        self.rows = [transaction("A", "TEST LANTERN CORP"), transaction("B", "Test Sky Services, LLC"),
                     transaction("C", "The Test Lantern Corporation")]
        self.proposal = public_discovery.collect(
            self.home, clock=clock, fetch=lambda query: canonical(
                dict(results=self.rows if query["order"] == "desc" else [],
                     page_metadata=dict(page=1, hasNext=False))))
        self.files = {
            company._URLS["listed"]: directory(
                "listed", "TLA|Test Lantern Corporation (The) - Class A Common Stock|Q|N|N|100|N|N",
                "ETF|Test Sky Services LLC - Common Stock|Q|N|N|100|Y|N",
                "TST|Test Sky Services LLC - Common Stock|Q|Y|N|100|N|N"),
            company._URLS["other"]: directory("other", "SKY|Test Sky Inc. Common Stock|N|SKY|N|100|N|SKY")
        }
        self.award = self.rows[1]["generated_internal_id"]
        self.detail = dict(generated_unique_award_id=self.award,
                           recipient=dict(recipient_name="Test Sky Services LLC", recipient_uei="TESTB",
                                          parent_recipient_name="Test Sky, Inc.", parent_recipient_uei="PARENT"))

    def collect(self):
        self.files[company._AWARD + self.award + "/"] = canonical(self.detail)
        return company.collect(self.home, self.proposal, clock=clock, fetch=self.files.__getitem__)

    def test_supplier_and_official_parent_distinct_no_ranking(self):
        result = self.collect()
        self.assertTrue(company.verify(self.home, self.proposal, result))
        self.assertEqual(result["directory_at"], "2026-12-28T10:01:00-05:00")
        self.assertEqual(result["directory_observed_at"], clock())
        self.assertEqual(self.collect(), result)
        self.assertEqual(result["coverage"]["excluded"], {"ETF": 1, "TEST_ISSUE": 1})
        self.assertEqual(result["coverage"]["matched_contracts"], 3)
        parent, direct = result["companies"]
        self.assertEqual([parent["symbol"], direct["symbol"]], ["SKY", "TLA"])
        self.assertEqual(parent["evidence"][0]["match"], "parent_name")
        self.assertTrue(all(v is None for v in parent["scores"].values()))
        self.assertEqual(len(direct["evidence"]), 2)
        self.assertEqual(direct["scores"]["demand_fit"], 2)
        self.assertEqual(direct["covered_weight"], .20)
        self.assertIsNone(direct["total"])
        self.assertIsNone(direct["rank"])
        self.assertEqual(direct["tradability"], "unknown")

    def test_unverified_parent_is_not_a_name_match(self):
        for field in ("recipient_uei", "recipient_name"):
            self.detail["recipient"][field] = "Different"
            result = self.collect()
            self.assertEqual([c["symbol"] for c in result["companies"]], ["TLA"])
            self.assertEqual(result["coverage"]["unmatched"], 1)

    def test_indirect_awards_do_not_change_a_direct_company_scope(self):
        self.detail["recipient"]["parent_recipient_name"] = "Test Lantern Corp"
        result = self.collect()
        self.assertTrue(company.verify(self.home, self.proposal, result))
        self.assertEqual(len(result["companies"]), 1)
        proposal = copy.deepcopy(self.proposal)
        row = result["companies"][0]
        more = next(e for e in row["evidence"] if e["match"] == "parent_name")
        extra = company.ref(["other sector", more["ref"]])
        destination = proposal["directions"][0]
        indirect = next(e for e in destination["evidence"] if e["ref"] == more["ref"])
        destination["evidence"].remove(indirect)
        proposal["directions"].append(dict(ref=extra, evidence=[indirect]))
        row["directions"].append(extra)
        more["direction"] = row["direction"] = extra
        before = copy.deepcopy(result)
        direct, indirect = company.choice_rows(proposal, result)
        self.assertEqual(direct[0]["directions"], [destination["ref"]])
        self.assertEqual(direct[0]["direction"], destination["ref"])
        self.assertEqual([e["match"] for e in direct[0]["evidence"]], ["supplier_name"] * 2)
        self.assertNotIn(more["ref"], direct[0]["reasons"]["demand_fit"]["article_refs"])
        self.assertEqual(indirect[0]["evidence"], [more])
        self.assertEqual(result, before)

    def test_parent_only_or_inconsistent_identity_never_enables_a_choice(self):
        self.files[company._URLS["listed"]] = directory(
            "listed", "ALT|Unrelated Assets - Common Stock|Q|N|N|100|N|N")
        result = self.collect()
        self.assertTrue(company.verify(self.home, self.proposal, result))
        direct, pending = company.choice_rows(self.proposal, result)
        self.assertFalse(direct)
        self.assertEqual([r["symbol"] for r in pending], ["SKY"])
        e = result["companies"][0]["evidence"][0]
        e["match"] = "supplier_name"
        self.assertFalse(company.choice_rows(self.proposal, result)[0])
        e["parent"] = None
        self.assertFalse(company.choice_rows(self.proposal, result)[0])
        e["supplier"] = result["companies"][0]["name"]
        with self.assertRaisesRegex(ValueError, "PUBLIC_EVIDENCE"):
            company.choice_rows(self.proposal, result)

    def test_missing_or_inconsistent_pair(self):
        url = company._URLS["other"]
        self.files[url] = directory("other", "SKY|Test Sky Inc. Common Stock|N|SKY|N|100|N|SKY",
                                    stamp="1228202610:02")
        mismatched = self.collect()
        self.assertEqual(mismatched["status"], "directory_unavailable")
        self.assertTrue(company.verify(self.home, self.proposal, mismatched, unavailable=True))
        self.assertEqual(len({r["generated_at"] for r in mismatched["sources"]}), 2)
        self.assertIn("生成时间不一致", _directory_detail(mismatched)[0])
        del self.files[url]
        result = self.collect()
        self.assertEqual(result["companies"], [])
        self.assertTrue(company.verify(self.home, self.proposal, result, unavailable=True))
        self.assertIn("未取得两份", _directory_detail(result)[0])
        self.assertEqual(result["sources"][1]["error"], "TRANSPORT")
        self.assertNotIn("generated_at", result["sources"][1])
        self.assertFalse(company.verify(self.home, self.proposal, result))

    def test_refused_files_keep_the_two_clocks_without_relaxing_screening(self):
        url = company._URLS["listed"]
        original = self.files[url]
        for stamp, reason in ((b"1227202623:35", "DIRECTORY_PREVIOUS_DAY"),
                              (b"1228202608:59", "DIRECTORY_STALE"),
                              (b"1228202611:01", "DIRECTORY_FUTURE"),
                              (b"missing", "DIRECTORY_FOOTER")):
            with self.subTest(stamp=stamp):
                self.files[url] = original.replace(b"1228202610:01", stamp)
                rejected = self.collect()
                self.assertTrue(company.verify(self.home, self.proposal, rejected, unavailable=True))
                self.assertFalse(company.verify(self.home, self.proposal, rejected))
                self.assertIsNone(rejected["directory_at"])
                self.assertEqual(rejected["companies"], [])
                source = rejected["sources"][0]
                self.assertEqual(source["observed_at"], clock())
                self.assertEqual(source["error"], reason)
                self.assertEqual("generated_at" in source, reason != "DIRECTORY_FOOTER")
                with self.assertRaises(ValueError):
                    company._read_directory("listed", self.files[url], clock())
        path = self.home / "companies" / source["sha256"]
        path.write_bytes(original)
        self.assertFalse(company.verify(self.home, self.proposal, rejected, unavailable=True))

    def test_ambiguous_class_does_not_auto_select(self):
        self.files[company._URLS["listed"]] = directory(
            "listed", "AAA|Test Lantern Corporation - Class A Common Stock|Q|N|N|100|N|N",
            "BBB|Test Lantern Corporation - Class B Common Stock|Q|N|N|100|N|N")
        result = self.collect()
        self.assertEqual([c["symbol"] for c in result["companies"]], ["SKY"])
        self.assertEqual({row["reason"] for row in result["unresolved"]}, {"AMBIGUOUS"})

    def test_version_tamper_and_missing_original(self):
        result = self.collect()
        changed = copy.deepcopy(self.proposal)
        changed["directions"][0]["evidence"][0]["supplier"] = "Another supplier"
        with self.assertRaisesRegex(ValueError, "PUBLIC_PROPOSAL"):
            company.collect(self.home, changed, clock=clock, fetch=lambda _: self.fail("network"))
        altered = copy.deepcopy(result)
        altered["companies"][0]["symbol"] = "BAD"
        self.assertFalse(company.verify(self.home, self.proposal, altered))
        path = self.home / "companies" / result["sources"][0]["sha256"]
        path.write_bytes(b"changed")
        self.assertFalse(company.verify(self.home, self.proposal, result))

    def test_rehashed_products_cannot_change_evidence_or_directions(self):
        result = self.collect()
        for key, value in (("directions", ["f" * 64]), ("symbol", "BAD"), ("evidence", [])):
            altered = copy.deepcopy(result)
            altered.pop("version")
            altered["companies"][0][key] = value
            version = company.ref(altered)
            with symbol_status._vault(self.home / "companies") as fd:
                symbol_status._save(fd, version + ".json", canonical(altered))
            self.assertFalse(company.verify(self.home, self.proposal, dict(altered, version=version)))
