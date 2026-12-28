"""Offline Agent 1 probes. Synthetic contracts only, no running service or network."""
import copy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from trading_system.core import canonical
from trading_system.runtime.public_discovery import collect, verify


def transaction(key, agency, *, amount=50, day="2026-12-09", mod="0"):
    return {"Award ID": key, "generated_internal_id": f"CONT_AWD_{key}_00_NONE",
            "Awarding Agency": agency, "Recipient Name": "Supplier " + key,
            "Action Date": day, "Transaction Amount": amount, "Mod": mod,
            "Transaction Description": "Synthetic test contract",
            "NAICS": {"code": "999999", "description": "UNSEEN TEST SUBSECTOR"}}


class PublicDiscovery(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def collect(self, positive, negative=()):
        def fetch(query):
            self.assertEqual(set(query["filters"]), {"time_period", "award_type_codes"})
            self.assertEqual(query["filters"]["time_period"],
                             [{"start_date": "2026-12-08", "end_date": "2026-12-28"}])
            rows = positive if query["order"] == "desc" else negative
            return canonical(dict(results=rows, page_metadata=dict(page=1, hasNext=True)))

        return collect(self.home, fetch=fetch, clock=lambda: "2026-12-28T11:00:00-05:00")

    def test_unseeded_multiple_buyers_and_bound_receipts(self):
        a, b = transaction("ONE", "Buyer A"), transaction("TWO", "Buyer B")
        p = self.collect([a, b, a, transaction("ONE", "Buyer A", mod="2")])
        self.assertTrue(verify(self.home, p))
        self.assertEqual(p["coverage"]["duplicates"], 1)
        group, = p["directions"]
        self.assertEqual(group["segment"], "UNSEEN TEST SUBSECTOR")
        self.assertEqual(len(group["evidence"]), 2)
        self.assertIsNone(group["evidence"][0]["published_at"])
        self.assertEqual(group["evidence"][0]["observed_at"], p["at"])
        altered = copy.deepcopy(p)
        altered["directions"][0]["evidence"][0]["supplier"] = "Another issuer"
        self.assertFalse(verify(self.home, altered))
        (self.home / (p["receipts"][0]["sha256"] + ".json")).write_bytes(b"{}")
        self.assertFalse(verify(self.home, p))

    def test_single_buyer_revision_reduction_and_dates_never_force_a_trend(self):
        a, b = transaction("ONE", "Buyer A"), transaction("TWO", "Buyer B")
        malformed = dict(b, generated_internal_id="https://invalid.example")
        for other in ([a, transaction("THREE", "Buyer A")],
                      [b, dict(b, Mod="0", **{"Transaction Amount": 99})],
                      [dict(b, **{"Action Date": "2026-12-07"}), malformed, None,
                       dict(b, **{"Action Date": "2026-12-29"})]):
            self.assertFalse(self.collect([a] + other)["directions"])
        cut = transaction("TWO", "Buyer B", mod="1", amount=-10)
        self.assertFalse(self.collect([a, b], [cut])["directions"])
        p = self.collect([a, b, transaction("THREE", "Buyer C")], [cut])
        self.assertEqual(p["directions"][0]["counterevidence"][0]["buyer"], "Buyer B")

    def test_missing_reductions_preserves_receipt_without_handoff(self):
        def fetch(query):
            if query["order"] == "asc":
                raise ValueError("SOURCE_TLS")
            return canonical(dict(results=[transaction("ONE", "A"), transaction("TWO", "B")],
                                  page_metadata=dict(page=1, hasNext=True)))

        p = collect(self.home, fetch=fetch, clock=lambda: "2026-12-28T11:00:00-05:00")
        self.assertFalse(p["directions"])
        self.assertEqual(p["coverage"]["contracts"], 2)
        self.assertIn("asc/SOURCE_TLS", p["gaps"])

    def test_unavailable_sources_do_not_claim_empty_market(self):
        def unavailable(query):
            raise ValueError("private diagnostic")

        p = collect(self.home, fetch=unavailable)
        self.assertFalse(verify(self.home, p))
        self.assertEqual(p["directions"], [])
        self.assertIn("desc/SOURCE_ERROR", p["gaps"])
        self.assertNotIn("private diagnostic", str(p))
