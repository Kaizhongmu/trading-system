"""Non-foreground work must respect each approved row before sharing a read."""
from dataclasses import replace
import unittest

from trading_system.collection import ReadQueue
from trading_system.coverage import _receipt_scope
from trading_system.search_batch import Receipt, SearchBatch
from trading_system.triage import Target, check_scope, reconcile


class SourceScope(unittest.TestCase):
    def setUp(self):
        self.a = Target("a", "p", "web", "s", target_ref="d", title="h",
                        query="q", screen_ref="x", version_ref="v")
        self.opts = dict(batch_started=0, source_started={"p": 1}, source_seconds=300,
                         batch_seconds=3600, retries=1, clock=lambda: 2,
                         ax_window_ref=None, ax_tab_ref=None)

    def reject(self, targets, requests):
        # Exercise all three gates independently. A worker may have bypassed
        # the coordinator and already returned a receipt to a low-level queue.
        links = {t.origin: t.fallback_for for t in targets if t.fallback_for}
        queue = ReadQueue(requests, fallback_for=links, **self.opts)
        while (ticket := queue.take(ax=False)) is not None:
            r = ticket.group.request
            queue.complete(ticket, record_ref="r" + r.origin, target_ref=r.target_ref,
                           state_ref=r.state_ref, version_ref=r.version_ref)
        for name, verify in (
                ("scope", lambda: check_scope(targets, requests, approved=targets)),
                ("batch", lambda: SearchBatch(targets, requests, approved=targets, **self.opts)),
                ("receipt", lambda: reconcile(targets, queue, approved=targets))):
            with self.subTest(gate=name), self.assertRaisesRegex(ValueError, "^REQUEST_CHANGED$"):
                verify()

    def test_even_one_row_must_preserve_exact_fields_and_absences(self):
        for field in ("query", "screen_ref", "title", "version_ref"):
            unbound = replace(self.a, **{field: None})
            for old, new in ((self.a, "other"), (self.a, None), (unbound, getattr(self.a, field))):
                with self.subTest(field=field, before=getattr(old, field), after=new):
                    altered = replace(old.request(), **{field: new})
                    self.reject((old,), (altered,))

    def test_same_group_key_does_not_authorize_a_different_screen(self):
        b = replace(self.a, origin="b", screen_ref="y")
        borrowed = replace(b.request(), screen_ref="x")
        self.assertEqual(b.request().key(), borrowed.key())
        self.reject((self.a, b), (self.a.request(), borrowed))

    def test_request_cannot_create_a_shared_group_by_changing_one_field(self):
        for first, delta in ((self.a, dict(query="Q")), (self.a, dict(title=None)),
                             (replace(self.a, version_ref=None), dict(screen_ref="y")),
                             (replace(self.a, screen_ref=None), dict(version_ref=None))):
            with self.subTest(field=tuple(delta)):
                second = replace(first, origin="b", **delta)
                self.assertNotEqual(first.request().key(), second.request().key())
                self.reject((first, second), (first.request(), replace(first.request(), origin="b")))

    def test_sheet_never_uses_an_alias_as_an_approval(self):
        b = replace(self.a, origin="b", screen_ref="y")
        for delta in (dict(query="Q"), dict(screen_ref="x"), dict(title="H"), dict(version_ref=None)):
            with self.subTest(field=tuple(delta)):
                batch = SearchBatch.from_sheet((self.a, replace(b, **delta)),
                                               approved=(self.a, b), **self.opts)
                self.assertEqual(batch.take(ax=False).positions, (0,))
                self.assertIsNone(batch.take(ax=False))
                rows, _ = batch.checkpoint()
                self.assertEqual((rows[1].state, rows[1].attempt), ("not_approved", 0))

    def reads(self, plans):
        batch = SearchBatch.from_sheet(plans, approved=plans, **self.opts)
        visits = []
        while (step := batch.take(ax=False)) is not None:
            def observe():
                visits.append(step.positions)
                return Receipt("r" + str(len(visits)), "d", "s", "v")
            batch.advance(step, observe=observe)
        rows, report = batch.checkpoint()
        owners = {row.target.origin: row for row in rows}
        self.assertEqual(tuple(row.target for row in rows), plans)
        self.assertEqual(report["by_request"], {"awaiting_registration": len(plans)})
        self.assertEqual(report["read_groups"], len(visits))
        self.assertFalse(report["delivered"] or report["coverage_verified"])
        for row in rows:
            _receipt_scope(row, owners)
        return visits, rows

    def test_eight_approved_positions_one_immutable_revision_one_read(self):
        plans = tuple(replace(self.a, origin=str(i), screen_ref=str(i)) for i in range(8))
        visits, rows = self.reads(plans)
        self.assertEqual(visits, [tuple(range(8))])
        self.assertEqual({(r.leader, r.record_ref) for r in rows}, {("0", "r1")})

    def test_version_first_seen_on_receipt_does_not_expand_the_group(self):
        a = replace(self.a, version_ref=None)
        plans = (a, replace(a, origin="b"), replace(a, origin="c", screen_ref="y"),
                 replace(a, origin="d", screen_ref=None), replace(a, origin="e", screen_ref=None))
        visits, rows = self.reads(plans)
        self.assertEqual(visits, [(0, 1), (2,), (3,), (4,)])
        self.assertEqual([r.record_ref for r in rows], ["r1", "r1", "r2", "r3", "r4"])
        self.assertTrue(all(r.target.version_ref is None for r in rows))

    def test_late_revision_is_traced_to_its_original_group_only(self):
        a = replace(self.a, version_ref=None)
        plans = (a, replace(a, origin="b"), replace(a, origin="c", screen_ref="y"))
        queue = ReadQueue([item.request() for item in plans], **self.opts)
        for marker in ("v1", "v2"):
            queue.complete(queue.take(ax=False), target_ref="d", state_ref="s",
                           version_ref=marker, record_ref="r" + marker)
        self.assertEqual([(r.ticket.group.origins, r.observed_version) for r in queue.history],
                         [(("a", "b"), "v1"), (("c",), "v2")])
        rows = reconcile(plans, queue, approved=plans)
        self.assertEqual([r.record_ref for r in rows], ["rv1", "rv1", "rv2"])

    def test_common_backup_still_requires_one_actual_parent_group(self):
        b = replace(self.a, origin="b", query="Q")
        c = replace(self.a, origin="c", channel="other", fallback_for="a")
        d = replace(c, origin="d", fallback_for="b")
        plans = (self.a, b, c, d)
        with self.assertRaisesRegex(ValueError, "MIXED_FALLBACK_GROUP"):
            SearchBatch.from_sheet(plans, approved=plans, **self.opts)
        # Collapsing the two parents must not make an otherwise invalid
        # common backup admissible, even when the fallback map is correct.
        self.reject(plans, (self.a.request(), replace(b.request(), query="q"),
                            c.request(), d.request()))
        shared = (self.a, replace(b, query="q"), c, d)
        batch = SearchBatch.from_sheet(shared, approved=shared, **self.opts)
        first = batch.take(ax=False)
        self.assertEqual(first.positions, (0, 1))
        self.assertIsNone(batch.take(ax=False))
        batch.fail(first, "NOT_FOUND")
        self.assertEqual(batch.take(ax=False).positions, (2, 3))
