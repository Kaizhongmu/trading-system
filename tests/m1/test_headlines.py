"""No titles in a screen permit. No work tickets in a headline report."""
from dataclasses import replace
import json
import unittest
import weakref

from trading_system.collection import AXView
from trading_system.headlines import HeadlineReview, ScreenPlan
from trading_system.triage import Target


FIRST = ScreenPlan("one", "apple_news", "p", "q", "s", "w", "tab")
SECOND = replace(FIRST, origin="two")
SEARCH = AXView("w", "tab", True, "p", "search", query="q", query_focused=True)
VIEW = AXView("w", "tab", True, "p", "results", query="q", screen_ref="frame")
NEXT = replace(VIEW, screen_ref="next")
CARD = dict(publisher="p", title="private-marker", target_ref="r", version_ref="v")
PROOF = frozenset({("p", "private-marker", "r", "v")})


class Headlines(unittest.TestCase):
    def setUp(self):
        self.now = 11
        self.options = dict(batch_started=0, batch_seconds=3600, source_seconds=300,
                            retries=1, source_started={"p": 10}, clock=lambda: self.now)

    def packet(self, *plans, **changes):
        plans = plans or (FIRST,)
        return HeadlineReview(plans, **(dict(self.options, approved=plans) | changes))

    def closed(self, packet, status, halted=None):
        result = packet.finish()
        if halted is None:
            halted = status in ("AX_MISMATCH", "INTERRUPTED", "INVALID_CLOCK")
        self.assertEqual(result, dict(status=status, groups=[], conflicts=[], foreground_halted=halted,
                                     coverage_verified=False, delivered=False))
        self.assertIsNone(packet._index)
        self.assertIsNone(packet._guard)
        with self.assertRaisesRegex(ValueError, "HEADLINE_INACTIVE"):
            packet.finish()
        with self.assertRaisesRegex(ValueError, "HEADLINE_INACTIVE"):
            packet.scan(0, search_view=SEARCH, observe=self.fail)

    def test_unknown_title_is_an_intent_to_screen_only(self):
        with self.assertRaisesRegex(ValueError, "TARGET_ID"):
            Target("one", "p", "apple_news", "s", query="q")
        packet = self.packet(FIRST, SECOND)
        ref = weakref.ref(packet._index)
        self.assertFalse(hasattr(packet, "take"))
        for i, before, surface in ((0, SEARCH, VIEW), (1, replace(VIEW), NEXT)):
            self.assertEqual(packet.scan(i, search_view=before,
                                         observe=lambda: (surface, iter((CARD, CARD)))), "scanned")
        result = packet.finish(verified=PROOF)
        self.assertEqual(result, dict(status="review", groups=[[(0, 0), (0, 1), (1, 0), (1, 1)]],
                                     foreground_halted=False,
                                     conflicts=[], coverage_verified=False, delivered=False))
        self.assertNotIn("private-marker", json.dumps(result))
        self.assertIsNone(ref())
        with self.assertRaisesRegex(ValueError, "HEADLINE_INACTIVE"):
            packet.finish()

    def test_scopes_origins_permissions_and_starts_are_explicit(self):
        for change in (dict(channel="web"), dict(origin=" "), dict(tab_ref=1),
                       dict(query=""), dict(publisher=None), dict(window_ref=[]), dict(state_ref=True)):
            with self.assertRaises(ValueError):
                replace(FIRST, **change)
        for change in (dict(approved=[]), dict(approved=[SECOND]), dict(approved=[FIRST, FIRST]),
                       dict(approved=[replace(FIRST, state_ref="other")]), dict(source_started={}),
                       dict(source_started={"p": 12}), dict(source_started={"p": -1}),
                       dict(source_started={"p": 0, "unplanned": 0}), dict(retries=True),
                       dict(batch_seconds=3601), dict(source_seconds=301), dict(batch_started=11)):
            with self.assertRaises(ValueError):
                self.packet(**change)
        for extra in (FIRST, replace(SECOND, tab_ref="other"), replace(SECOND, window_ref="other")):
            with self.assertRaises(ValueError):
                self.packet(FIRST, extra)

    def test_wrong_order_consumes_attempt_and_never_observes(self):
        for i in (False, -1, 1, "0"):
            packet = self.packet(FIRST, SECOND)
            calls = []
            with self.assertRaisesRegex(ValueError, "HEADLINE_ORDER"):
                packet.scan(i, search_view=SEARCH, observe=lambda: calls.append(i))
            self.assertFalse(calls)
            self.closed(packet, "HEADLINE_ORDER")

    def test_review_before_final_screen_is_never_a_partial_shortlist(self):
        packet = self.packet(FIRST, SECOND)
        packet.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD]))
        self.closed(packet, "INCOMPLETE")

    def test_scrolling_needs_exact_predecessor_and_new_screen(self):
        for before, view, p in ((VIEW, VIEW, SECOND), (NEXT, NEXT, SECOND),
                                (VIEW, NEXT, replace(SECOND, state_ref="s2")),
                                (VIEW, NEXT, replace(SECOND, query="Q")),
                                (replace(VIEW, query_focused=True), NEXT, SECOND)):
            packet = self.packet(FIRST, p)
            self.assertEqual(packet.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD])), "scanned")
            packet.scan(1, search_view=replace(before), observe=lambda: (view, [CARD]))
            self.closed(packet, "AX_MISMATCH")

    def test_reject_wrong_view_without_new_calls_or_card_access(self):
        calls = []
        for v in (None, VIEW, replace(SEARCH, query="Q"), replace(SEARCH, target_ref="t"),
                  replace(SEARCH, query_focused=False), replace(SEARCH, window_ref="other"),
                  replace(SEARCH, opened_from="s"), replace(SEARCH, title="t")):
            packet = self.packet()
            packet.scan(0, search_view=v, observe=lambda: calls.append(1))
            self.closed(packet, "AX_MISMATCH")
        for change in (dict(frontmost=False), dict(publisher="other"), dict(query="q "),
                       dict(tab_ref="other"), dict(target_ref="r"), dict(query_focused=True),
                       dict(surface="card"), dict(screen_ref=None), dict(opened_from="tab")):
            packet = self.packet()
            packet.scan(0, search_view=SEARCH, observe=lambda: (
                replace(VIEW, **change), (calls.append(1) for _ in (0,))))
            self.closed(packet, "AX_MISMATCH")
        self.assertFalse(calls)

    def test_empty_or_broken_second_screen_revokes_first(self):
        def late_error():
            yield CARD
            raise RuntimeError("private-marker")
        for stream in ([], iter(()), late_error(), [CARD, dict(CARD, body="private-marker")]):
            packet = self.packet(FIRST, SECOND)
            packet.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD]))
            observed = []
            packet.scan(1, search_view=replace(SEARCH),
                        observe=lambda: observed.append(1) or (NEXT, stream))
            self.assertEqual(observed, [1])
            self.assertIsNone(packet._index)
            self.closed(packet, "AX_MISMATCH")

    def test_operator_interrupt_cannot_resume_a_partly_scanned_frame(self):
        packet = self.packet()
        def stop():
            yield CARD
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            packet.scan(0, search_view=SEARCH, observe=lambda: (VIEW, stop()))
        self.closed(packet, "INTERRUPTED")

    def test_nested_finalization_cannot_seal_a_partial_view(self):
        packet = self.packet()
        refused = []
        def rows():
            yield CARD
            for action in (packet.finish, lambda: packet.scan(0, search_view=SEARCH, observe=self.fail)):
                try:
                    action()
                except ValueError as exc:
                    refused.append(str(exc))
            yield dict(CARD, title="changed")
        packet.scan(0, search_view=SEARCH, observe=lambda: (VIEW, rows()))
        self.assertEqual(refused, ["HEADLINE_INACTIVE"] * 2)
        self.assertEqual(packet.finish()["conflicts"], [(0, 0), (0, 1)])

    def test_source_deadline_stops_a_lazy_screen_midway(self):
        calls = []
        def rows():
            for at in (11, 309, 310, 311):
                self.now = at
                calls.append(at)
                yield CARD
        packet = self.packet()
        packet.scan(0, search_view=SEARCH, observe=lambda: (VIEW, rows()))
        self.closed(packet, "SOURCE_TIMEOUT")
        self.assertEqual(calls, [11, 309, 310])

    def test_already_observed_search_or_scroll_identity_counts_at_cutoff(self):
        calls = []
        for scroll in (False, True):
            for valid in (False, True):
                self.now = 11
                packet = self.packet(FIRST, SECOND)
                if scroll:
                    packet.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD]))
                self.now = 310
                before = replace(VIEW if scroll else SEARCH, frontmost=valid)
                packet.scan(int(scroll), search_view=before, observe=lambda: calls.append(1))
                self.closed(packet, "SOURCE_TIMEOUT", halted=not valid)
        self.assertFalse(calls)

    def test_concurrent_fault_suspends_foreground_even_at_source_cutoff(self):
        def at_end(empty):
            if not empty:
                yield CARD
            self.now = 310
            if not empty:
                raise OSError("private-marker")

        for case in ("focus", "window", "failed", "empty", "interrupted", "timeout"):
            self.now = 11
            packet = self.packet()
            calls = []

            def observe():
                calls.append(case)
                if case in ("empty", "interrupted"):
                    return VIEW, at_end(case == "empty")
                self.now = 310
                if case == "failed":
                    raise RuntimeError("private-marker")
                view = replace(VIEW, frontmost=case != "focus",
                               window_ref="other" if case == "window" else "w")
                return view, (calls.append("card") for _ in (0,))

            packet.scan(0, search_view=SEARCH, observe=observe)
            self.closed(packet, "SOURCE_TIMEOUT", halted=case != "timeout")
            self.assertEqual(calls, [case])

    def test_expiry_before_first_and_during_independent_check(self):
        calls = []
        for stage in ("before", "after"):
            self.now = 11
            packet = self.packet(batch_seconds=12)
            if stage == "before":
                self.now = 12
                packet.scan(0, search_view=SEARCH, observe=lambda: calls.append(1))
            else:
                packet.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD]))
                self.now = 12
            self.closed(packet, "BATCH_TIMEOUT")
        self.assertFalse(calls)

    def test_earlier_source_must_still_be_valid_at_handoff(self):
        other = replace(SECOND, publisher="other")
        packet = self.packet(FIRST, other, source_started={"p": 0, "other": 10})
        packet.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD]))
        packet.scan(1, search_view=replace(SEARCH, publisher="other"),
                    observe=lambda: (replace(NEXT, publisher="other"),
                                     [dict(CARD, publisher="other", target_ref="b")]))
        self.now = 300
        self.closed(packet, "SOURCE_TIMEOUT")

    def test_clock_fault_and_unsigned_revision_no_replay(self):
        for now in (float("nan"), 10, False):
            self.now = 11
            packet = self.packet()
            packet.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD]))
            self.now = now
            self.closed(packet, "INVALID_CLOCK")
        self.now = 11
        for invalid in (set(PROOF), frozenset({"abcd"}), frozenset({("p", "t", "r", "")})):
            packet = self.packet()
            packet.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD]))
            with self.assertRaisesRegex(ValueError, "HEADLINE_PROOFS"):
                packet.finish(verified=invalid)
            self.assertIsNone(packet._index)
            with self.assertRaisesRegex(ValueError, "HEADLINE_INACTIVE"):
                packet.finish()
