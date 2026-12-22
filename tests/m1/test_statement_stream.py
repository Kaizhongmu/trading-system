"""Opaque statement identities only. No source access, financial values or credentials."""
from dataclasses import fields, replace
from unittest import TestCase

from trading_system.statement_index import _positions
from trading_system.statement_stream import TablePin, _StreamLedger, table_digest

if __package__:
    from .test_statements import DOC, KEY, SECOND
else:
    from test_statements import DOC, KEY, SECOND


OTHER = SECOND.cell


def seal(rows=(KEY,), doc=DOC):
    return TablePin(doc, "full-v1", len(rows), table_digest(rows))


def locate(ledger, pin, observed):
    cells = ledger.rows(pin, observed, lambda: None)
    return _positions([KEY], cells, check_time=lambda: None, require_rows=True)


class StatementStream(TestCase):
    def test_full_v1_framing_order_duplicates_and_all_fields(self):
        # Independent golden vector for the UTF-8 lines specified by full-v1.
        self.assertEqual(table_digest([KEY]),
                         "3c490881d944a40f626cbf98ddd3ba435f901fe37fc0c08f483fa2f4b5e20bc2")
        changes = dict(period_start="2024-01-02", period_end="2024-03-30", span="ytd")
        for f in fields(KEY):
            changed = replace(KEY, **{f.name: changes.get(f.name, "other")})
            self.assertNotEqual(table_digest([KEY]), table_digest([changed]))
        orders = ((KEY,), (KEY, OTHER), (OTHER, KEY), (KEY, OTHER, KEY), (KEY, KEY, OTHER))
        self.assertEqual(len({table_digest(iter(rows)) for rows in orders}), len(orders))

    def test_rejects_non_ordered_incomplete_and_mixed_issuer_inputs(self):
        for edit in (dict(cells=True), dict(cells=0), dict(profile="subset"), dict(document=None),
                     dict(sha256="X"*64), dict(sha256="0"*63)):
            with self.assertRaisesRegex(ValueError, "TABLE_PIN"):
                replace(seal(), **edit)
        missing = replace(KEY)
        object.__delattr__(missing, "column_ref")
        extra = replace(KEY)
        object.__setattr__(extra, "extra", "x")
        for invalid in ([], {KEY}, {KEY: 1}, {KEY: 1}.keys(), "x", b"x", memoryview(b"x"),
                        (missing,), (extra,), (KEY, None), (KEY, replace(KEY, issuer_ref="other"))):
            with self.assertRaises(ValueError):
                table_digest(invalid)
        ledger, pin = _StreamLedger(), seal()
        with self.assertRaisesRegex(ValueError, "TABLE_ORIGINAL"):
            locate(ledger, pin, (KEY,))
        self.assertTrue(ledger.note(pin))
        with self.assertRaisesRegex(ValueError, "TABLE_ISSUER"):
            locate(ledger, pin, (replace(KEY, issuer_ref="another"),))

    def test_laziness_single_pass_and_snapshot_of_each_reused_row(self):
        events = []
        original = replace(KEY)

        def stream():
            events.append(0)
            yield original
            object.__setattr__(original, "column_ref", OTHER.column_ref)
            events.append(1)
            yield original
            events.append("end")

        ledger, pin = _StreamLedger(), seal((KEY, OTHER))
        ledger.note(pin)
        result = ledger.rows(pin, stream(), lambda: None)
        object.__setattr__(pin, "cells", 1)
        self.assertFalse(events)
        first = next(result)
        self.assertEqual(events, [0])
        self.assertEqual((first, *result), (KEY, OTHER))
        self.assertIsNot(first, original)
        self.assertEqual(events, [0, 1, "end"])

    def test_completed_alternate_index_quarantines_prior_hits_across_sources(self):
        for changed in ((OTHER, KEY), (KEY, KEY), (KEY,), (KEY, OTHER, KEY)):
            with self.subTest(length=len(changed)):
                ledger = _StreamLedger()
                first = seal((KEY, OTHER))
                second = seal(changed, replace(DOC, publisher="q", state_ref="other"))
                self.assertTrue(ledger.note(first))
                self.assertEqual(locate(ledger, first, (KEY, OTHER)), ((0,),))
                self.assertTrue(ledger.note(second))
                with self.assertRaisesRegex(ValueError, "DOCUMENT_CONFLICT"):
                    locate(ledger, second, changed)
                self.assertTrue(ledger.disputed(first) and ledger.disputed(second))
                self.assertFalse(ledger.note(first))
                independent = seal((KEY,), replace(DOC, version_ref="v2", sha256="0"*64))
                self.assertTrue(ledger.note(independent))
                self.assertEqual(locate(ledger, independent, (KEY,)), ((0,),))

    def test_unverified_tail_gives_no_locator_and_does_not_rewrite_other_proof(self):
        def broken():
            yield KEY
            raise RuntimeError("not returned")

        for observed in ((KEY,), (KEY, OTHER, KEY), (KEY, KEY), broken()):
            ledger, pin = _StreamLedger(), seal((KEY, OTHER))
            ledger.note(pin)
            self.assertEqual(locate(ledger, pin, (KEY, OTHER)), ((0,),))
            with self.assertRaisesRegex(ValueError, "TABLE_(LENGTH|DIGEST|INCOMPLETE)"):
                locate(ledger, pin, observed)
            self.assertFalse(ledger.disputed(pin))

    def test_version_pins_the_actual_issuer_bytes_and_disclosure_instant(self):
        for change in (dict(issuer_ref="other"), dict(sha256="0"*64),
                       dict(disclosed_at="2024-04-01T05:00:00Z")):
            ledger, first = _StreamLedger(), seal()
            other = replace(DOC, state_ref="new", disclosed_at="2024-04-01T00:00:00-04:00",
                            available_at="2024-04-02T12:00:00Z")
            alias = seal(doc=other)
            self.assertTrue(ledger.note(first))
            self.assertTrue(ledger.note(alias))
            self.assertEqual(locate(ledger, alias, (KEY,)), ((0,),))
            changed_doc = replace(other, **change)
            cells = (replace(KEY, issuer_ref=changed_doc.issuer_ref),)
            bad = seal(cells, changed_doc)
            self.assertFalse(ledger.note(bad))
            self.assertTrue(all(ledger.disputed(p) for p in (first, alias, bad)))
            mirror = replace(bad, document=replace(bad.document, publisher="mirror"))
            self.assertTrue(ledger.note(mirror))
            self.assertEqual(tuple(ledger.rows(mirror, cells, lambda: None)), cells)
            self.assertFalse(ledger.disputed(mirror))

    def test_clock_failure_at_each_boundary_never_commits_the_stream(self):
        def run(fail_at=None):
            ledger, pin = _StreamLedger(), seal((KEY, OTHER))
            ledger.note(pin)
            events = []

            def check_time():
                events.append("clock")
                if len(events) == fail_at:
                    raise ValueError("EXPIRED")

            def provider():
                for i, key in enumerate((KEY, OTHER)):
                    events.append(i)
                    yield key
                events.append("end")

            items = ledger.rows(pin, provider(), check_time)
            if fail_at is None:
                self.assertEqual(tuple(items), (KEY, OTHER))
            else:
                with self.assertRaisesRegex(ValueError, "EXPIRED"):
                    tuple(items)
                # The failed scan had no standing to contradict this first full observation.
                other = seal()
                self.assertTrue(ledger.note(other))
                self.assertEqual(locate(ledger, other, (KEY,)), ((0,),))
            return events

        normal = run()
        for i, event in enumerate(normal, 1):
            if event == "clock":
                self.assertEqual(run(i), normal[:i])
