"""Opaque routing keys only. No application, articles or external reads."""
from dataclasses import replace
from itertools import product
import unittest

from trading_system.collection import AXView, ReadQueue, ReadRequest
from trading_system.targets import _match_visible, locate, recheck_visible


def request(key, **changes):
    item = ReadRequest(key, "p", "apple_news", "t" + key, state_ref="s",
                       screen_ref="frame", query="q", title="h" + key)
    return replace(item, **changes)


def card(item, **changes):
    view = AXView("w", "tab", True, item.publisher, "card", item.target_ref, item.title,
                  item.screen_ref, item.query, version_ref=item.version_ref)
    return replace(view, **changes)


def results(**changes):
    surface = AXView("w", "tab", True, "p", "results", screen_ref="frame", query="q")
    return replace(surface, **changes)


def visible(key, **changes):
    item = request(key)
    return dict(publisher=item.publisher, title=item.title, target_ref=item.target_ref) | changes


def complete(q, opened, **changes):
    r = opened.group.request
    article = card(r, surface="article", tab_ref="detail", opened_from="tab", query=None)
    receipt = dict(record_ref="ref-" + r.origin, target_ref=r.target_ref,
                   version_ref=r.version_ref, state_ref=r.state_ref, view=article)
    return q.complete(opened, **(receipt | changes))


