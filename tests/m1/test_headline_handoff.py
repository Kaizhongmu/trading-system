"""Original group identity, authority and freshness at the review-to-search boundary."""
from concurrent.futures import ThreadPoolExecutor
from copy import copy, deepcopy
from dataclasses import replace
from functools import partial
import json
import pickle
from threading import Event
import unittest

from trading_system import headline_handoff
from trading_system.headlines import HeadlineReview
from trading_system.triage import Target

if __package__:
    from .test_headlines import FIRST, SECOND, SEARCH, VIEW, NEXT, CARD, PROOF
else:
    from test_headlines import FIRST, SECOND, SEARCH, VIEW, NEXT, CARD, PROOF


INTENT = Target("a", "p", "apple_news", "s", "r", "private-marker", "v", query="q")
FRESH = replace(VIEW, screen_ref="fresh")


def choose(groups):
    return [(groups[0], INTENT)]


def authorize(groups):
    return [(groups[0], replace(INTENT))]


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.now = 20
        self.calls = []
        self.starts = {"p": 10}
        self.options = dict(source_started=self.starts, batch_started=0, source_seconds=300,
                            batch_seconds=3600, retries=1, clock=lambda: self.now)

    def packet(self, other=None, rows=(CARD,), next_rows=(CARD,)):
        plans = (FIRST,) if other is None else (FIRST, other)
        packet = HeadlineReview(plans, approved=plans, **self.options)
        packet.scan(0, search_view=SEARCH, observe=lambda: (VIEW, rows))
        if other is not None:
            packet.scan(1, search_view=replace(SEARCH, query=other.query),
                        observe=lambda: (replace(NEXT, query=other.query), next_rows))
        return packet

    def handoff(self, p, **opts):
        def search():
            self.calls.append("search")
            return replace(SEARCH)

        def observe():
            self.calls.append("results")
            return FRESH, [CARD]

        def bind(positions):
            self.calls.append(positions)
            return [replace(INTENT, screen_ref="fresh")]

        defaults = dict(verified=PROOF, select=choose, approve=authorize, search=search,
                        observe=observe, bindings=bind, reuse_first=True)
        return p.handoff(**(defaults | opts))

    def stopped(self, p, reason, **opts):
        report, batch = self.handoff(p, **opts)
        self.assertEqual(report["status"], reason)
        self.assertIsNone(batch)
        self.assertFalse(report["delivered"] or report["coverage_verified"])
        self.assertNotIn("private-marker", json.dumps(report))
        self.assertIsNone(p._index)
        with self.assertRaisesRegex(ValueError, "HEADLINE_INACTIVE"):
            self.handoff(p)
        with self.assertRaisesRegex(ValueError, "HEADLINE_INACTIVE"):
            p.finish()
        return report

    def test_no_proof_no_unique_revision_or_tail_conflict_no_handoff(self):
        for extra in (dict(CARD, version_ref=None), dict(CARD, version_ref="v2"),
                      dict(CARD, publisher="other"), dict(CARD, title="T")):
            p = self.packet(SECOND, next_rows=(CARD, extra))
            self.stopped(p, "NO_VERIFIED_GROUP")
        self.stopped(self.packet(), "NO_VERIFIED_GROUP", verified=frozenset())
        self.stopped(self.packet(rows=[]), "AX_MISMATCH")
        self.assertFalse(self.calls)

    def test_selection_and_approval_must_each_bind_exact_original_group(self):
        for delta in (dict(state_ref="t"), dict(channel="web"), dict(version_ref=None),
                      dict(version_ref="v2"), dict(query="Q"), dict(screen_ref="fresh"),
                      dict(fallback_for="b"), dict(title="T"), dict(publisher="P"),
                      dict(target_ref=None), dict(target_ref="b")):
            def wrong(groups):
                return [(groups[0], replace(INTENT, **delta))]
            for field in ("select", "approve"):
                self.stopped(self.packet(), "APPROVAL_MISMATCH", **{field: wrong})
        for mistake in (lambda g: [(copy(g[0]), INTENT)], lambda g: [(g[0].positions, INTENT)],
                        lambda g: [(g[0], INTENT)] * 2, lambda g: [INTENT],
                        lambda g: [(g[0], replace(INTENT, origin="b"))]):
            self.stopped(self.packet(), "APPROVAL_MISMATCH", approve=mistake)
        self.assertFalse(self.calls)

    def test_invalid_same_reader_and_cancel_close_review(self):
        class Reader:
            def sheet(self, groups):
                return choose(groups)

        user = Reader()
        self.stopped(self.packet(), "APPROVAL_MISMATCH", approve=choose)
        self.stopped(self.packet(), "APPROVAL_MISMATCH", select=user.sheet, approve=user.sheet)
        self.stopped(self.packet(), "CANCELLED", select=lambda g: None)
        self.stopped(self.packet(), "APPROVAL_MISMATCH", approve=lambda g: ())
        self.assertFalse(self.calls)

    def test_shared_callbacks_are_detected_without_caller_equality(self):
        called = []
        class Reader:
            def __eq__(self, other):
                raise AssertionError("callback equality must not run")

            def __call__(self, groups):
                called.append(1)
                return authorize(groups)

            @classmethod
            def read(cls, groups):
                called.append(1)
                return authorize(groups)

        a, b = Reader(), Reader()
        for left, right in ((a, a), (a, a.__call__), (a.__call__, a.__call__), (a.read, b.read),
                            (choose.__call__, choose), (partial(a).__call__, a),
                            (partial(a), a), (partial(a.__call__), partial(a.__call__))):
            self.stopped(self.packet(), "APPROVAL_MISMATCH", select=left, approve=right)
        self.assertFalse(called)
        for left, right in ((a, b), (a.__call__, b.__call__)):
            report, batch = self.handoff(self.packet(), select=left, approve=right)
            self.assertEqual(report["status"], "prepared")
            self.assertTrue(batch.take(ax=True))

    def test_no_detached_transfer_from_an_incomplete_prefix_or_during_selection(self):
        plans = (FIRST, SECOND)
        p = HeadlineReview(plans, approved=plans, **self.options)
        p.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD]))
        self.assertFalse(hasattr(headline_handoff, "transfer"))
        with self.assertRaises(TypeError):
            headline_handoff._transfer(p, report={"groups": [[(0, 0)]]})
        p.scan(1, search_view=replace(VIEW), observe=lambda: (
            NEXT, [dict(CARD, title="other")]))
        report = self.stopped(p, "NO_VERIFIED_GROUP")
        self.assertEqual(report["conflicts"], [(0, 0), (1, 0)])
        self.assertFalse(self.calls)
        p = self.packet()
        refused = []
        def reader(groups):
            try:
                self.handoff(p)
            except ValueError as exc:
                refused.append(str(exc))
            return choose(groups)
        report, batch = self.handoff(p, select=reader)
        self.assertEqual(refused, ["HEADLINE_INACTIVE"])
        self.assertEqual(report["status"], "prepared")
        for fn in (copy, deepcopy, pickle.dumps):
            with self.assertRaises(TypeError):
                fn(batch)
        self.assertEqual(self.calls.count("search"), 1)

    def test_joint_cutoff_protects_every_callback_before_handoff_only(self):
        for stage in ("observe", "bad_view", "card", "last", "bindings", "after"):
            self.now = 299
            self.starts["other"] = 0
            other = replace(SECOND, publisher="other")
            plans = (FIRST, other)
            p = HeadlineReview(plans, approved=plans, **self.options)
            p.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD]))
            p.scan(1, search_view=replace(SEARCH, publisher="other"), observe=lambda: (
                replace(NEXT, publisher="other"), [dict(CARD, publisher="other", target_ref="b")]))
            visits = []

            def cards():
                for i in range(3):
                    visits.append(i)
                    if stage == "card" and i == 1:
                        self.now = 300
                    yield CARD
                if stage == "last":
                    self.now = 300

            def results():
                if stage in ("observe", "bad_view"):
                    self.now = 300
                return replace(FRESH, frontmost=stage != "bad_view"), cards()

            def bind(positions):
                visits.append("bind")
                if stage == "bindings":
                    self.now = 300
                return [replace(INTENT, screen_ref="fresh")]

            if stage == "after":
                _, batch = self.handoff(p, observe=results, bindings=bind)
                self.now = 301
                step = batch.take(ax=True)
                self.assertTrue(batch.ready(step))
                self.now = 310
                self.assertFalse(batch.ready(step))
            else:
                info = self.stopped(p, "SOURCE_TIMEOUT", observe=results, bindings=bind)
                self.assertEqual(info["foreground_halted"], stage == "bad_view")
            expected = {"observe": [], "bad_view": [], "card": [0, 1], "last": [0, 1, 2]}
            self.assertEqual(visits, expected.get(stage, [0, 1, 2, "bind"]))

    def test_no_cross_packet_selection_or_copy(self):
        old = []
        p = self.packet()
        for fn in (copy, deepcopy, pickle.dumps):
            with self.assertRaises(TypeError):
                fn(p)
        self.stopped(p, "CANCELLED", select=lambda groups: old.extend(groups))
        self.stopped(self.packet(), "APPROVAL_MISMATCH", select=lambda g: choose(old))
        self.assertFalse(self.calls)

    def test_do_not_accept_another_group_with_an_identical_title(self):
        other = dict(CARD, target_ref="other")
        proofs = PROOF | {("p", "private-marker", "other", "v")}
        self.stopped(self.packet(rows=(CARD, other)), "APPROVAL_MISMATCH", verified=proofs,
                     select=lambda g: [(g[1], INTENT)])
        self.assertFalse(self.calls)

    def test_no_mixed_scope_even_when_both_are_authorized(self):
        def select(groups):
            return [(groups[0], INTENT), (groups[1], replace(INTENT, query="Q", origin="b"))]
        self.stopped(self.packet(replace(SECOND, query="Q")), "MIXED_SCOPE", select=select,
                     approve=lambda g: list(reversed(select(g))))
        self.assertFalse(self.calls)

    def test_failure_or_expiry_in_each_callback_consumes_the_handoff(self):
        def error(*unused):
            raise RuntimeError("private-marker")

        for role, code in (("select", "CANCELLED"), ("approve", "APPROVAL_MISMATCH"),
                           ("search", "AX_MISMATCH"), ("observe", "AX_MISMATCH"),
                           ("bindings", "BINDING_REQUIRED")):
            self.now = 20
            self.stopped(self.packet(), code, **{role: error})

            def expire(*unused):
                self.now = 310
                raise RuntimeError("private-marker")

            self.now = 20
            report = self.stopped(self.packet(), "SOURCE_TIMEOUT", **{role: expire})
            self.assertEqual(report["foreground_halted"], role in ("search", "observe"))

    def test_old_search_field_and_all_earlier_screens_are_ineligible(self):
        self.stopped(self.packet(), "AX_MISMATCH", search=lambda: SEARCH)
        visits = []
        for old in (VIEW, NEXT):
            report = self.stopped(self.packet(SECOND), "AX_MISMATCH",
                                  observe=lambda: (replace(old), (visits.append(1) for _ in (0,))))
            self.assertTrue(report["foreground_halted"])
            self.assertFalse(report["groups"] or report["conflicts"])
        self.assertFalse(visits)

    def test_any_single_clock_reversal_at_transfer_consistently_aborts(self):
        samples, bad_sample = [], None

        def clock():
            samples.append(len(self.calls))
            return 19 if len(samples) == bad_sample else 20

        self.options["clock"] = clock
        packet = self.packet()
        before = len(samples)
        self.assertEqual(self.handoff(packet)[0]["status"], "prepared")
        end = len(samples)
        self.assertGreater(end, before)
        for bad_sample in range(before + 1, end + 1):
            with self.subTest(bad_sample=bad_sample):
                samples.clear()
                self.calls.clear()
                report = self.stopped(self.packet(), "INVALID_CLOCK")
                self.assertTrue(report["foreground_halted"])
                self.assertFalse(report["groups"] or report["conflicts"])
                self.assertEqual(len(samples), bad_sample)
                self.assertEqual(len(self.calls), samples[-1])

    def test_clock_high_water_holds_through_queue_construction(self):
        def reverse(groups):
            self.now = 19
            return authorize(groups)
        self.stopped(self.packet(), "INVALID_CLOCK", approve=reverse)
        self.assertFalse(self.calls)
        p = self.packet()
        self.starts["p"] = 19
        self.now = 309
        report, batch = self.handoff(p)
        self.assertEqual(report["status"], "prepared")
        self.assertEqual(self.calls, ["search", "results", (0,)])
        self.now = 310
        self.assertIsNone(batch.take(ax=True))
        self.assertEqual(batch.checkpoint()[0][0].reason, "SOURCE_TIMEOUT")

    def test_new_screen_needs_exact_rebinding_and_unique_active_revision(self):
        def old_binding(_):
            return [replace(INTENT, screen_ref=VIEW.screen_ref)]
        self.stopped(self.packet(), "BINDING_REQUIRED", bindings=old_binding)
        for rows in ((CARD, dict(CARD, version_ref="new")), (dict(CARD, version_ref=None), CARD)):
            report, batch = self.handoff(self.packet(), observe=lambda: (FRESH, rows))
            self.assertEqual(report["status"], "unbound")
            self.assertIsNone(batch.take(ax=True))
            self.assertEqual(batch.checkpoint()[0][0].state, "ambiguous")
        report, batch = self.handoff(self.packet(), bindings=lambda positions: ())
        self.assertEqual(report["bound"], 0)
        self.assertIsNone(batch.take(ax=True))
        self.assertEqual(batch.checkpoint()[0][0].reason, "BINDING_REQUIRED")

    def test_mixed_revisions_hold_the_original_card_and_retried_query(self):
        for retry in (False, True):
            report, batch = self.handoff(self.packet(), reuse_first=retry)
            self.assertEqual(report["status"], "prepared")
            step = batch.take(ax=True)
            if retry:
                self.assertEqual(step.stage, "recheck")
                batch.fail(step, "LOADING", observe=lambda: replace(FRESH))
                step = batch.take(ax=True)
            self.assertEqual((step.stage, step.attempt), ("query", 2 if retry else 1))
            current = batch.advance(step, observe=lambda: replace(SEARCH))
            self.assertEqual(current.stage, "card")
            rows = [CARD, dict(CARD, version_ref=None)]
            self.assertIsNone(batch.advance(current, observe=lambda: (replace(FRESH), rows)))
            self.assertEqual(batch.checkpoint()[0][0].reason, "AX_MISMATCH")

    def test_concurrent_and_nested_calls_cannot_claim_a_second_review(self):
        entered, resume = Event(), Event()
        p = self.packet()
        def select(groups):
            entered.set()
            resume.wait(5)
            return choose(groups)
        with ThreadPoolExecutor(max_workers=1) as pool:
            work = pool.submit(self.handoff, p, select=select)
            try:
                self.assertTrue(entered.wait(5))
                with self.assertRaisesRegex(ValueError, "HEADLINE_INACTIVE"):
                    self.handoff(p)
                with self.assertRaisesRegex(ValueError, "HEADLINE_INACTIVE"):
                    p.finish()
            finally:
                resume.set()
            report, batch = work.result()
        self.assertEqual(report["selected_groups"], [((0, 0),)])
        self.assertEqual(batch.take(ax=True).stage, "recheck")
        self.assertEqual(self.calls.count("search"), 1)
        self.assertIsNone(p._index)
