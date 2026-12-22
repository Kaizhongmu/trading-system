"""Private positions, receipt ownership and deadlines. No filing or model inputs."""
from copy import copy, deepcopy
from dataclasses import asdict, replace
import json
import pickle
from unittest import TestCase
from unittest.mock import patch

from trading_system.field_review import FieldReview
from trading_system.statement_stream import TablePin, table_digest

if __package__:
    from .test_document_pin import ALIAS, CHANGED, OTHER
    from .test_statements import DOC, KEY, RAW, REQUEST, SECOND
else:
    from test_document_pin import ALIAS, CHANGED, OTHER
    from test_statements import DOC, KEY, RAW, REQUEST, SECOND


Q = replace(SECOND, target=replace(SECOND.target, publisher="q", origin="other-origin"),
            document=replace(DOC, publisher="q"))
FULL = (KEY, SECOND.cell)
EMPTY = dict(inputs={}, originals={})


def proof(doc, cells=FULL):
    return TablePin(replace(doc), "full-v1", len(cells), table_digest(cells))


class FieldSeal(TestCase):
    def setUp(self):
        self.now, self.samples = 200, 0
        self.events = []
        self.failure = self.interrupt = None

    def clock(self):
        self.samples += 1
        if self.samples == self.failure:
            return True
        if self.samples == self.interrupt:
            raise KeyboardInterrupt
        return self.now

    def book(self, *rows, **updates):
        rows = rows or (REQUEST, Q)
        config = dict(approved=[replace(row) for row in rows],
                      tables=[proof(doc) for doc in dict.fromkeys(r.document for r in rows)],
                      batch_ref="private-batch", as_of=DOC.available_at,
                      source_started={r.target.publisher: 1 if r.target.publisher == "p" else 150
                                      for r in rows}, batch_started=0, source_seconds=300,
                      batch_seconds=3600, retries=1, clock=self.clock)
        return FieldReview(rows, **(config | updates))

    def inspect(self, b, row=REQUEST, *, step=None, record="private", cells=FULL, raw=RAW):
        def read(positions):
            self.events.append(("read", positions))
            return replace(row.document), record, raw
        def extract(original):
            self.events.append(("extract", original == raw))
            return cells
        report = b.inspect_fields(step or b.take(), read=read, extract=extract)
        self.assertFalse(report["coverage_verified"] or report["delivered"])
        self.assertNotIn("private", json.dumps(report))
        self.assertFalse({"positions", "matches", "originals", "inputs"}.intersection(report))
        return report["status"]

    def test_no_unapproved_lane_or_additional_table(self):
        for kwargs in (dict(tables=[]), dict(tables=[proof(DOC), proof(Q.document), proof(DOC)]),
                       dict(approved=[Q, REQUEST]), dict(source_started={"p": 1}),
                       dict(batch_ref=" "), dict(as_of=DOC.disclosed_at)):
            with self.assertRaises(ValueError):
                self.book(**kwargs)
        with self.assertRaises(ValueError):
            self.book(REQUEST, replace(Q, as_of="2024-04-02T13:00:01Z"))
        b = self.book()
        for method in (copy, deepcopy, pickle.dumps):
            with self.assertRaises(TypeError):
                method(b)
        self.assertFalse(any(hasattr(b, name) for name in ("checkpoint", "field_inputs", "advance")))
        for wrong in ((False,), [0], (), (0, 1), (1, 0)):
            with self.assertRaisesRegex(ValueError, "FIELD_SOURCE"):
                b.seal_source(wrong)
        self.assertFalse(self.events)

    def test_original_request_order_and_no_providers_during_seal_or_close(self):
        b = self.book(REQUEST, Q, SECOND)
        self.assertEqual(b.sources(), ((0, 2), (1,)))
        self.inspect(b)
        with self.assertRaisesRegex(ValueError, "FIELDS_UNSEALED"):
            b.finish()
        info = b.seal_source((0, 2))
        self.assertEqual(info["sealed"], 2)
        self.assertNotIn("private", json.dumps(info))
        with self.assertRaisesRegex(ValueError, "FIELD_SOURCE"):
            b.seal_source((0, 2))
        self.now = 320
        self.inspect(b, Q, record="private-q")
        b.seal_source((1,))
        self.now = 450
        with patch("trading_system.field_review.asdict", side_effect=AssertionError):
            report, payload = b.finish()
        self.assertNotIn("private", json.dumps(report))
        self.assertEqual([k["position"] for k in payload["inputs"].values()], [0, 1, 1])
        self.assertEqual(payload["originals"], {"private": asdict(DOC), "private-q": asdict(Q.document)})
        self.assertEqual(self.events, [("read", (0, 2)), ("extract", True),
                                       ("read", (1,)), ("extract", True)])
        with self.assertRaisesRegex(ValueError, "FIELD_CLOSED"):
            b.finish()

    def test_one_source_must_clear_inflight_queued_and_retry_work(self):
        b = self.book(REQUEST, ALIAS)
        self.inspect(b)
        for state in ("queued", "active", "retry"):
            with self.assertRaisesRegex(ValueError, "FIELD_PENDING"):
                b.seal_source((0, 1))
            if state == "queued":
                step = b.take()
            if state == "active":
                b.fail(step, "TRANSIENT")
        retry = b.take()
        self.assertEqual(retry.attempt, 2)
        self.inspect(b, ALIAS, record="other", step=retry)
        self.assertEqual(b.seal_source((0, 1))["sealed"], 2)
        self.assertEqual(b.finish()[0]["released"], 2)

    def test_seal_cannot_escape_reentrant_callbacks_or_changed_handle(self):
        b = self.book(REQUEST)
        step = b.take()
        object.__setattr__(step, "positions", (1,))
        with self.assertRaisesRegex(ValueError, "INVALID_STEP"):
            self.inspect(b, step=step)
        self.assertFalse(self.events)
        object.__setattr__(step, "positions", (0,))
        def read(_):
            for op in (b.take, lambda: b.seal_source((0,)), b.finish):
                with self.assertRaisesRegex(ValueError, "FIELD_BUSY"):
                    op()
            return DOC, "private", RAW
        b.inspect_fields(step, read=read, extract=lambda raw: FULL)
        b.seal_source((0,))
        self.assertEqual(b.finish()[0]["released"], 1)

    def test_late_reuse_of_a_receipt_withdraws_earlier_aliases(self):
        b = self.book(REQUEST, SECOND, Q)
        self.inspect(b)
        self.assertEqual(b.seal_source((0, 1))["sealed"], 2)
        self.now = 320
        self.assertEqual(self.inspect(b, Q), "REPEATED_FIELD_RECEIPT")
        b.seal_source((2,))
        report, payload = b.finish()
        self.assertEqual(payload, EMPTY)
        self.assertEqual(report["withheld"], 3)
        self.assertEqual(len(self.events), 3)

    def test_same_edition_changes_and_equivalent_instants_across_uses(self):
        for cause in ("issuer", "disclosed", "equivalent", "available", "raw"):
            with self.subTest(cause=cause):
                cell, raw = KEY, RAW
                edit = {}
                if cause == "issuer":
                    edit["issuer_ref"] = "other"
                    cell = replace(KEY, issuer_ref="other")
                elif cause == "disclosed":
                    edit["disclosed_at"] = "2024-04-01T04:01:00Z"
                elif cause == "equivalent":
                    edit["disclosed_at"] = "2024-04-01T00:00:00-04:00"
                elif cause == "available":
                    edit["available_at"] = "2024-04-02T12:59:59Z"
                else:
                    edit["sha256"], raw = CHANGED.document.sha256, OTHER
                other = replace(ALIAS, target=replace(ALIAS.target, state_ref="next"),
                                document=replace(DOC, state_ref="next", **edit), cell=cell)
                cells = (cell, replace(SECOND.cell, issuer_ref=cell.issuer_ref))
                b = self.book(REQUEST, other, tables=[proof(DOC), proof(other.document, cells)])
                self.inspect(b)
                status = self.inspect(b, other, record="other", raw=raw, cells=cells)
                b.seal_source((0, 1))
                report, payload = b.finish()
                if cause in ("equivalent", "available"):
                    self.assertEqual((status, report["released"]), ("inspected", 2))
                    self.assertEqual(payload["originals"]["other"], asdict(other.document))
                else:
                    self.assertEqual((status, report["released"]), ("DOCUMENT_CONFLICT", 0))

    def test_no_prefix_or_reconstruction_from_incomplete_untrusted_tables(self):
        for cells in ((), FULL[:1], FULL[::-1], FULL + (KEY,), set(FULL),
                      (KEY, replace(SECOND.cell, unit="changed"))):
            b = self.book(REQUEST)
            self.assertEqual(self.inspect(b, cells=cells), "TABLE_INCOMPLETE")
            self.assertEqual(b.seal_source((0,))["sealed"], 0)
            self.assertEqual(b.finish()[1], EMPTY)

    def test_late_source_seal_can_expire_during_last_projection(self):
        b = self.book()
        self.inspect(b)
        def expire(value):
            self.now = 301
            return asdict(value)
        with patch("trading_system.field_review.asdict", expire):
            self.assertEqual(b.seal_source((0,))["status"], "SOURCE_TIMEOUT")
        self.inspect(b, Q, record="other")
        b.seal_source((1,))
        self.assertEqual(tuple(b.finish()[1]["inputs"]), (1,))

    def test_detached_approved_fields_and_second_reconciliation(self):
        row = replace(REQUEST, cell=replace(KEY), target=replace(REQUEST.target))
        b = self.book(row)
        vars(row.cell)["unit"] = "tampered"
        vars(row.target)["state_ref"] = "tampered"
        self.inspect(b)
        b.seal_source((0,))
        original = b.finish()[1]["inputs"][0]
        self.assertEqual(original["cell"], asdict(KEY))
        for change in ("position", "scope", "record", "attempt", "table"):
            b = self.book(REQUEST)
            self.inspect(b)
            b.seal_source((0,))
            hit = b._batch._field_hits[0]
            if change == "position":
                b._batch._field_hits[0] = replace(hit, position=1)
            elif change == "scope":
                vars(hit.request.cell)["unit"] = "wrong"
            elif change == "record":
                b._batch._field_hits[0] = replace(hit, record_ref="other")
            elif change == "table":
                b._pins[DOC] = proof(DOC, FULL[::-1])
            else:
                b._batch._queue._attempts[REQUEST.target.origin] = 2
            outcome, manifest = b.finish()
            self.assertIsNone(manifest)
            self.assertEqual(outcome["status"], "FIELD_REJECTED")

    def test_unique_position_is_checked_against_the_actual_scan_before_sealing(self):
        b = self.book(REQUEST)
        self.inspect(b)
        hit = b._batch._field_hits[0]
        b._batch._field_hits[0] = replace(hit, position=1)
        self.assertEqual(b.seal_source((0,))["status"], "FIELD_REJECTED")
        self.assertIsNone(b.finish()[1])
        self.assertEqual(len(self.events), 2)

    def test_interruption_before_and_after_last_cell_cannot_become_a_timeout(self):
        def attempt(stage, signal, scenario):
            self.setUp()
            b = self.book()
            self.inspect(b)
            b.seal_source((0,))
            self.now = 250
            snapshots = []

            def visit(where):
                if where == stage:
                    snapshots.append(self.samples)
                    if scenario == "edge":
                        self.now = 450
                    if scenario == "bad-clock":
                        self.failure = self.samples + 1
                    raise signal

            class Rows:
                def __iter__(self):
                    visit("iter")
                    self.items = iter(FULL)
                    return self

                def __next__(self):
                    visit("first")
                    try:
                        return next(self.items)
                    except StopIteration:
                        visit("end")
                        raise

            def read(indices):
                visit("read")
                return Q.document, "other", RAW

            def extract(raw):
                visit("extract")
                return Rows()

            with self.assertRaises(type(signal)) as raised:
                b.inspect_fields(b.take(), read=read, extract=extract)
            self.assertIs(raised.exception, signal)
            with self.assertRaisesRegex(ValueError, "FIELD_STOPPED"):
                b.seal_source((1,))
            report, manifest = b.finish()
            self.assertEqual((report["status"], report["released"], manifest),
                             ("INTERRUPTED", 0, None))
            self.assertEqual(snapshots, [self.samples])

        for stage in ("read", "extract", "iter", "first", "end"):
            for kind in (KeyboardInterrupt, SystemExit, GeneratorExit):
                for scenario in ("normal", "edge", "bad-clock"):
                    with self.subTest(stage=stage, kind=kind, scenario=scenario):
                        attempt(stage, kind(), scenario)

    def test_no_new_clock_sample_on_fault_and_no_release_after_interruption(self):
        def run():
            b = self.book(REQUEST)
            try:
                self.inspect(b)
                if not b._fault:
                    b.seal_source((0,))
                return b.finish()
            except (KeyboardInterrupt, ValueError):
                return b.finish()

        self.assertEqual(run()[0]["released"], 1)
        total = self.samples
        for kind, reason in (("interrupt", "INTERRUPTED"), ("failure", "INVALID_CLOCK")):
            for point in range(1, total+1):
                with self.subTest(kind=kind, point=point):
                    self.setUp()
                    setattr(self, kind, point)
                    if point <= 2:
                        expected = KeyboardInterrupt if kind == "interrupt" else ValueError
                        with self.assertRaises(expected):
                            self.book(REQUEST)
                        self.assertEqual(self.samples, point)
                        continue
                    info, manifest = run()
                    self.assertIsNone(manifest)
                    self.assertEqual(info["status"], reason)
                    self.assertEqual(self.samples, point)
