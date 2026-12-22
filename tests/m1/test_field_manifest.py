"""Opaque cell locations only. No amounts, company records, delivery or I/O."""
from dataclasses import asdict, replace
import json
import unittest
from unittest.mock import patch

from trading_system.search_batch import Receipt, SearchBatch

if __package__:
    from .test_document_pin import ALIAS, CHANGED, OTHER
    from .test_statements import DOC, KEY, RAW, REQUEST, SECOND, TARGET
else:
    from test_document_pin import ALIAS, CHANGED, OTHER
    from test_statements import DOC, KEY, RAW, REQUEST, SECOND, TARGET


EMPTY = {"inputs": {}, "originals": {}}
LATER = "2024-04-02T13:00:00.000001Z"


class FieldManifest(unittest.TestCase):
    def setUp(self):
        self.now = 11

    def batch(self, *fields, **changes):
        targets = tuple(r.target for r in fields or (REQUEST,))
        options = dict(source_started={"p": 10}, batch_started=0, source_seconds=300,
                       batch_seconds=3600, retries=1, clock=lambda: self.now,
                       ax_window_ref=None, ax_tab_ref=None)
        return SearchBatch.from_sheet(targets, approved=targets, **(options | changes))

    def inspect(self, batch, request=REQUEST, *, rows=(KEY,), receipt="private", raw=RAW):
        return batch.inspect_fields(
            batch.take(ax=False), requests=[request], approved=[replace(request)],
            read=lambda positions: (replace(request.document), receipt, raw),
            extract=lambda data: iter(rows))

    def test_final_indices_follow_the_original_plan_and_only_unique_cells(self):
        alias = replace(SECOND, target=replace(TARGET, origin="third"))
        absent = replace(SECOND, target=replace(TARGET, origin="fourth"),
                         cell=replace(KEY, unit="different"))
        batch = self.batch(REQUEST, ALIAS, SECOND, alias, absent)
        fields = [REQUEST, SECOND, alias, absent]
        approvals = list(reversed(fields))
        step = batch.take(ax=False)
        blocked = []

        def read(positions):
            fields.clear()
            approvals.clear()
            try:
                batch.field_inputs(as_of=REQUEST.as_of)
            except ValueError as error:
                blocked.append(str(error))
            return DOC, "private", RAW

        report = batch.inspect_fields(step, requests=fields, approved=approvals, read=read,
                                      extract=lambda data: (KEY, SECOND.cell, KEY))
        self.assertEqual(blocked, ["OBSERVATION_IN_PROGRESS"])
        self.assertEqual((report["missing"], report["ambiguous"]), ((4,), (0,)))
        self.assertNotIn("private", json.dumps(report))
        report.update(positions=(0,), matches=((0,),))
        batch.advance(batch.take(ax=False), observe=lambda: Receipt("ordinary", "d", "s", "v"))
        manifest = batch.field_inputs(as_of=DOC.available_at)
        cell = dict(record_ref="private", position=1, cell=asdict(SECOND.cell))
        expected = dict(inputs={2: cell, 3: cell}, originals={"private": asdict(DOC)})
        self.assertEqual(manifest, expected)
        manifest["inputs"][2]["cell"].clear()
        manifest["originals"]["private"].clear()
        self.assertEqual(manifest["inputs"][3], cell)
        self.assertEqual(batch.field_inputs(as_of=REQUEST.as_of), expected)
        self.assertIsNone(batch.take(ax=False))
        _, summary = batch.checkpoint()
        self.assertNotIn("private", json.dumps(summary))
        self.assertFalse(summary["coverage_verified"] or summary["delivered"])

    def test_no_unused_document_even_with_a_valid_receipt(self):
        for rows, raw in (((KEY, KEY), RAW), ((SECOND.cell,), RAW), ((), RAW), ((KEY,), OTHER)):
            with self.subTest(rows=len(rows), changed=raw != RAW):
                batch = self.batch()
                self.inspect(batch, rows=rows, raw=raw)
                self.assertEqual(batch.field_inputs(as_of=REQUEST.as_of), EMPTY)

    def test_later_dispute_withdraws_only_the_affected_original(self):
        other = replace(REQUEST, target=replace(TARGET, origin="other", version_ref="v2"),
                        document=replace(DOC, version_ref="v2"))
        batch = self.batch(REQUEST, CHANGED, other)
        self.assertEqual(self.inspect(batch)["status"], "inspected")
        result = self.inspect(batch, CHANGED, raw=OTHER, receipt="changed")
        self.assertEqual(result["status"], "DOCUMENT_CONFLICT")
        self.inspect(batch, other, receipt="valid")
        self.assertEqual(batch.field_inputs(as_of=REQUEST.as_of), {
            "inputs": {2: dict(record_ref="valid", position=0, cell=asdict(KEY))},
            "originals": {"valid": asdict(other.document)}})

    def test_queued_active_retry_and_rewritten_handle_cannot_release_an_earlier_hit(self):
        batch = self.batch(REQUEST, ALIAS)
        self.inspect(batch)
        for state in ("queued", "active", "retry"):
            self.assertEqual(batch.checkpoint()[0][1].state, state)
            with self.assertRaisesRegex(ValueError, "FIELD_PENDING"):
                batch.field_inputs(as_of=REQUEST.as_of)
            if state == "queued":
                step = batch.take(ax=False)
            elif state == "active":
                object.__setattr__(step, "positions", (0,))
                with self.assertRaisesRegex(ValueError, "INVALID_STEP"):
                    batch.inspect_fields(step, requests=[REQUEST], approved=[REQUEST],
                                         read=lambda positions: (DOC, "r", RAW),
                                         extract=lambda data: [KEY])
                object.__setattr__(step, "positions", (1,))
                batch.fail(step, "TRANSIENT")
        self.inspect(batch, ALIAS, receipt="retry")
        self.assertEqual(tuple(batch.field_inputs(as_of=REQUEST.as_of)["inputs"]), (0, 1))

    def test_mismatched_cutoff_never_yields_a_partial_manifest(self):
        later = replace(ALIAS, as_of=LATER)
        batch = self.batch(REQUEST, later)
        self.inspect(batch)
        self.inspect(batch, later, receipt="later")
        for cutoff in (REQUEST.as_of, LATER):
            with self.assertRaisesRegex(ValueError, "FIELD_CUTOFF"):
                batch.field_inputs(as_of=cutoff)

    def test_source_batch_and_failed_clock_never_reopen_completed_work(self):
        for end, now, reason in ((3600, 310, "SOURCE_TIMEOUT"), (20, 20, "BATCH_TIMEOUT"),
                                 (3600, 10, "INVALID_CLOCK")):
            with self.subTest(reason=reason):
                self.now = 11
                batch = self.batch(batch_seconds=end)
                self.inspect(batch)
                self.now = now
                for _ in range(2):
                    with self.assertRaisesRegex(ValueError, reason):
                        batch.field_inputs(as_of=REQUEST.as_of)
                self.assertIsNone(batch.take(ax=False))
                self.assertEqual(batch.checkpoint()[0][0].state, "awaiting_registration")

    def test_every_second_source_and_close_clock_interrupt_stops_old_lane(self):
        other = replace(REQUEST, target=replace(TARGET, origin="other", publisher="q"),
                        document=replace(DOC, publisher="q"))

        def run(point=None, kind=None):
            samples = None
            signal = kind() if kind else None
            now = 200

            def clock():
                nonlocal samples
                if samples is None:
                    return now
                samples += 1
                if samples == point:
                    raise signal
                return now

            batch = self.batch(REQUEST, other, source_started={"p": 150, "q": 1}, clock=clock)
            self.inspect(batch)
            samples = 0

            def finish():
                self.inspect(batch, other, receipt="second")
                return batch.field_inputs(as_of=REQUEST.as_of)

            if point is None:
                self.assertEqual(len(finish()["inputs"]), 2)
                return samples
            with self.assertRaises(kind) as error:
                finish()
            self.assertIs(signal, error.exception)
            now = 301
            with self.assertRaisesRegex(ValueError, "INVALID_CLOCK"):
                batch.field_inputs(as_of=REQUEST.as_of)
            self.assertTrue(batch.checkpoint()[1]["clock_failed"])
            self.assertEqual(samples, point)

        total = run()
        for point in range(1, total + 1):
            for kind in (KeyboardInterrupt, SystemExit, GeneratorExit):
                with self.subTest(point=point, kind=kind):
                    run(point, kind)

    def test_interrupted_projection_cannot_be_repeated(self):
        for phase in ("project", "complete"):
            batch = self.batch()
            if phase == "project":
                self.inspect(batch)
                with patch("trading_system.statements.asdict", side_effect=KeyboardInterrupt):
                    with self.assertRaises(KeyboardInterrupt):
                        batch.field_inputs(as_of=REQUEST.as_of)
            else:
                with patch("trading_system.collection.ReadQueue.complete", side_effect=KeyboardInterrupt):
                    with self.assertRaises(KeyboardInterrupt):
                        self.inspect(batch)
            with self.assertRaisesRegex(ValueError, "INVALID_CLOCK"):
                batch.field_inputs(as_of=REQUEST.as_of)

    def test_deadline_still_applies_at_the_last_projection_check(self):
        batch = self.batch()
        self.inspect(batch)

        def project(value):
            self.now = 310
            return asdict(value)

        with patch("trading_system.statements.asdict", project):
            with self.assertRaisesRegex(ValueError, "SOURCE_TIMEOUT"):
                batch.field_inputs(as_of=REQUEST.as_of)
