"""Position routing cannot expand one approved screen into several reading rights."""
from dataclasses import replace
import json
import unittest

from trading_system.headlines import HeadlineReview
from trading_system.screen_plan import ScreenRequest

if __package__:
    from .test_headlines import CARD, FIRST, SECOND, PROOF, SEARCH, VIEW, NEXT
    from .test_headline_handoff import INTENT, FRESH, choose, authorize
    from .test_query_reuse import request
    from .test_search_batch import evidence
else:
    from test_headlines import CARD, FIRST, SECOND, PROOF, SEARCH, VIEW, NEXT
    from test_headline_handoff import INTENT, FRESH, choose, authorize
    from test_query_reuse import request
    from test_search_batch import evidence


SHARED = tuple(ScreenRequest(p, "batch", "search", shared_ref="intent") for p in (FIRST, SECOND))
SCROLL = ScreenRequest(replace(FIRST, origin="three"), "batch", "scroll", after=SECOND.origin)
RESCAN = ScreenRequest(SCROLL.plan, "batch", "rescan")


class ScreenResults(unittest.TestCase):
    def setUp(self):
        self.now = 20
        self.ticks = 0

    def clock(self):
        self.ticks += 1
        return self.now

    def options(self):
        return dict(batch_started=0, batch_seconds=3600, retries=1, source_started={"p": 10},
                    source_seconds=300, clock=self.clock)

    def packet(self, *rows, **options):
        rows = rows or SHARED
        config = dict(approved=[replace(r, plan=replace(r.plan)) for r in rows], batch_ref="batch",
                      draft=True, untouched=True, no_retries=True)
        return HeadlineReview.from_requests(rows, **(self.options() | config | options))

    def transfer(self, packet, **overrides):
        options = dict(verified=PROOF, select=choose, approve=authorize,
                       search=lambda: replace(SEARCH), observe=lambda: (FRESH, [CARD]),
                       bindings=lambda _: [replace(INTENT, screen_ref="fresh")], reuse_first=True)
        return packet.handoff(**(options | overrides))

    @staticmethod
    def expected(status="review", groups=(), conflicts=()):
        return dict(status=status, groups=groups, conflicts=conflicts,
                    coverage_verified=False, delivered=False)

    def test_unapproved_or_already_active_draft_never_reads_the_clock(self):
        for change in (dict(draft=False), dict(no_retries=1), dict(untouched=False),
                       dict(approved=list(reversed(SHARED))), dict(batch_ref="other")):
            with self.assertRaises(ValueError):
                self.packet(**change)
        with self.assertRaises(ValueError):
            HeadlineReview.from_requests(SHARED, approved=SHARED, batch_ref="batch",
                                         draft=True, untouched=True, no_retries=True, **self.options())
        self.assertEqual(self.ticks, 0)

    def test_plain_review_has_no_implicit_sharing_or_position_router(self):
        p = HeadlineReview((FIRST, SECOND), approved=(FIRST, SECOND), **self.options())
        self.assertEqual(p.timing()["counts"]["planned_screens"], 2)
        with self.assertRaisesRegex(ValueError, "NO_SCREEN_REQUESTS"):
            p.request_groups()
        p.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD]))
        self.assertEqual(p.finish()["status"], "INCOMPLETE")
        with self.assertRaisesRegex(ValueError, "NO_SCREEN_REQUESTS"):
            p.positions_for(0)

    def test_original_projection_is_not_a_cross_screen_report_or_dependent_on_its_copy(self):
        p = self.packet(*SHARED, SCROLL)
        self.assertEqual(p.request_groups(), ((0, 1), (2,)))
        p.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD, CARD]))
        with self.assertRaisesRegex(ValueError, "REVIEW_UNFINISHED"):
            p.positions_for(0)
        other = dict(CARD, target_ref="other")
        p.scan(1, search_view=replace(VIEW), observe=lambda: (NEXT, [other, CARD, other]))
        report = p.finish(verified=PROOF)
        self.assertEqual(report["groups"], [[(0, 0), (0, 1), (1, 1)], [(1, 0), (1, 2)]])
        report["groups"][0].clear()
        before = self.ticks
        for position in (0, 1):
            own = p.positions_for(position)
            self.assertEqual(own, self.expected(groups=((0, 1),)))
            self.assertNotIn("private-marker", json.dumps(own))
            own.clear()
        self.assertEqual(p.positions_for(2), self.expected(groups=((1,), (0, 2))))
        for invalid in (True, -1, 3, "one"):
            with self.assertRaisesRegex(ValueError, "REVIEW_REQUEST"):
                p.positions_for(invalid)
        self.assertFalse(p._intents)
        self.assertEqual(self.ticks, before)

    def test_scroll_and_fresh_search_are_not_interchangeable(self):
        for last, before in ((SCROLL, SEARCH), (RESCAN, replace(VIEW))):
            p = self.packet(*SHARED, last)
            p.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD]))
            calls = []
            self.assertEqual(p.scan(1, search_view=before, observe=lambda: calls.append(1)),
                             "AX_MISMATCH")
            self.assertEqual(calls, [])
            self.assertTrue(p.finish()["foreground_halted"])
            for i in range(3):
                self.assertEqual(p.positions_for(i), self.expected("AX_MISMATCH"))

    def test_previously_consumed_search_and_scroll_objects_cannot_authorize_new_observation(self):
        other_search = replace(RESCAN, action="search")
        for last, stale in ((RESCAN, SEARCH), (other_search, SEARCH), (SCROLL, VIEW)):
            for late, status in ((False, "AX_MISMATCH"), (True, "SOURCE_TIMEOUT")):
                with self.subTest(action=last.action, late=late):
                    self.now = 20
                    p = self.packet(*SHARED, last)
                    p.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD]))
                    if late:
                        self.now = 310
                    calls = []
                    result = p.scan(1, search_view=stale,
                                    observe=lambda: calls.append(1) or (NEXT, [CARD]))
                    self.assertEqual(calls, [])
                    self.assertEqual(result, status)
                    self.assertTrue(p.finish()["foreground_halted"])
                    for i in range(3):
                        self.assertEqual(p.positions_for(i), self.expected(status))
                    self.assertIsNone(p._guard)

            self.now = 20
            fresh = self.packet(*SHARED, last)
            fresh.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD]))
            self.assertEqual(fresh.scan(1, search_view=replace(stale),
                                        observe=lambda: (NEXT, [CARD])), "scanned")
            self.assertEqual(fresh.finish(verified=PROOF)["status"], "review")
            self.assertEqual(fresh.positions_for(2), self.expected(groups=((0,),)))

    def test_plain_review_does_not_accept_a_nonadjacent_old_search_field(self):
        plans = (FIRST, SECOND, SCROLL.plan)
        p = HeadlineReview(plans, approved=plans, **self.options())
        p.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD]))
        p.scan(1, search_view=replace(SEARCH), observe=lambda: (NEXT, [CARD]))
        calls = []
        p.scan(2, search_view=SEARCH, observe=lambda: calls.append(1) or (FRESH, [CARD]))
        self.assertEqual(calls, [])
        self.assertEqual(p.finish()["status"], "AX_MISMATCH")

    def test_each_of_two_scrolls_requires_a_fresh_predecessor(self):
        follow = replace(SCROLL, plan=replace(FIRST, origin="four"), after=SCROLL.plan.origin)
        for shared in (False, True):
            for replay in (0, 1, None):
                plans = (FIRST, SCROLL.plan, follow.plan)
                p = (self.packet(*SHARED, SCROLL, follow) if shared
                     else HeadlineReview(plans, approved=plans, **self.options()))
                p.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD]))
                calls = []
                for i, (prior, view) in enumerate(((VIEW, NEXT), (NEXT, FRESH))):
                    before = prior if i == replay else replace(prior)
                    result = p.scan(i + 1, search_view=before,
                                    observe=lambda: calls.append(i) or (view, [CARD]))
                    if i == replay:
                        self.assertEqual(result, "AX_MISMATCH")
                        break
                    self.assertEqual(result, "scanned")
                self.assertEqual(calls, list(range(2 if replay is None else replay)))
                self.assertEqual(p.finish()["foreground_halted"], replay is not None)
                self.assertIsNone(p._guard)

    def test_planned_intent_is_never_a_physical_screen_reference(self):
        for new in (False, True):
            p = self.packet()
            fake = replace(VIEW, screen_ref="intent")
            fetched = []
            def bad():
                return fake, (fetched.append(1) for _ in range(1))
            if new:
                p.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD]))
                report, batch = self.transfer(p, observe=bad)
                self.assertIsNone(batch)
            else:
                p.scan(0, search_view=SEARCH, observe=bad)
                report = p.finish()
            self.assertEqual(fetched, [])
            self.assertTrue(report["foreground_halted"])
            self.assertEqual(report["status"], "AX_MISMATCH")
            self.assertEqual(p.positions_for(1), self.expected("AX_MISMATCH"))

    def test_approval_and_receipt_are_once_per_physical_group(self):
        p = self.packet()
        p.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD, CARD]))
        attempts = []
        def select(groups):
            attempts.append(tuple(g.positions for g in groups))
            with self.assertRaisesRegex(ValueError, "HEADLINE_INACTIVE"):
                p.positions_for(0)
            return choose(groups)
        report, batch = self.transfer(p, select=select)
        self.assertEqual(attempts, [(((0, 0), (0, 1)),)])
        self.assertEqual((report["status"], report["bound"]), ("prepared", 1))
        for index in (0, 1):
            self.assertEqual(p.positions_for(index), self.expected(groups=((0, 1),)))
        with self.assertRaisesRegex(ValueError, "HEADLINE_INACTIVE"):
            self.transfer(p)
        step = batch.take(ax=True)
        opened = batch.advance(step, observe=lambda: (replace(FRESH), [CARD]))
        item = request("a", target_ref="r", title=CARD["title"], version_ref="v", screen_ref="fresh")
        batch.advance(opened, observe=lambda: evidence(item, "sole"))
        self.assertIsNone(batch.take(ax=True))
        rows, summary = batch.checkpoint()
        self.assertEqual(([r.record_ref for r in rows], summary["read_groups"]), (["sole"], 1))
        self.assertEqual(summary["by_request"], {"awaiting_registration": 1})
        self.assertEqual(p.timing()["counts"]["complete_screens"], 1)

    def test_cancellation_interrupt_and_no_binding_withhold_all_projections(self):
        def cancel(*_):
            raise KeyboardInterrupt
        for reason in ("CANCELLED", "INTERRUPTED", "unbound", "SOURCE_TIMEOUT"):
            p = self.packet()
            p.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD]))
            if reason == "INTERRUPTED":
                with self.assertRaises(KeyboardInterrupt):
                    self.transfer(p, approve=cancel)
            else:
                options = {"CANCELLED": dict(select=lambda _: []),
                           "unbound": dict(bindings=lambda _: []), "SOURCE_TIMEOUT": {}}
                if reason == "SOURCE_TIMEOUT":
                    self.now = 310
                report, batch = self.transfer(p, **options[reason])
                self.assertEqual(report["status"], reason)
                self.assertIsNone(batch.take(ax=True) if batch else None)
            for position in (0, 1):
                self.assertEqual(p.positions_for(position), self.expected(reason))
            self.assertFalse(p._intents)
