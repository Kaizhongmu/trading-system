"""Opaque original bytes and locator identities only. No company records or amounts."""
from dataclasses import replace
import json
import unittest

from trading_system.core import digest
from trading_system.search_batch import Receipt, SearchBatch
from trading_system.statements import FieldRequest, SourceDocument
from trading_system.triage import Target

if __package__:
    from .test_statement_index import KEY
else:
    from test_statement_index import KEY


RAW = b"private-marker"
DOC = SourceDocument("i", "p", "web", "d", "v", "s", digest(RAW), "2024-04-01T04:00:00Z",
                     "2024-04-02T09:00:00-04:00")
TARGET = Target("first", "p", "web", "s", "d", version_ref="v")
REQUEST = FieldRequest(TARGET, DOC, KEY, "2024-04-02T13:00:00Z")
SECOND = replace(REQUEST, target=replace(TARGET, origin="second"),
                 cell=replace(KEY, column_ref="other"))


class Statements(unittest.TestCase):
    def setUp(self):
        self.now = 11
        self.calls = []
        self.opts = dict(source_started={"p": 10}, batch_started=0, source_seconds=300,
                         batch_seconds=3600, retries=1, clock=lambda: self.now,
                         ax_window_ref=None, ax_tab_ref=None)

    def batch(self, *requests, **changes):
        targets = [r.target for r in requests or (REQUEST,)]
        return SearchBatch.from_sheet(targets, approved=targets, **(self.opts | changes))

    def inspect(self, batch, step, *fields, **changes):
        def read(indices):
            self.calls.append(("read", indices))
            return DOC, "private-record", RAW

        def extract(raw):
            self.calls.append(("extract", raw == RAW))
            return (KEY,)

        fields = fields or (REQUEST,)
        options = dict(requests=fields, approved=tuple(reversed(fields)), read=read, extract=extract)
        report = batch.inspect_fields(step, **(options | changes))
        self.assertNotIn("private", json.dumps(report))
        self.assertFalse(report["delivered"] or report["coverage_verified"])
        with self.assertRaisesRegex(ValueError, "INVALID_STEP"):
            batch.inspect_fields(step, **options)
        return report

    def test_fiscal_day_and_real_availability_use_separate_boundaries(self):
        # At midnight UTC, the Eastern date can still be the day before.
        with self.assertRaisesRegex(ValueError, "FIELD_CLOCK"):
            replace(REQUEST, document=replace(DOC, disclosed_at="2024-03-31T00:00:00Z"))
        with self.assertRaisesRegex(ValueError, "FIELD_CLOCK"):
            replace(REQUEST, as_of="2024-04-02T12:59:59.999999Z")
        with self.assertRaisesRegex(ValueError, "DOCUMENT_CLOCK"):
            replace(DOC, available_at="2024-04-01T03:59:59.999999Z")
        self.assertEqual(replace(REQUEST, as_of=DOC.available_at).cell, KEY)

    def test_only_bound_scoped_historical_originals(self):
        for delta in (dict(channel="apple_news"), dict(issuer_ref=""), dict(sha256="v"),
                      dict(version_ref=None), dict(disclosed_at="2024-04-01")):
            with self.assertRaises(ValueError):
                replace(DOC, **delta)
        for delta in (dict(channel="q"), dict(state_ref="t"), dict(target_ref="other"),
                      dict(fallback_for="x"), dict(version_ref=None), dict(publisher="other")):
            with self.assertRaises(ValueError):
                replace(REQUEST, target=replace(TARGET, **delta))
        with self.assertRaises(ValueError):
            replace(REQUEST, cell=replace(KEY, issuer_ref="other"))

    def test_field_approval_and_exact_read_order_before_access(self):
        mixed = replace(SECOND, document=replace(DOC, sha256=digest(b"other")))
        later = replace(SECOND, as_of="2024-04-03T00:00:00Z")
        for fields, approved in (((REQUEST, SECOND), (REQUEST,)), ((REQUEST, SECOND), (REQUEST, mixed)),
                                 ((REQUEST, SECOND), (REQUEST, replace(SECOND, cell=KEY))),
                                 ((REQUEST, mixed), (REQUEST, mixed)), ((REQUEST, later), (REQUEST, later)),
                                 ((SECOND, REQUEST), (SECOND, REQUEST))):
            batch = self.batch(REQUEST, SECOND)
            result = self.inspect(batch, batch.take(ax=False), *fields, approved=approved)
            self.assertFalse(result["matches"])
            self.assertEqual(batch.checkpoint()[1]["by_request"], {"gap": 2})
        self.assertFalse(self.calls)

    def test_unauthorized_or_changed_original_never_reaches_extractor(self):
        for observation in ((DOC, "r", RAW + b" "), (replace(DOC, issuer_ref="other"), "r", RAW),
                            (replace(DOC, version_ref="other"), "r", RAW), (DOC, "", RAW),
                            (DOC, "r", bytearray(RAW)), (DOC, "r", RAW, "extra"), (None, "r", RAW)):
            batch = self.batch()
            result = self.inspect(batch, batch.take(ax=False), read=lambda i: observation)
            self.assertEqual(result["matches"], ())
            self.assertIsNone(batch.checkpoint()[0][0].record_ref)
        self.assertFalse(self.calls)

    def test_old_lane_does_not_timestamp_interrupted_rows_or_release_previous_reads(self):
        for stage in ("read", "extract", "stream"):
            with self.subTest(stage=stage):
                self.setUp()
                interrupted = False
                later = []

                def clock():
                    if interrupted:
                        later.append(1)
                        raise RuntimeError
                    return self.now

                def visit(part):
                    nonlocal interrupted
                    if part == stage:
                        interrupted = True
                        raise KeyboardInterrupt

                def read(_):
                    visit("read")
                    return DOC, "record", RAW

                def extract(_):
                    visit("extract")
                    return cells()

                def cells():
                    yield KEY
                    visit("stream")

                batch = self.batch(clock=clock)
                step = batch.take(ax=False)
                with self.assertRaises(KeyboardInterrupt):
                    batch.inspect_fields(step, requests=(REQUEST,), approved=[REQUEST],
                                         read=read, extract=extract)
                with self.assertRaisesRegex(ValueError, "INVALID_CLOCK"):
                    batch.field_inputs(as_of=REQUEST.as_of)
                self.assertFalse(later)

    def test_late_failure_or_empty_document_cannot_publish_prefix(self):
        def stream():
            yield KEY
            raise RuntimeError("private-failure")
        for rows in (stream(), [KEY, {}], [], None, {KEY}):
            batch = self.batch()
            result = self.inspect(batch, batch.take(ax=False), extract=lambda raw: rows)
            self.assertEqual((result["matches"], result["missing"], result["ambiguous"]), ((), (), ()))
            self.assertEqual(batch.checkpoint()[0][0].state, "gap")

    def test_original_receipt_not_evidence_for_a_missing_or_ambiguous_cell(self):
        batch = self.batch(REQUEST, SECOND)
        result = self.inspect(batch, batch.take(ax=False), REQUEST, SECOND,
                              extract=lambda raw: [KEY, replace(KEY, unit="U"), KEY])
        self.assertEqual((result["status"], result["matches"]), ("inspected", ((0, 2), ())))
        self.assertEqual((result["missing"], result["ambiguous"]), ((1,), (0,)))
        self.assertEqual(batch.checkpoint()[1]["read_groups"], 1)

    def test_no_record_borrowed_from_a_previous_read(self):
        extra = replace(REQUEST, target=replace(TARGET, origin="other", query="q"))
        for ordinary_first in (False, True):
            batch = self.batch(REQUEST, extra)
            step = batch.take(ax=False)
            if ordinary_first:
                batch.advance(step, observe=lambda: Receipt("private-record", "d", "s", "v"))
                result = self.inspect(batch, batch.take(ax=False), extra)
                self.assertFalse(result["matches"])
            else:
                self.assertEqual(self.inspect(batch, step)["status"], "inspected")
                batch.advance(batch.take(ax=False), observe=lambda: Receipt("private-record", "d", "s", "v"))
            self.assertEqual([r.state for r in batch.checkpoint()[0]], ["awaiting_registration", "gap"])

    def test_source_deadline_covers_reader_extractor_and_iterator(self):
        for stage in ("before", "read", "extract", "row", "last"):
            self.now = 11
            visited = []
            batch = self.batch()
            step = batch.take(ax=False)

            def tick(name):
                visited.append(name)
                if name == stage:
                    self.now = 310

            def read(positions):
                tick("read")
                return DOC, "r", RAW

            def stream():
                tick("row")
                yield KEY
                tick("last")

            def extract(raw):
                tick("extract")
                return stream()

            tick("before")
            result = self.inspect(batch, step, read=read, extract=extract)
            self.assertEqual(result["status"], "SOURCE_TIMEOUT")
            self.assertFalse(result["matches"])
            self.assertEqual(visited[-1], stage)
            self.assertIsNone(batch.checkpoint()[0][0].record_ref)

    def test_original_positions_keep_their_place_across_groups_and_reentry(self):
        other = replace(REQUEST, target=replace(TARGET, origin="other", query="q"))
        batch = self.batch(REQUEST, other, SECOND)
        step = batch.take(ax=False)
        refused = []
        def read(positions):
            try:
                batch.take(ax=False)
            except ValueError as exc:
                refused.append(str(exc))
            return DOC, "r", RAW
        result = self.inspect(batch, step, REQUEST, SECOND, read=read)
        self.assertEqual(result["positions"], (0, 2))
        self.assertEqual(result["matches"], ((0,), ()))
        self.assertEqual(result["missing"], (2,))
        self.assertEqual(refused, ["OBSERVATION_IN_PROGRESS"])
        self.assertEqual(batch.take(ax=False).positions, (1,))
