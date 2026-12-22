"""Routing and refusal probes only. No source scans or real approvals asserted."""
from dataclasses import replace
from unittest import TestCase

from trading_system.core import canonical, digest
from trading_system.coverage import reconcile_sources, _scan
from trading_system.intake import EvidenceIndex
from trading_system.triage import Finding, Target


class SourceRows(TestCase):
    def setUp(self):
        self.a = Target("a", "p", "c", "s", "x")
        self.b = replace(self.a, origin="b", channel="d", fallback_for="a")
        stamp = "2000-01-01T00:00:00Z"
        index = EvidenceIndex([], cutoff=stamp, frozen_at=stamp, verified_bodies=(),
                              conflicts=(), authorized_sources=())
        self.kw = dict(plan=[self.a], approved=[self.a], as_of=stamp, run_id="r",
                       list_version="v", target_session=stamp[:10], evidence=index,
                       coverage_windows=[dict(start_at=stamp, end_at=stamp, scope="u")],
                       registrations={}, scans={})

    def run_rows(self, *rows, **updates):
        return reconcile_sources(rows, **{**self.kw, **updates})

    def test_not_approved_and_not_attempted(self):
        result = self.run_rows(Finding(self.a, "not_approved"), approved=[])
        self.assertTrue(result.intact())
        self.assertFalse(result.complete)
        self.assertIn("NOT_APPROVED", result.blockers)
        self.assertEqual(result.quality[0]["state"], "not_approved")
        self.assertEqual(result.quality[0]["channel"], self.a.channel)
        self.assertIsNone(result.delivery[0]["actual_channel"])
        self.assertEqual(result.delivery[0]["article_count"], 0)
        result.delivery[0]["article_count"] = 1
        self.assertFalse(result.intact())
        for row in (Finding(self.a, "not_approved", attempt=1),
                    Finding(self.a, "gap", attempt=1)):
            with self.assertRaises(ValueError):
                self.run_rows(row, approved=[])

    def test_attempted_fallback_cannot_replace_primary(self):
        primary = Finding(self.a, "gap", attempt=1, reason="SOURCE_TIMEOUT")
        opts = dict(plan=[self.a, self.b], approved=[self.a, self.b])
        result = self.run_rows(primary, Finding(self.b, "not_dispatched"), **opts)
        self.assertEqual(len(result.delivery), 1)
        result = self.run_rows(primary, Finding(self.b, "awaiting_registration", "b", 1,
                                                 record_ref="z"), **opts)
        self.assertFalse(result.complete)
        self.assertEqual([r["fallback"] for r in result.delivery], [False, True])
        self.assertEqual([r["actual_channel"] for r in result.delivery], ["c", "d"])
        self.assertIn("REGISTRATION_UNVERIFIED", result.blockers)
        self.assertIn("SOURCE_TIMEOUT", result.delivery[0]["missing_reasons"])
        self.assertIn("SCAN_UNVERIFIED", result.blockers)
        self.assertTrue(all(not row["article_count"] for row in result.delivery))

    def test_no_invented_registration_or_empty_claim(self):
        read = Finding(self.a, "awaiting_registration", "a", 1, record_ref="x")
        result = self.run_rows(read, registrations={"x": ()})
        self.assertFalse(result.complete)
        self.assertFalse(result.article_refs or result.evidence_refs)
        with self.assertRaisesRegex(ValueError, "NO_BOUND_REGISTRATION"):
            self.run_rows(read, registrations={"x": [("r", "e", "p")]})
        with self.assertRaisesRegex(ValueError, "QUARANTINE"):
            self.run_rows(replace(read, state="gap"))
        with self.assertRaises(ValueError):
            self.run_rows()
        with self.assertRaises(ValueError):
            self.run_rows(read, read)

    def test_receipt_belongs_to_one_shared_read(self):
        b = replace(self.a, origin="b")
        opts = dict(plan=[self.a, b], approved=[self.a, b], registrations={"x": ()})
        primary = Finding(self.a, "awaiting_registration", "a", 1, record_ref="x")
        shared = replace(primary, target=b)
        result = self.run_rows(primary, shared, **opts)
        self.assertIn("SCAN_UNVERIFIED", result.blockers)
        for bad in (replace(shared, leader="b"), replace(shared, leader=""),
                    replace(shared, record_ref="y")):
            with self.assertRaisesRegex(ValueError, "RECEIPT_GROUP"):
                self.run_rows(primary, bad, **opts)

    def test_scan_scope_and_pin(self):
        raw = canonical({"scope": "a", "complete": True})
        with self.assertRaisesRegex(ValueError, "SCAN_SCOPE"):
            _scan((raw, digest(raw)), {"scope": "b"})
        with self.assertRaisesRegex(ValueError, "SCAN_HASH"):
            _scan((raw, digest(raw + b" ")), {"scope": "a"})
        self.assertFalse(_scan(None, {}))

    def test_refuse_indistinguishable_primary_rows(self):
        other = replace(self.b, fallback_for=None)
        with self.assertRaisesRegex(ValueError, "AMBIGUOUS_PROJECTION"):
            self.run_rows(Finding(self.a, "queued"), Finding(other, "queued"),
                          plan=[self.a, other], approved=[self.a, other])
