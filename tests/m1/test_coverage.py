"""Routing and refusal probes only. No source scans or real approvals asserted."""
from dataclasses import replace
from unittest import TestCase

from trading_system.core import canonical, digest
from trading_system.coverage import reconcile_sources, _inputs_hash, _scan
from trading_system.intake import EvidenceIndex
from trading_system.triage import Finding, Target


class SourceRows(TestCase):
    def setUp(self):
        self.a = Target("a", "p", "c", "s", "x", screen_ref="screen")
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

    def empty_receipts(self, *rows, suffix=b""):
        # Opaque routing tokens only. A byte change does not change this projection.
        by_source = {}
        for f in rows:
            by_source.setdefault((f.target.publisher, f.target.channel), []).append(f)
        scans = {}
        for key, group in by_source.items():
            scope = {k: self.kw[k] for k in ("run_id", "as_of", "target_session", "list_version")}
            raw = canonical(dict(scope, complete=True, publisher=key[0], channel=key[1],
                                 windows_hash=digest(canonical(self.kw["coverage_windows"])),
                                 fallback=group[0].target.fallback_for is not None,
                                 origins=sorted(f.target.origin for f in group),
                                 record_refs=sorted({f.record_ref for f in group}),
                                 article_refs=[])) + suffix
            scans[key] = raw, digest(raw)
        return dict(scans=scans, registrations={f.record_ref: () for f in rows})

    def test_table_and_clock_faults_stay_distinct_without_provider_details(self):
        for code in ("INVALID_CLOCK", "FIELD_PERMISSION", "DOCUMENT_READ", "ORIGINAL_MISMATCH",
                     "DOCUMENT_CONFLICT", "TABLE_INCOMPLETE", "private"):
            row = Finding(self.a, "gap", "a", 1, reason=code)
            result = self.run_rows(row)
            expected = "GAP" if code == "private" else code
            self.assertEqual(set(result.blockers), {"SCAN_UNVERIFIED", expected})
            self.assertFalse(result.evidence_refs)
            self.assertEqual(result.delivery[0]["status"], "unavailable")
            self.assertNotIn("private", str(result.quality))

    def test_coverage_binds_intent_actual_attempt_and_original_scan_bytes(self):
        def one(t, record="x", attempt=1, suffix=b""):
            row = Finding(t, "awaiting_registration", t.origin, attempt, record_ref=record)
            return self.run_rows(row, plan=[t], approved=[t],
                                 **self.empty_receipts(row, suffix=suffix))

        cases = [one(self.a), one(replace(self.a, origin="b"), record="y"),
                 one(replace(self.a, state_ref="s2")), one(self.a, attempt=2),
                 one(self.a, suffix=b" "), one(replace(self.a, version_ref="v")),
                 one(replace(self.a, query="q")), one(replace(self.a, screen_ref="w"))]
        self.assertTrue(all(r.complete and r.quality == cases[0].quality
                            and r.delivery == cases[0].delivery for r in cases))
        self.assertEqual(len({r.fingerprint for r in cases}), len(cases))
        changed = replace(cases[0], inputs_hash=cases[1].inputs_hash)
        self.assertFalse(changed.intact())
        with self.assertRaisesRegex(ValueError, "COVERAGE_CHANGED"):
            _ = changed.fingerprint

    def test_bind_plan_order_but_not_map_or_outcome_enumeration(self):
        other = replace(self.a, origin="b", publisher="p2")
        plan = (self.a, other)
        a = Finding(self.a, "awaiting_registration", "a", 1, record_ref="x")
        b = Finding(other, "awaiting_registration", "b", 1, record_ref="y")
        opts = self.empty_receipts(a, b)
        result = self.run_rows(a, b, plan=plan, approved=plan, **opts)
        shuffled = {k: dict(reversed(v.items())) for k, v in opts.items()}
        for k in shuffled["registrations"]:
            shuffled["registrations"][k] = iter(())
        reordered = reconcile_sources(iter((b, a)), **{**self.kw, **shuffled,
                                                      "plan": iter(plan), "approved": reversed(plan)})
        self.assertEqual(result.fingerprint, reordered.fingerprint)
        swapped = self.run_rows(a, b, plan=reversed(plan), approved=plan, **opts)
        self.assertNotEqual(result.fingerprint, swapped.fingerprint)

    def test_bind_shared_read_owner_and_unattempted_fallback(self):
        b = replace(self.a, origin="b")
        a = Finding(self.a, "awaiting_registration", "a", 1, record_ref="x")
        shared = replace(a, target=b)
        plan = [self.a, b]
        opts = dict(plan=plan, approved=plan, **self.empty_receipts(a, shared))
        result = self.run_rows(a, shared, **opts)
        changed = self.run_rows(replace(a, leader="b"), replace(shared, leader="b"), **opts)
        self.assertTrue(result.complete and changed.complete)
        self.assertNotEqual(result.fingerprint, changed.fingerprint)
        fallback = replace(self.b, origin="c")
        plan = [*plan, fallback]
        allowed = self.run_rows(a, shared, Finding(fallback, "not_dispatched"),
                                **{**opts, "plan": plan, "approved": plan})
        denied = self.run_rows(a, shared, Finding(fallback, "not_approved"),
                               **{**opts, "plan": plan})
        self.assertTrue(allowed.complete and denied.complete)
        self.assertEqual(result.delivery, denied.delivery)
        self.assertEqual(len({result.fingerprint, allowed.fingerprint, denied.fingerprint}), 3)

    def test_digest_distinguishes_missing_empty_and_which_source_owns_each_pin(self):
        row = Finding(self.a, "awaiting_registration", "a", 1, record_ref="x")
        empty = self.run_rows(row, registrations={"x": ()})
        self.assertNotEqual(empty.inputs_hash, self.run_rows(row).inputs_hash)

        # Test only the digest projection, without inventing an article or a release.
        def project(records):
            return _inputs_hash((row,), (self.a,), {}, records)

        a, b = ("a", "e", "p"), ("b", "f", "q")
        original = project({"x": [a, b], "y": []})
        self.assertEqual(original, project({"y": [], "x": [b, a]}))
        self.assertNotEqual(original, project({"x": [a], "y": [b]}))
        for i in range(3):
            changed = (*a[:i], "z", *a[i+1:])
            self.assertNotEqual(original, project({"x": [changed, b], "y": []}))

    def test_bind_entire_index_and_history_without_expanding_article_scope(self):
        row = Finding(self.a, "awaiting_registration", "a", 1, record_ref="x")
        result = self.run_rows(row, **self.empty_receipts(row))
        index, cutoff = self.kw["evidence"], self.kw["as_of"]
        self.assertEqual(result.evidence_hash, index.fingerprint(cutoff))
        self.assertEqual(result.history_refs, index.history(cutoff))
        self.assertFalse(replace(result, evidence_hash=digest(b"")).intact())
        self.assertFalse(replace(result, history_refs=frozenset({"a"})).intact())
        self.assertFalse(result.evidence_refs or result.article_refs or result.preview_refs)

    def test_reject_wrong_container_as_empty_registration(self):
        read = Finding(self.a, "awaiting_registration", "a", 1, record_ref="x")
        opts = self.empty_receipts(read)
        for invalid in ("", b"", bytearray(), {}, None):
            with self.assertRaisesRegex(ValueError, "REGISTRATION_LIST"):
                self.run_rows(read, scans=opts["scans"], registrations={"x": invalid})

    def test_fallback_parent_and_every_unattempted_receipt_checked_before_filter(self):
        other = replace(self.a, origin="c")
        standby = replace(self.b, origin="d", fallback_for="c")
        plan = (self.a, self.b, other, standby)
        primary = Finding(self.a, "gap", "a", 1, reason="NOT_FOUND")
        backup = Finding(self.b, "awaiting_registration", "b", 1, record_ref="x")
        alias = replace(primary, target=other)
        shared = replace(backup, target=standby)
        opts = dict(plan=plan, approved=plan, **self.empty_receipts(backup, shared))
        result = self.run_rows(primary, backup, alias, shared, **opts)
        self.assertIn("NOT_FOUND", result.blockers)
        self.assertEqual(result.delivery[1]["status"], "complete")
        unused = Finding(standby, "not_dispatched")
        opts.update(self.empty_receipts(backup))
        for bad in (replace(unused, record_ref="x"), replace(unused, state="awaiting_registration")):
            with self.assertRaisesRegex(ValueError, "FALLBACK_NOT_ATTEMPTED"):
                self.run_rows(primary, backup, alias, bad, **opts)
        read = replace(backup, target=self.a, leader="a", record_ref="y")
        for parent in (read, replace(primary, state="retry"), replace(primary, attempt=0)):
            with self.assertRaisesRegex(ValueError, "FALLBACK_PARENT"):
                self.run_rows(parent, backup, alias, unused, **opts)
        result = self.run_rows(Finding(self.a, "missing"), Finding(self.b, "not_dispatched"),
                               plan=[self.a, self.b], approved=[self.a, self.b])
        self.assertIn("MISSING", result.blockers)
        self.assertEqual(len(result.delivery), 1)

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

    def test_shared_read_must_match_original_queue_identity(self):
        def verify(first, second, attempt=1):
            a = Finding(first, "awaiting_registration", first.origin, 1, record_ref="x")
            b = replace(a, target=second, attempt=attempt)
            return self.run_rows(a, b, plan=[first, second], approved=[first, second],
                                 **self.empty_receipts(a, b))

        second = replace(self.a, origin="b")
        self.assertTrue(verify(self.a, second).complete)
        for delta in (dict(target_ref="y"), dict(version_ref="v"), dict(screen_ref="w"),
                      dict(query="q"), dict(state_ref="other"), dict(title="z")):
            with self.subTest(delta=delta), self.assertRaisesRegex(ValueError, "RECEIPT_GROUP"):
                verify(self.a, replace(second, **delta))
        with self.assertRaisesRegex(ValueError, "RECEIPT_GROUP"):
            verify(self.a, second, 2)
        with self.assertRaisesRegex(ValueError, "RECEIPT_GROUP"):
            verify(replace(self.a, screen_ref=None), replace(second, screen_ref=None))
        # A verified immutable revision may still serve separate screens.
        self.assertTrue(verify(replace(self.a, version_ref="v"),
                               replace(second, screen_ref="w", version_ref="v")).complete)

    def test_shared_fallback_must_follow_the_same_real_parent_group(self):
        other = replace(self.a, origin="c")
        standby = replace(self.b, origin="d", fallback_for="c")
        primary = Finding(self.a, "gap", "a", 1, reason="NOT_FOUND")
        alias = replace(primary, target=other)
        backup = Finding(self.b, "awaiting_registration", "b", 1, record_ref="x")
        shared = replace(backup, target=standby)
        for bad in (replace(alias, leader="c"), replace(alias, target=replace(other, target_ref="y")),
                    replace(alias, attempt=2), replace(alias, reason="UNAVAILABLE")):
            plan = [self.a, self.b, bad.target, standby]
            with self.assertRaisesRegex(ValueError, "RECEIPT_PARENT"):
                self.run_rows(primary, backup, bad, shared, plan=plan,
                              approved=plan, **self.empty_receipts(backup, shared))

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