class QueryReuse(unittest.TestCase):
    def queue(self, *requests, **changes):
        self.now = 0
        options = dict(batch_started=0, batch_seconds=3600, source_seconds=300, retries=1,
                       ax_window_ref="w", ax_tab_ref="tab", clock=lambda: self.now)
        return ReadQueue(requests, **(options | changes))

    def ordinary(self, q, ticket):
        r = ticket.group.request
        if ticket.stage == "query":
            ticket = q.confirm(ticket, card(r, surface="search", query_focused=True))
        opened = q.confirm(ticket, card(r))
        self.assertFalse(opened.reused_query)
        self.assertEqual(complete(q, opened).status, "read")

    def pair(self, *extra, **changes):
        q = self.queue(request("a"), request("b"), *extra, **changes)
        self.ordinary(q, q.take(ax=True))
        t = q.take(ax=True)
        self.assertIs(q.can_recheck(t), True)
        return q, t

    def denied(self, q, ticket):
        self.assertIs(q.can_recheck(ticket), False)
        self.unobserved(q, ticket)

    def unobserved(self, q, ticket):
        calls = []
        with self.assertRaises(ValueError):
            q.recheck(ticket, observe=lambda: calls.append(ticket))
        self.assertFalse(calls)

    def test_adjacent_cards_skip_search_only_and_keep_independent_receipts(self):
        q = self.queue(request("a"), request("b"), request("c"), request("d", target_ref="tb", title="hb"))
        first = q.take(ax=True)
        self.denied(q, first)
        self.ordinary(q, first)
        observed = []
        for key in ("b", "c"):
            self.now += 1
            ticket = q.take(ax=True)
            self.assertIs(q.can_recheck(ticket), True)
            self.assertIsNone(q.take(ax=True))
            self.unobserved(q, replace(ticket))

            def observe():
                observed.append(key)
                return card(request(key))

            opened = q.recheck(ticket, observe=observe)
            self.assertEqual((opened.stage, opened.tab_ref, opened.attempt), ("open", "tab", 1))
            self.assertTrue(opened.reused_query)
            self.assertEqual((opened.started, opened.deadline), (ticket.started, first.deadline))
            self.assertIsNone(q.outcomes()[key].record_ref)
            self.unobserved(q, ticket)
            self.denied(q, opened)
            with self.assertRaises(ValueError):
                complete(q, ticket)
            self.assertEqual(complete(q, opened).status, "read")
        self.assertEqual(observed, ["b", "c"])
        self.assertEqual([entry.ticket.reused_query for entry in q.history], [False, True, True])
        self.assertEqual({key: row.record_ref for key, row in q.outcomes().items()},
                         {"a": "ref-a", "b": "ref-b", "c": "ref-c", "d": "ref-b"})
        fresh = self.queue(request("c"))
        self.denied(fresh, fresh.take(ax=True))

    def test_exact_scope_and_nonempty_metadata_on_both_sides(self):
        cases = [dict(publisher="other"), dict(channel="other", ax=True),
                 dict(query="Q"), dict(query="q "), dict(query=None), dict(state_ref=None),
                 dict(state_ref="other"), dict(screen_ref="other"), dict(screen_ref=None, version_ref="v")]
        for change in cases:
            for side in (0, 1):
                with self.subTest(change=change, side=side):
                    items = [request("a"), request("b")]
                    items[side] = replace(items[side], **change)
                    q = self.queue(*items)
                    self.ordinary(q, q.take(ax=True))
                    self.denied(q, q.take(ax=True))
        for both in (dict(state_ref=None), dict(query=None), dict(channel="other", ax=True),
                     dict(screen_ref=None, version_ref="v")):
            q = self.queue(request("a", **both), request("b", **both))
            self.ordinary(q, q.take(ax=True))
            self.denied(q, q.take(ax=True))

    def test_versioned_read_can_be_shared_across_screens_but_search_cannot(self):
        for key in ("a", "b"):
            for screen in ("other", None):
                a, b = request("a", version_ref="u"), request("b", version_ref="v")
                extra = replace(a if key == "a" else b, origin="c", screen_ref=screen)
                q = self.queue(a, b, extra)
                self.ordinary(q, q.take(ax=True))
                second = q.take(ax=True)
                self.denied(q, second)
                self.ordinary(q, second)
                self.assertEqual(len(q.history), 2)
                self.assertEqual(q.outcomes()["c"].leader, key)

    def test_gap_intervening_query_retry_and_fallback_do_not_reuse(self):
        q, t = self.pair(request("c"))
        self.assertEqual(q.fail(t, "NOT_FOUND").status, "gap")
        self.denied(q, q.take(ax=True))
        q = self.queue(request("a"), request("b", query="x"), request("c"))
        self.ordinary(q, q.take(ax=True))
        self.ordinary(q, q.take(ax=True))
        self.denied(q, q.take(ax=True))
        q, t = self.pair(request("c"))
        self.assertEqual(q.fail(t, "TRANSIENT").status, "retry")
        retry = q.take(ax=True)
        self.denied(q, retry)
        self.ordinary(q, retry)
        self.denied(q, q.take(ax=True))
        parent = ReadRequest("x", "p", "web", "tx", "v", "s")
        q = self.queue(parent, request("a"), request("b"), fallback_for={"b": "x"})
        self.assertEqual(q.fail(q.take(ax=False), "PARTIAL").status, "gap")
        self.ordinary(q, q.take(ax=True))
        self.denied(q, q.take(ax=True))

    def test_missing_or_mismatched_observation_halts_foreground_only(self):
        base = card(request("b"))
        changed = [replace(base, **{field: "x"}) for field in
                   ("publisher", "query", "window_ref", "tab_ref", "screen_ref", "title", "target_ref")]
        for view in [None, card(request("a")), replace(base, surface="search"),
                     replace(base, surface="article"), replace(base, frontmost=False),
                     replace(base, version_ref=" "), *changed]:
            with self.subTest(view=view):
                web = ReadRequest("d", "p", "web", "t", "v", "s")
                q, ticket = self.pair(request("c"), web)
                self.assertIsNone(q.recheck(ticket, observe=lambda: view))
                self.assertIsNone(q.take(ax=True))
                self.assertEqual(q.outcomes()["b"].status, "gap")
                self.assertEqual(q.outcomes()["c"].reason, "AX_HALTED")
                self.assertEqual(q.take(ax=False).group.origins, ("d",))
                with self.assertRaises(ValueError):
                    complete(q, ticket)

    def test_observation_exception_is_quarantined_without_its_text(self):
        def observe():
            raise RuntimeError("opaque-marker")

        q, ticket = self.pair(request("c"))
        self.assertIsNone(q.recheck(ticket, observe=observe))
        self.assertNotIn("opaque-marker", repr(q.history))
        self.assertEqual(q.outcomes()["b"].status, "gap")
        self.assertEqual(q.outcomes()["c"].reason, "AX_HALTED")

    def test_time_spent_rechecking_counts_against_both_original_deadlines(self):
        for batch, expected in ((3600, "SOURCE_TIMEOUT"), (20, "BATCH_TIMEOUT")):
            q, ticket = self.pair(batch_seconds=batch)
            self.now = ticket.deadline - 1

            def observe():
                self.now += 1
                return card(request("b"))

            self.assertIsNone(q.recheck(ticket, observe=observe))
            self.assertEqual(q.outcomes()["b"].reason, expected)
            self.assertIsNone(q.outcomes()["b"].record_ref)
            self.assertIsNone(q.take(ax=True))

    def test_expired_before_observation_does_not_invoke_observer(self):
        q, ticket = self.pair()
        self.now = ticket.deadline
        self.assertFalse(q.can_recheck(ticket))
        calls = []
        self.assertIsNone(q.recheck(ticket, observe=lambda: calls.append("late")))
        self.assertFalse(calls)
        self.assertEqual(q.outcomes()["b"].reason, "SOURCE_TIMEOUT")

    def test_expiry_during_observation_cannot_reactivate_the_ticket(self):
        q, ticket = self.pair(request("c"))
        rejected = []

        def observe():
            try:
                q.confirm(ticket, card(request("b"), surface="search", query_focused=True))
            except ValueError as exc:
                rejected.append(str(exc))
            self.now = ticket.deadline
            q.expire()
            return card(request("b"))

        self.assertIsNone(q.recheck(ticket, observe=observe))
        self.assertEqual(rejected, ["STALE_TICKET"])
        self.assertEqual([entry.reason for entry in q.history], [None, "SOURCE_TIMEOUT", "AX_HALTED"])
        self.assertIsNone(q.take(ax=True))

    def test_pinned_version_cannot_disappear_or_change_on_the_rechecked_card(self):
        for version in (None, "u"):
            b = request("b", version_ref="v")
            q = self.queue(request("a"), b, request("c"))
            self.ordinary(q, q.take(ax=True))
            ticket = q.take(ax=True)
            self.assertTrue(q.can_recheck(ticket))
            self.assertIsNone(q.recheck(ticket, observe=lambda: card(b, version_ref=version)))
            self.assertEqual(q.outcomes()["b"].reason, "AX_MISMATCH")
            self.assertEqual(q.outcomes()["c"].reason, "AX_HALTED")

    def test_fresh_article_state_and_receipt_still_required(self):
        b = request("b")
        detail = card(b, surface="article", version_ref="v")
        for change in (dict(view=card(b)), dict(view=replace(detail, target_ref="ta")),
                       dict(view=replace(detail, tab_ref="unknown")), dict(view=replace(detail, version_ref=None)),
                       dict(target_ref="ta"), dict(version_ref="other"), dict(state_ref="other")):
            with self.subTest(change=change):
                q, ticket = self.pair(request("c"))
                opened = q.recheck(ticket, observe=lambda: card(b, version_ref="v"))
                result = complete(q, opened, **(dict(view=detail, version_ref="v") | change))
                self.assertEqual(result.status, "gap")
                self.assertIsNone(q.outcomes()["b"].record_ref)
                self.assertIsNone(q.take(ax=True))

    def test_version_first_seen_during_recheck_constrains_loading_retry(self):
        q, ticket = self.pair()
        opened = q.recheck(ticket, observe=lambda: card(request("b"), version_ref="v"))
        self.assertEqual(q.fail(opened, "LOADING").status, "retry")
        retry = q.take(ax=True)
        self.denied(q, retry)
        self.assertEqual((retry.attempt, retry.deadline), (2, ticket.deadline))
        checked = q.confirm(retry, card(request("b"), surface="search", query_focused=True))
        self.assertIsNone(q.confirm(checked, card(request("b"), version_ref="new")))
        self.assertEqual(q.outcomes()["b"].reason, "AX_MISMATCH")

    def test_visible_first_or_last_card_matches_exact_target_not_position(self):
        target = visible("b")
        others = [visible("a", title="hb"), visible("c", publisher="other", title="hb")]
        for cards in ([target, *others], [*others, target]):
            q, ticket = self.pair()
            opened = recheck_visible(q, ticket, observe=lambda: (results(), iter(cards)))
            self.assertEqual((opened.stage, opened.reused_query), ("open", True))
            self.assertEqual(complete(q, opened).record_ref, "ref-b")

    def test_visible_requires_the_actual_results_surface_and_verbatim_query(self):
        changes = [dict(window_ref="other"), dict(tab_ref="other"), dict(frontmost=False),
                   dict(publisher="other"), dict(screen_ref="other"), dict(opened_from="tab"),
                   dict(surface="article"), dict(surface="search"), dict(surface="card"),
                   dict(title="hb"), dict(target_ref="tb"), dict(version_ref="v"),
                   dict(query=None), dict(query="Q"), dict(query="q "), dict(query_focused=True)]
        for change in changes:
            with self.subTest(change=change):
                q, ticket = self.pair(request("c"))
                view = results(**change)
                self.assertIsNone(recheck_visible(q, ticket, observe=lambda: (view, [visible("b")])))
                self.assertEqual(q.outcomes()["b"].reason, "AX_MISMATCH")
                self.assertEqual(q.outcomes()["c"].reason, "AX_HALTED")

    def test_visible_ref_conflicts_and_multiple_revisions_of_an_unpinned_target(self):
        target = visible("b", version_ref="v")
        for other in (visible("b"), dict(target, title="other"), dict(target, publisher="other"),
                      dict(target, version_ref="u")):
            for cards in ([target, other], [other, target]):
                with self.subTest(cards=cards):
                    q, ticket = self.pair(request("c"))
                    self.assertIsNone(recheck_visible(q, ticket, observe=lambda: (results(), cards)))
                    self.assertEqual(q.outcomes()["b"].reason, "AX_MISMATCH")
                    self.assertIsNone(q.outcomes()["b"].record_ref)
                    self.assertIsNone(q.take(ax=True))

    def test_wrong_window_or_deadline_stops_before_lazy_card_access(self):
        for fault, count in (("wrong", 0), ("due", 0), ("midway", 1)):
            q, ticket = self.pair()
            visits = []

            def cards():
                for key in ("b", "a", "c"):
                    visits.append(key)
                    if fault == "midway":
                        self.now = ticket.deadline
                    yield visible(key)

            def observe():
                if fault == "due":
                    self.now = ticket.deadline
                return results(window_ref="other" if fault == "wrong" else "w"), cards()

            self.assertIsNone(recheck_visible(q, ticket, observe=observe))
            self.assertEqual(len(visits), count)
            self.assertEqual(q.outcomes()["b"].reason,
                             "AX_MISMATCH" if fault == "wrong" else "SOURCE_TIMEOUT")

    def test_single_resource_scan_agrees_with_original_index_in_both_orders(self):
        choices = [visible("b", version_ref=v, **change)
                   for v in (None, "u", "v")
                   for change in ({}, {"title": "hb "}, {"publisher": "other"}, {"target_ref": "ta"})]
        for version in (None, "v", "missing"):
            item = request("b", version_ref=version)
            target = dict(visible("b", version_ref=version), origin=item.origin, state_ref=item.state_ref)
            for cards in product(choices, repeat=3):
                result = locate(screen_ref=item.screen_ref, cards=cards, targets=[target], query=item.query)
                ref = result.groups[0].request if result.groups else None
                expected = (ref.target_ref, ref.version_ref) if ref else None
                self.assertEqual(_match_visible(item, iter(cards)), expected, (version, cards))

    def test_unrelated_bad_card_or_interruption_after_match_invalidates_scan(self):
        for tail in ("error", visible("a", title=" "), visible("a", extra="x"), visible("a", version_ref=0)):
            q, ticket = self.pair(request("c"))

            def cards():
                yield visible("b")
                if tail == "error":
                    raise RuntimeError("incomplete")
                yield tail

            self.assertIsNone(recheck_visible(q, ticket, observe=lambda: (results(), cards())))
            self.assertEqual(q.outcomes()["b"].reason, "AX_MISMATCH")
            self.assertIsNone(q.outcomes()["b"].record_ref)
            self.assertEqual(q.outcomes()["c"].reason, "AX_HALTED")

    def test_late_revision_match_ignores_other_names_only_for_different_revisions(self):
        hit = visible("b", version_ref="v")
        off = dict(hit, title="other", version_ref="u")
        for cards in ([hit, off, hit], [off, hit, hit]):
            q, ticket = self.pair()
            opened = recheck_visible(q, ticket, observe=lambda: (results(), iter(cards)))
            self.assertEqual(opened.stage, "open")
            self.assertEqual(complete(q, opened).status, "gap")  # Receipt and detail are missing v.

    def test_visible_pinned_revision_must_be_present_and_consistent(self):
        b = request("b", version_ref="v")
        target, old = visible("b", version_ref="v"), visible("b", version_ref="u")
        for cards, allowed in (([], False), ([visible("b")], False), ([old], False),
                               ([target, dict(target, title="other")], False),
                               ([target, old], True), ([old, target], True)):
            with self.subTest(cards=cards):
                q = self.queue(request("a"), b)
                self.ordinary(q, q.take(ax=True))
                opened = recheck_visible(q, q.take(ax=True), observe=lambda: (results(), cards))
                if allowed:
                    self.assertTrue(opened.reused_query)
                    self.assertEqual(complete(q, opened).status, "read")
                else:
                    self.assertIsNone(opened)
                    self.assertEqual(q.outcomes()["b"].reason, "AX_MISMATCH")
