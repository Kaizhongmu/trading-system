"""Anonymous statement bytes exercise live work tickets, never business data."""
from dataclasses import replace
import json
import unittest

from trading_system.core import digest
from trading_system.search_batch import Receipt, SearchBatch

if __package__:
    from .test_statements import DOC, KEY, RAW, REQUEST, SECOND, TARGET
else:
    from test_statements import DOC, KEY, RAW, REQUEST, SECOND, TARGET


OTHER = RAW + b" "
ALIAS = replace(REQUEST, target=replace(TARGET, origin="alias", query="q"))
CHANGED = replace(ALIAS, document=replace(DOC, sha256=digest(OTHER)))
LATER = replace(REQUEST, target=replace(TARGET, origin="later", query="Q"))


class DocumentPinTests(unittest.TestCase):
    def setUp(self):
        self.reads = []
        self.extractions = []

    def batch(self, *targets, started=True):
        starts = {t.publisher: 10 for t in targets} if started else {}
        return SearchBatch.from_sheet(targets, approved=targets, source_started=starts,
                                      batch_started=0, batch_seconds=3600, source_seconds=300,
                                      retries=1, ax_window_ref=None, ax_tab_ref=None, clock=lambda: 11)

    def inspect(self, batch, step, *requests, original=DOC, receipt="r", raw=RAW):
        def read(positions):
            self.reads.append(positions)
            return original, receipt, raw

        def extract(data):
            self.extractions.append(data)
            return [KEY, SECOND.cell]

        result = batch.inspect_fields(step, requests=requests, approved=tuple(reversed(requests)),
                                      read=read, extract=extract)
        self.assertFalse(result["delivered"] or result["coverage_verified"])
        self.assertNotIn("private", json.dumps(result))
        return result

    def test_independent_receipts_with_conflicting_digests_withdraw_entire_group(self):
        batch = self.batch(TARGET, CHANGED.target, SECOND.target, LATER.target)
        first = self.inspect(batch, batch.take(ax=False), REQUEST, SECOND)
        self.assertEqual(first["positions"], (0, 2))
        self.assertEqual(first["matches"], ((0,), (1,)))
        rows, report = batch.checkpoint()
        self.assertEqual(report["read_groups"], 1)
        self.assertEqual([rows[i].record_ref for i in (0, 2)], ["r", "r"])

        result = self.inspect(batch, batch.take(ax=False), CHANGED, original=CHANGED.document,
                              receipt="r2", raw=OTHER)
        self.assertEqual((result["status"], result["matches"]), ("DOCUMENT_CONFLICT", ()))
        self.assertEqual(self.reads, [(0, 2), (1,)])
        self.assertEqual(self.extractions, [RAW])
        for _ in range(2):
            rows, report = batch.checkpoint()
            self.assertEqual(report["read_groups"], 0)
            self.assertEqual([r.attempt for r in rows], [1, 1, 1, 0])
            self.assertTrue(all((r.state, r.reason, r.record_ref) ==
                                ("gap", "DOCUMENT_CONFLICT", None) for r in rows))
            self.assertIsNone(batch.take(ax=False))

    def test_dispute_also_stops_outstanding_reads_without_calling_either_provider(self):
        for ordinary in (True, False):
            self.reads.clear()
            self.extractions.clear()
            batch = self.batch(TARGET, CHANGED.target, LATER.target)
            first, later, outstanding = (batch.take(ax=False) for _ in range(3))
            self.inspect(batch, first, REQUEST)
            self.inspect(batch, later, CHANGED, original=CHANGED.document, receipt="r2", raw=OTHER)
            if ordinary:
                batch.advance(outstanding, observe=lambda: self.reads.append("unexpected"))
            else:
                held = self.inspect(batch, outstanding, LATER, receipt="r3")
                self.assertEqual(held["status"], "DOCUMENT_CONFLICT")
            self.assertEqual(self.reads, [(0,), (1,)])
            self.assertEqual(self.extractions, [RAW])
            self.assertEqual(batch.checkpoint()[1]["by_request"], {"gap": 3})

    def test_same_digest_allows_distinct_receipts_across_queries(self):
        batch = self.batch(TARGET, ALIAS.target)
        self.inspect(batch, batch.take(ax=False), REQUEST)
        self.inspect(batch, batch.take(ax=False), ALIAS, receipt="r2")
        rows, report = batch.checkpoint()
        self.assertEqual(report["read_groups"], 2)
        self.assertEqual([r.record_ref for r in rows], ["r", "r2"])

    def test_late_observed_revision_binds_aliases_before_or_after_a_dispute(self):
        unknown = replace(LATER.target, version_ref=None, screen_ref="screen")
        ordinary = (unknown, replace(unknown, origin="shared"),
                    replace(unknown, origin="distinct", query="other"))
        fields = (TARGET, CHANGED.target)
        for first in (True, False):
            with self.subTest(ordinary_first=first):
                batch = self.batch(*(ordinary + fields if first else fields + ordinary))
                for stage in (first, not first):
                    if stage:
                        shared = batch.take(ax=False)
                        self.assertEqual(len(shared.positions), 2)
                        batch.advance(shared, observe=lambda: Receipt("a", "d", "s", "v"))
                        batch.advance(batch.take(ax=False),
                                      observe=lambda: Receipt("b", "d", "s", "v2"))
                    else:
                        self.inspect(batch, batch.take(ax=False), REQUEST)
                        self.inspect(batch, batch.take(ax=False), CHANGED,
                                     original=CHANGED.document, receipt="r2", raw=OTHER)
                rows, report = batch.checkpoint()
                seen = {r.target.origin: (r.reason, r.record_ref) for r in rows}
                self.assertEqual(seen.pop("distinct"), (None, "b"))
                self.assertEqual(seen, dict.fromkeys(("later", "shared", "first", "alias"),
                                                     ("DOCUMENT_CONFLICT", None)))
                self.assertEqual(report["read_groups"], 1)

    def test_different_document_key_is_independent(self):
        for change in (dict(publisher="other"), dict(channel="other"),
                       dict(target_ref="other"), dict(version_ref="other")):
            separate = replace(CHANGED, target=replace(CHANGED.target, **change),
                               document=replace(CHANGED.document, **change))
            batch = self.batch(TARGET, separate.target)
            self.inspect(batch, batch.take(ax=False), REQUEST)
            result = self.inspect(batch, batch.take(ax=False), separate,
                                  original=separate.document, receipt="r2", raw=OTHER)
            self.assertEqual(result["status"], "inspected")
            self.assertEqual(batch.checkpoint()[1]["read_groups"], 2)

    def test_untrusted_conflicting_claim_cannot_poison_a_verified_version(self):
        for request, original, receipt, raw in (
                (CHANGED, CHANGED.document, "r2", RAW),  # bytes differ from manifest
                (ALIAS, CHANGED.document, "r2", OTHER),  # manifest not authorized
                (CHANGED, CHANGED.document, "r", OTHER)):  # receipt reused
            batch = self.batch(TARGET, ALIAS.target, LATER.target)
            self.inspect(batch, batch.take(ax=False), REQUEST)
            failed = self.inspect(batch, batch.take(ax=False), request, original=original,
                                  receipt=receipt, raw=raw)
            self.assertEqual(failed["status"], "ORIGINAL_MISMATCH")
            self.inspect(batch, batch.take(ax=False), LATER, receipt="r3")
            rows, report = batch.checkpoint()
            self.assertEqual(report["read_groups"], 2)
            self.assertEqual([r.record_ref for r in rows], ["r", None, "r3"])

    def test_verified_receipt_stays_reserved_when_table_fails(self):
        different = replace(ALIAS, target=replace(ALIAS.target, target_ref="other"),
                            document=replace(DOC, target_ref="other"))
        for request, raw in ((different, RAW), (CHANGED, OTHER)):
            with self.subTest(other_document=request is different):
                batch = self.batch(TARGET, request.target, LATER.target)
                step = batch.take(ax=False)
                inputs = dict(requests=(REQUEST,), approved=(REQUEST,),
                              read=lambda pos: (DOC, "r", RAW), extract=lambda data: [])
                self.assertEqual(batch.inspect_fields(step, **inputs)["status"], "TABLE_INCOMPLETE")
                with self.assertRaisesRegex(ValueError, "INVALID_STEP"):
                    batch.inspect_fields(step, **inputs)
                failed = self.inspect(batch, batch.take(ax=False), request,
                                      original=request.document, receipt="r", raw=raw)
                self.assertEqual(failed["status"], "ORIGINAL_MISMATCH")
                self.inspect(batch, batch.take(ax=False), LATER, receipt="r3")
                rows, report = batch.checkpoint()
                self.assertEqual([r.record_ref for r in rows], [None, None, "r3"])
                self.assertEqual(report["read_groups"], 1)

    def test_conflicting_original_also_consumes_receipt_on_ordinary_lane(self):
        different = replace(LATER.target, target_ref="other")
        batch = self.batch(TARGET, CHANGED.target, different)
        self.inspect(batch, batch.take(ax=False), REQUEST)
        result = self.inspect(batch, batch.take(ax=False), CHANGED,
                              original=CHANGED.document, receipt="r2", raw=OTHER)
        self.assertEqual(result["status"], "DOCUMENT_CONFLICT")
        batch.advance(batch.take(ax=False), observe=lambda: Receipt("r2", "other", "s", "v"))
        rows, report = batch.checkpoint()
        self.assertEqual(rows[-1].reason, "UNVERIFIED_RECEIPT")
        self.assertEqual(report["read_groups"], 0)

    def assert_ordinary_only(self, batch, step):
        with self.assertRaisesRegex(ValueError, "FIELD_LANE"):
            self.inspect(batch, step, REQUEST)
        self.assertFalse(self.reads or self.extractions)
        self.assertTrue(batch.ready(step))

    def test_missing_original_start_keeps_ordinary_ticket_intact(self):
        batch = self.batch(TARGET, started=False)
        step = batch.take(ax=False)
        self.assert_ordinary_only(batch, step)
        batch.advance(step, observe=lambda: Receipt("r", "d", "s", "v"))
        self.assertEqual(batch.checkpoint()[0][0].record_ref, "r")

    def test_primary_and_backup_keep_original_failure_and_release_rules(self):
        backup = replace(TARGET, channel="other", origin="backup", fallback_for=TARGET.origin)
        batch = self.batch(TARGET, backup)
        primary = batch.take(ax=False)
        self.assert_ordinary_only(batch, primary)
        self.assertIsNone(batch.take(ax=False))
        batch.fail(primary, "NOT_FOUND")
        fallback = batch.take(ax=False)
        self.assertEqual(fallback.positions, (1,))
        self.assert_ordinary_only(batch, fallback)
        batch.advance(fallback, observe=lambda: Receipt("r", "d", "s", "v"))
        rows, _ = batch.checkpoint()
        self.assertEqual((rows[0].reason, rows[1].record_ref), ("NOT_FOUND", "r"))
