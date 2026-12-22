"""Original queue and approval boundaries, exercised with opaque tokens only."""
from dataclasses import replace
import unittest

from trading_system.collection import ReadQueue, ReadRequest
from trading_system.triage import Target, check_scope

if __package__:
    from .test_query_reuse import card, complete, request
else:
    from test_query_reuse import card, complete, request


class SearchScope(unittest.TestCase):
    def setUp(self):
        self.now = 30
        self.item = request("a")
        self.web = ReadRequest("w", "p", "web", "t")

    def queue(self, *items, **changes):
        options = dict(batch_started=10, batch_seconds=600, source_seconds=60, retries=1,
                       ax_window_ref="w", ax_tab_ref="tab", clock=lambda: self.now)
        return ReadQueue(items, **(options | changes))

    def test_query_and_card_require_correct_focus_and_no_parent(self):
        search = card(self.item, surface="search", query_focused=True)
        for view in (replace(search, query_focused=False), replace(search, opened_from="tab"),
                     replace(search, opened_from="tab", query="other"),
                     card(self.item, opened_from="tab"), card(self.item, query_focused=True)):
            with self.subTest(surface=view.surface, focused=view.query_focused, echo=view.query):
                q = self.queue(self.item, request("b"))
                ticket = q.take(ax=True)
                if view.surface == "card":
                    ticket = q.confirm(ticket, search)
                self.assertIsNone(q.confirm(ticket, view))
                self.assertEqual([e.reason for e in q.history], ["AX_MISMATCH", "AX_HALTED"])
                self.assertIsNone(q.take(ax=True))

    def test_article_has_no_search_focus_and_exact_parent_only_on_new_tab(self):
        item = request("a", query=None)
        for tab, parent, focused, ok in (
            ("tab", None, False, True), ("new", "tab", False, True),
            ("tab", "tab", False, False), ("tab", "other", False, False),
            ("new", None, False, False), ("new", "other", False, False),
            ("new", "tab", True, False), ("tab", None, True, False),
        ):
            with self.subTest(tab=tab, parent=parent, focused=focused):
                q = self.queue(item)
                opened = q.confirm(q.take(ax=True), card(item))
                view = card(item, surface="article", tab_ref=tab, opened_from=parent,
                            query_focused=focused)
                result = complete(q, opened, view=view)
                self.assertEqual((result.status, result.reason),
                                 ("read", None) if ok else ("gap", "AX_MISMATCH"))
                self.assertEqual(result.record_ref is not None, ok)

    def test_scope_binds_exact_query_and_frame_even_for_direct_or_versioned_reads(self):
        for query in ("q", None):
            intent = Target("a", "p", "apple_news", "s", title="ha", query=query,
                            screen_ref="frame")
            item = replace(self.item, query=query, version_ref="v")
            with self.assertRaisesRegex(ValueError, "UNBOUND_TARGET"):
                check_scope([intent], [item], approved=[intent])
            target = replace(intent, target_ref=item.target_ref, version_ref="v")
            self.assertEqual(check_scope([target], [item], approved=[target]), (item,))
            for change in (dict(query="Q"), dict(query="q "), dict(query=None if query else "q"),
                           dict(screen_ref="Frame"), dict(screen_ref=None)):
                with self.subTest(query=query, change=change), self.assertRaisesRegex(
                        ValueError, "^UNBOUND_AX_REQUEST$"):
                    check_scope([target], [replace(item, **change)], approved=[target])
            unknown = replace(target, screen_ref=None)
            for candidate in (item, replace(item, screen_ref=None)):
                with self.subTest(query=query, unknown=candidate.screen_ref), self.assertRaisesRegex(
                        ValueError, "^UNBOUND_AX_REQUEST$"):
                    check_scope([unknown], [candidate], approved=[unknown])
            for change in (dict(query="other"), dict(screen_ref="other")):
                with self.assertRaisesRegex(ValueError, "^UNAPPROVED_REQUEST$"):
                    check_scope([replace(target, **change)], [replace(item, **change)],
                                approved=[target])

    def test_first_scan_deadline_shared_by_both_lanes_and_retry(self):
        for budget, deadline, reason in ((600, 75, "SOURCE_TIMEOUT"), (40, 50, "BATCH_TIMEOUT")):
            self.now = 30
            q = self.queue(self.item, self.web, source_started={"p": 15}, batch_seconds=budget)
            first = q.take(ax=True)
            web = q.take(ax=False)
            self.now = deadline - 0.25
            self.assertEqual(q.fail(first, "LOADING").status, "retry")
            retry = q.take(ax=True)
            self.assertEqual([t.deadline for t in (first, web, retry)], [deadline] * 3)
            self.assertTrue(q.ready(retry))
            self.now = deadline
            self.assertFalse(q.ready(retry))
            self.assertFalse(q.ready(web))
            self.assertEqual([e.reason for e in q.history], ["LOADING", reason, reason])
            with self.assertRaisesRegex(ValueError, "^STALE_TICKET$"):
                q.ready(retry)

    def test_expired_discovery_skips_both_lanes_before_dispatch(self):
        self.now = 75
        q = self.queue(self.item, self.web, source_started={"p": 15})
        self.assertIsNone(q.take(ax=True))
        self.assertIsNone(q.take(ax=False))
        self.assertEqual([(e.ticket.attempt, e.reason) for e in q.history],
                         [(0, "SOURCE_TIMEOUT")] * 2)
        self.assertEqual(q.ax_timings(), ())

    def test_source_start_requires_known_publisher_and_finite_in_batch_time(self):
        invalid = ([], {"other": 15}, {"p": 9}, {"p": 31}, {"p": None}, {"p": "15"},
                   {"p": float("nan")}, {"p": float("inf")}, {"p": 10**400})
        for index, bad in enumerate(invalid):
            with self.subTest(case=index), self.assertRaisesRegex(ValueError, "^SOURCE_START$"):
                self.queue(self.item, source_started=bad)
        with self.assertRaisesRegex(ValueError, "^SOURCE_START$"):
            self.queue(self.item, batch_started=0, source_started={"p": True})
        for start in (10, self.now):
            q = self.queue(self.item, source_started={"p": start})
            self.assertEqual(q.take(ax=True).deadline, start + 60)
