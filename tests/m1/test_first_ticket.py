"""Anonymous first-screen routing. No GUI, articles, approvals or external reads."""
from dataclasses import replace
import unittest

from trading_system.collection import ReadQueue, ReadRequest
from trading_system.search_timing import timing_summary
from trading_system.targets import recheck_visible

if __package__:
    from .test_query_reuse import card, complete, request, results, visible
else:
    from test_query_reuse import card, complete, request, results, visible


class FirstTicket(unittest.TestCase):
    def setUp(self):
        self.now = 2
        self.a = request("a", version_ref="v")
        self.alias = replace(self.a, origin="alias")
        self.b = request("b")
        self.web = ReadRequest("x", "p", "web", "r", state_ref="s")

    def queue(self, *items, **kwargs):
        options = dict(batch_started=0, batch_seconds=60, source_seconds=10,
                       source_started={"p": 0}, retries=1, ax_window_ref="w", ax_tab_ref="tab",
                       clock=lambda: self.now)
        return ReadQueue(items, **(options | kwargs))

    def test_exact_first_group_then_adjacent_without_skipping_live_checks(self):
        q = self.queue(self.a, self.b, self.alias)
        self.assertTrue(q._offer_first((self.alias, self.b, replace(self.a))))
        self.assertFalse(q._offer_first((self.a, self.alias)))
        self.assertIsNone(q._last_search)
        self.assertEqual((q.history, q.ax_timings()), ((), ()))
        ticket = q.take(ax=True)
        self.assertTrue(q._select_recheck(ticket))
        self.assertIsNone(q.take(ax=True))
        self.now = 4
        seen = []

        def fresh():
            with self.assertRaisesRegex(ValueError, "STALE_TICKET"):
                q.confirm(ticket, card(self.a))
            self.now = 7
            seen.append("first")
            return results(), [visible("a", version_ref="v"), visible("b")]

        opened = recheck_visible(q, ticket, observe=fresh)
        self.assertEqual(seen, ["first"])
        self.assertEqual(opened.stage, "open")
        self.assertTrue(opened.reused_query)
        self.assertIsNone(q._last_search)
        self.assertEqual(q.history, ())
        self.now = 8
        self.assertEqual(complete(q, opened).status, "read")
        with self.assertRaisesRegex(ValueError, "STALE_TICKET"):
            recheck_visible(q, ticket, observe=self.fail)
        first, = q.ax_timings()
        self.assertEqual((first.route, first.query_seconds, first.preparation_seconds,
                          first.card_seconds, first.detail_seconds, first.total_seconds),
                         ("initial_recheck", None, 2, 3, 1, 6))
        next_ticket = q.take(ax=True)
        self.assertTrue(q.can_recheck(next_ticket))
        opened = recheck_visible(q, next_ticket, observe=lambda: (results(), [visible("b")]))
        self.assertEqual(complete(q, opened).status, "read")
        outcomes = q.outcomes()
        self.assertEqual(outcomes["alias"].record_ref, outcomes["a"].record_ref)
        self.assertNotEqual(outcomes["b"].record_ref, outcomes["a"].record_ref)
        self.assertEqual([e.route for e in q.ax_timings()], ["initial_recheck", "recheck"])
        self.assertEqual({r["route"] for r in timing_summary(q)["groups"]},
                         {"initial_recheck", "recheck"})

    def test_only_exact_full_set_of_aliases_and_one_offer(self):
        invalid = [(), [self.a, self.alias], (self.a,), (self.alias,), (self.a, self.a),
                   (self.a, self.alias, self.alias), (None,), (self.a, self.alias, self.web)]
        for name in ("origin", "publisher", "state_ref", "query", "screen_ref", "target_ref",
                     "title", "version_ref"):
            invalid.append((self.a, replace(self.alias, **{name: "other"})))
        invalid.append((self.a, replace(self.alias, version_ref=None)))
        for i, items in enumerate(invalid):
            with self.subTest(case=i):
                q = self.queue(self.a, self.alias, self.web)
                self.assertFalse(q._offer_first(items))
                self.assertFalse(q._offer_first((self.a, self.alias)))
                self.assertFalse(q.can_recheck(q.take(ax=True)))
        for changes in (dict(query="Q"), dict(screen_ref="new"), dict(publisher="P"),
                        dict(state_ref="x")):
            other = replace(self.b, **changes)
            q = self.queue(self.a, other)
            self.assertFalse(q._offer_first((self.a, other)))
        alias = replace(self.alias, screen_ref="new")
        q = self.queue(self.a, alias)
        self.assertFalse(q._offer_first((self.a, alias)))

    def test_no_offer_for_unbound_direct_fallback_or_already_dispatched(self):
        for changes in (dict(query=None), dict(screen_ref=None), dict(state_ref=None)):
            item = replace(self.a, **changes)
            self.assertFalse(self.queue(item)._offer_first((item,)))
        self.assertFalse(self.queue(self.a, source_started={})._offer_first((self.a,)))
        self.assertFalse(self.queue(self.web)._offer_first((self.a,)))
        q = self.queue(self.a, self.web, self.b, fallback_for={"b": "x"})
        self.assertFalse(q._offer_first((self.a, self.b)))
        q = self.queue(self.a)
        ticket = q.take(ax=True)
        self.assertFalse(q._offer_first((self.a,)))
        self.assertFalse(q.can_recheck(ticket))

    def test_discard_and_skipped_first_never_transfer_the_offer(self):
        for offered in (False, True):
            q = self.queue(self.a, self.b)
            if offered:
                self.assertTrue(q._offer_first((self.a, self.b)))
            q._discard_first()
            self.assertFalse(q._offer_first((self.a, self.b)))
            self.assertFalse(q.can_recheck(q.take(ax=True)))
        for checkpoint in (True, False):
            self.now = 2
            q = self.queue(self.a, replace(self.b, publisher="p2"), source_started={"p": 0, "p2": 2})
            self.assertTrue(q._offer_first((self.a,)))
            self.now = 10
            if checkpoint:
                q.expire()
            second = q.take(ax=True)
            self.assertEqual(second.group.request.origin, "b")
            self.assertFalse(q.can_recheck(second))
            self.assertFalse(q._offer_first((second.group.request,)))
            self.assertEqual(q.history[0].reason, "SOURCE_TIMEOUT")
            self.assertEqual(q.ax_timings(), ())

    def test_independent_web_dispatch_does_not_steal_first(self):
        q = self.queue(self.web, self.a, self.b, fallback_for={"b": "x"})
        self.assertTrue(q._offer_first((self.a,)))
        item = q.take(ax=False)
        q.complete(item, record_ref="x", target_ref="r", version_ref=None, state_ref="s")
        self.assertEqual(q.history[-1].reason, "FALLBACK_NOT_NEEDED")
        self.assertTrue(q.can_recheck(q.take(ax=True)))

    def test_expiry_in_preparation_or_mid_list_does_not_allow_open(self):
        for budget, timeout in ((60, "SOURCE_TIMEOUT"), (10, "BATCH_TIMEOUT")):
            self.now = 2
            q = self.queue(self.a, batch_seconds=budget)
            self.assertTrue(q._offer_first((self.a,)))
            ticket = q.take(ax=True)
            self.assertTrue(q._select_recheck(ticket))
            self.now = 10
            self.assertFalse(q.ready(ticket))
            timing, = q.ax_timings()
            self.assertEqual((q.history[0].reason, timing.route, timing.preparation_seconds,
                              timing.card_seconds), (timeout, "initial_recheck", 8, None))
            self.assertFalse(self.queue(self.a, batch_seconds=budget)._offer_first((self.a,)))
        self.now = 2
        q = self.queue(self.a, self.b)
        self.assertTrue(q._offer_first((self.a,)))

        consumed = []

        def partial():
            consumed.append(1)
            yield visible("a", version_ref="v")
            self.now = 10
            consumed.append(2)
            yield visible("b")
            consumed.append(3)

        self.assertIsNone(recheck_visible(q, q.take(ax=True), observe=lambda: (results(), partial())))
        self.assertEqual(consumed, [1, 2])
        self.assertEqual([e.reason for e in q.history], ["SOURCE_TIMEOUT", "AX_HALTED"])

    def test_drift_and_late_ambiguity_halt_the_foreground(self):
        touched = []

        def forbidden():
            touched.append(True)
            yield visible("a", version_ref="v")

        a = visible("a", version_ref="v")
        observations = [(results(**delta), forbidden()) for delta in (
            dict(window_ref="other"), dict(tab_ref="other"), dict(frontmost=False),
            dict(publisher="other"), dict(query="Q"), dict(screen_ref="other"),
            dict(opened_from="tab"), dict(query_focused=True))]
        observations.extend((results(), cards) for cards in (
            [], [visible("a")], [visible("a", version_ref="v2")],
            [a, dict(a, title="other")], [a, {}]))
        for i, observation in enumerate(observations):
            with self.subTest(case=i):
                q = self.queue(self.a, self.b)
                self.assertTrue(q._offer_first((self.a,)))
                ticket = q.take(ax=True)
                self.assertIsNone(recheck_visible(q, ticket, observe=lambda: observation))
                self.assertEqual([e.reason for e in q.history], ["AX_MISMATCH", "AX_HALTED"])
                self.assertIsNone(q.take(ax=True))
                self.assertEqual(touched, [])

    def test_initial_version_still_checked_at_detail_and_receipt(self):
        for change in (dict(version_ref=None), dict(state_ref="other"),
                       dict(view=card(self.a, surface="article", version_ref="v2"))):
            q = self.queue(self.a, self.b)
            self.assertTrue(q._offer_first((self.a,)))
            opened = recheck_visible(q, q.take(ax=True), observe=lambda: (
                results(), [visible("a", version_ref="v")]))
            self.assertEqual(complete(q, opened, **change).status, "gap")
            self.assertIsNone(q.outcomes()["a"].record_ref)
            self.assertIsNone(q.take(ax=True))
            self.assertIsNone(q._last_search)

    def test_transient_retries_normally_under_the_original_deadline(self):
        q = self.queue(self.a, self.b)
        self.assertTrue(q._offer_first((self.a,)))
        ticket = q.take(ax=True)
        self.assertTrue(q._select_recheck(ticket))
        card_ticket = q._begin_recheck(ticket)
        self.assertEqual(q.fail(card_ticket, "LOADING").status, "retry")
        self.now = 7
        retry = q.take(ax=True)
        self.assertEqual((retry.attempt, retry.stage, retry.deadline), (2, "query", ticket.deadline))
        self.assertFalse(q.can_recheck(retry))
        self.assertFalse(q._offer_first((self.a,)))
        confirmed = q.confirm(retry, card(self.a, surface="search", query_focused=True))
        self.assertEqual(complete(q, q.confirm(confirmed, card(self.a))).status, "read")
        self.assertFalse(q.can_recheck(q.take(ax=True)))
        self.assertEqual([e.route for e in q.ax_timings()], ["initial_recheck", "query"])
