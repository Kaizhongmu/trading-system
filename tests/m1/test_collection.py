"""Queue invariants on opaque routing tokens, without article records or GUI."""
from dataclasses import replace
import unittest

from trading_system.collection import AXView, ReadQueue, ReadRequest, plan


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.item = ReadRequest("a", "p", "c", "t", "v", "s")
        self.ax = replace(self.item, channel="apple_news", query="q", title="h",
                          screen_ref="frame", version_ref=None)
        self.view = AXView("w", "tab", True, "p", "card", "t", "h", "frame", "q")
        self.search = replace(self.view, surface="search", query_focused=True)

    def queue(self, *requests, **limits):
        settings = dict(batch_started=0, batch_seconds=3600, source_seconds=300,
                        retries=1, ax_window_ref="w", ax_tab_ref="tab", clock=lambda: self.now)
        return ReadQueue(requests, **{**settings, **limits})

    def done(self, q, t, **overrides):
        r = t.group.request
        fields = dict(record_ref="receipt", target_ref=r.target_ref,
                      version_ref=r.version_ref, state_ref=r.state_ref)
        return q.complete(t, **{**fields, **overrides})

    def test_plan_keeps_all_origins_and_separates_states(self):
        r = self.item
        self.assertEqual(plan([r, replace(r, origin="b", screen_ref="2")])[0].origins,
                         ("a", "b"))
        for field in ("publisher", "channel", "target_ref", "version_ref",
                      "title", "query", "state_ref"):
            self.assertEqual(len(plan([r, replace(r, origin="b", **{field: "x"})])), 2)
        for r in [replace(r, state_ref=None), replace(r, version_ref=None)]:
            self.assertEqual(len(plan([r, replace(r, origin="b")])), 2)
        with self.assertRaises(ValueError):
            plan([r, r])
        for field in ("origin", "target_ref", "version_ref", "state_ref"):
            with self.assertRaises(ValueError):
                replace(r, **{field: "  "})

    def test_unversioned_only_same_snapshot(self):
        a = self.ax
        b = replace(a, origin="b")
        c = replace(a, origin="c", screen_ref="other")
        self.assertEqual([x.origins for x in plan([a, c, b])], [("a", "b"), ("c",)])
        self.assertEqual(plan([b])[0].requests, (b,))

    def test_recover_partial_without_rereading_successes(self):
        q = self.queue(self.item, replace(self.item, origin="b", target_ref="t2"),
                       replace(self.item, origin="c"))
        a, b = q.take(ax=False), q.take(ax=False)
        self.assertEqual(self.done(q, a).status, "read")
        self.now = 299
        self.assertEqual(q.fail(b, "INTERRUPTED").status, "retry")
        retry = q.take(ax=False)
        self.assertEqual((retry.attempt, retry.group.origins, retry.deadline),
                         (2, ("b",), 300))
        with self.assertRaises(ValueError):
            self.done(q, b)
        self.assertEqual(self.done(q, retry).status, "read")
        self.assertIsNone(q.take(ax=False))
        self.assertEqual(q.history[0].ticket.group.origins, ("a", "c"))

    def test_one_retry_shared_by_source_and_failure_kept(self):
        q = self.queue(self.item, replace(self.item, origin="b", channel="fallback"))
        for status in ("retry", "gap", "gap"):
            self.assertEqual(q.fail(q.take(ax=False), "TRANSIENT").status, status)
        self.assertIsNone(q.take(ax=False))
        self.assertEqual([e.ticket.attempt for e in q.history], [1, 2, 1])

    def test_timeouts_no_reset_no_late_read(self):
        q = self.queue(self.item, replace(self.item, origin="b", target_ref="2"),
                       replace(self.item, origin="c", publisher="p2"))
        t = q.take(ax=False)
        self.now = 300
        self.assertEqual(self.done(q, t).reason, "SOURCE_TIMEOUT")
        self.now = 3599
        t = q.take(ax=False)
        self.assertEqual(q.history[-1].ticket.attempt, 0)
        self.assertEqual(t.deadline, 3600)
        self.now = 3600
        q.expire()
        self.assertEqual(q.history[-1].reason, "BATCH_TIMEOUT")
        with self.assertRaises(ValueError):
            self.done(q, t)
        self.assertTrue(all(e.status == "gap" for e in q.history))

    def test_exhausted_batch_never_dispatches(self):
        q = self.queue(self.ax, replace(self.item, origin="b"))
        self.now = 3601
        q.expire()
        self.assertEqual([e.reason for e in q.history], ["BATCH_TIMEOUT"] * 2)
        self.assertIsNone(q.take(ax=True))
        self.assertIsNone(q.take(ax=False))

    def test_invalid_or_reversed_clock_and_over_budget(self):
        q = self.queue(self.item)
        self.now = -1
        with self.assertRaises(ValueError):
            q.take(ax=False)
        self.now = 0
        for arg in (dict(batch_seconds=3601), dict(source_seconds=301),
                    dict(retries=2), dict(batch_started=1), dict(batch_started=float("nan"))):
            with self.assertRaises(ValueError):
                self.queue(self.item, **arg)

    def test_unexpected_changes_are_quarantined(self):
        for field in ("target_ref", "version_ref", "state_ref"):
            q = self.queue(self.item)
            e = self.done(q, q.take(ax=False), **{field: "x"})
            self.assertEqual((e.status, e.reason, e.record_ref), ("gap", "CHANGED", "receipt"))

    def test_ax_has_one_owner_and_distinct_checkpoints(self):
        q = self.queue(self.ax, replace(self.ax, origin="b", publisher="p2"),
                       replace(self.item, origin="c"))
        query = q.take(ax=True)
        self.assertIsNone(q.take(ax=True))
        self.assertEqual(self.done(q, q.take(ax=False)).status, "read")
        with self.assertRaises(ValueError):
            self.done(q, query, view=self.view)
        card = q.confirm(query, self.search)
        with self.assertRaises(ValueError):
            q.confirm(query, self.view)
        with self.assertRaises(ValueError):
            q.confirm(replace(card), self.view)
        opened = q.confirm(card, self.view)
        article = replace(self.view, surface="article", tab_ref="new", opened_from="tab",
                          query=None)
        self.assertEqual(self.done(q, opened, view=article).status, "read")
        self.assertEqual(q.take(ax=True).group.origins, ("b",))

    def test_unknown_identity_or_focus_stops_ax_only(self):
        for invalid in (dict(surface="card"), dict(query="other", query_focused=False),
                        dict(frontmost=False), dict(tab_ref=""), dict(window_ref="other"),
                        dict(publisher="other")):
            q = self.queue(self.ax, replace(self.ax, origin="b", publisher="p2"),
                           replace(self.item, origin="c"))
            self.assertIsNone(q.confirm(q.take(ax=True), replace(self.search, **invalid)))
            self.assertEqual([e.reason for e in q.history], ["AX_MISMATCH", "AX_HALTED"])
            self.assertIsNone(q.take(ax=True))
            self.assertEqual(self.done(q, q.take(ax=False)).status, "read")

    def test_bad_echo_with_intact_focus_retries_once_on_same_tab(self):
        for next_view, expected in ((self.search, "card"),
                                    (replace(self.search, query=None), "QUERY_ECHO"),
                                    (replace(self.search, tab_ref="new"), "AX_MISMATCH")):
            q = self.queue(self.ax)
            first = q.take(ax=True)
            self.assertIsNone(q.confirm(first, replace(self.search, query="other")))
            self.assertEqual(q.history[-1].status, "retry")
            retry = q.take(ax=True)
            self.assertEqual((retry.attempt, retry.deadline), (2, first.deadline))
            result = q.confirm(retry, next_view)
            if expected == "card":
                self.assertEqual(result.stage, expected)
            else:
                self.assertIsNone(result)
                self.assertEqual(q.history[-1].reason, expected)
                self.assertEqual(q.history[-1].status, "gap")
                self.assertIsNone(q.take(ax=True))

    def test_loading_must_retain_confirmed_tab(self):
        for reason in ("LOADING", "TRANSIENT"):
            for stage in ("card", "open"):
                q = self.queue(self.ax, replace(self.ax, origin="b", publisher="p2"),
                               replace(self.item, origin="c"))
                t = q.confirm(q.take(ax=True), self.search)
                if stage == "open":
                    t = q.confirm(t, self.view)
                self.assertEqual(q.fail(t, reason).status, "retry")
                retry = q.take(ax=True)
                self.assertEqual((retry.tab_ref, retry.deadline), (t.tab_ref, t.deadline))
                self.assertIsNone(q.confirm(retry, replace(self.search, tab_ref="new")))
                self.assertIsNone(q.take(ax=True))
                self.assertEqual(self.done(q, q.take(ax=False)).status, "read")

    def test_echo_never_extends_original_budget(self):
        q = self.queue(self.ax)
        t = q.take(ax=True)
        self.now = t.deadline
        self.assertIsNone(q.confirm(t, replace(self.search, query=None)))
        self.assertEqual(q.history[-1].reason, "SOURCE_TIMEOUT")
        self.assertIsNone(q.take(ax=True))

    def test_stale_screen_or_wrong_card_never_opens(self):
        for field in ("screen_ref", "title", "target_ref", "publisher", "tab_ref", "query"):
            q = self.queue(self.ax)
            card = q.confirm(q.take(ax=True), self.search)
            self.assertIsNone(q.confirm(card, replace(self.view, **{field: "x"})))
            self.assertEqual(q.history[-1].status, "gap")

    def test_late_loading_after_empty_ax_screen_and_wrong_article(self):
        q = self.queue(replace(self.ax, query=None))
        self.assertEqual(q.fail(q.take(ax=True), "LOADING").status, "retry")
        view = replace(self.view, query=None)
        t = q.confirm(q.take(ax=True), view)
        self.assertEqual(t.attempt, 2)
        self.assertEqual(self.done(q, t, view=replace(view, surface="article", tab_ref="other")).reason,
                         "AX_MISMATCH")

    def test_same_title_card_cannot_confirm_article(self):
        for surface, expected in (("card", "gap"), ("article", "read")):
            q = self.queue(replace(self.ax, query=None))
            card = replace(self.view, query=None)
            t = q.confirm(q.take(ax=True), card)
            self.assertEqual(self.done(q, t, view=replace(card, surface=surface)).status,
                             expected)

    def test_ax_requires_original_tab_even_before_first_card(self):
        item = replace(self.ax, query=None)
        with self.assertRaises(ValueError):
            self.queue(item, ax_tab_ref=None)
        q = self.queue(self.item, ax_tab_ref=None, ax_window_ref=None)
        self.assertIsNotNone(q.take(ax=False))
        q = self.queue(item)
        self.assertEqual(q.fail(q.take(ax=True), "LOADING").status, "retry")
        wrong = replace(self.view, query=None, tab_ref="other")
        self.assertIsNone(q.confirm(q.take(ax=True), wrong))
        self.assertEqual(q.history[-1].reason, "AX_MISMATCH")

    def test_ax_version_on_card_detail_and_receipt(self):
        item = replace(self.ax, query=None, version_ref="v")
        card = replace(self.view, query=None, version_ref="v")
        article = replace(card, surface="article", tab_ref="new", opened_from="tab")
        for version in (None, "other"):
            q = self.queue(item)
            self.assertIsNone(q.confirm(q.take(ax=True), replace(card, version_ref=version)))
            self.assertEqual(q.history[-1].reason, "AX_MISMATCH")
            for change in ({"view": replace(article, version_ref=version)},
                           {"view": article, "version_ref": version}):
                q = self.queue(item)
                ticket = q.confirm(q.take(ax=True), card)
                self.assertEqual(self.done(q, ticket, **change).status, "gap")
                self.assertIsNone(q.take(ax=True))
        q = self.queue(item)
        self.assertEqual(self.done(q, q.confirm(q.take(ax=True), card), view=article).status,
                         "read")

    def test_late_version_can_only_restrict_the_shared_read(self):
        item = replace(self.ax, query=None)
        with self.assertRaises(ValueError):
            self.queue(replace(item, screen_ref=None))
        for card, detail, receipt, ok in (
            ("A", "B", "C", False), ("A", None, "A", False), ("A", "A", None, False),
            (None, "B", "C", False), (None, "B", None, False), (None, " ", "C", False),
            (None, "B", "B", True), (None, None, "C", True), (None, None, None, True),
        ):
            q = self.queue(item, replace(item, origin="b"),
                           replace(item, origin="c", publisher="z"))
            t = q.confirm(q.take(ax=True), replace(self.view, version_ref=card, query=None))
            self.assertEqual(t.group.origins, ("a", "b"))
            result = self.done(q, t, version_ref=receipt,
                               view=replace(self.view, surface="article", version_ref=detail))
            self.assertEqual(result.status, "read" if ok else "gap")
            self.assertIsNone(t.group.request.version_ref)
            if ok:
                self.assertEqual(result.observed_version, receipt)
            else:
                self.assertIsNone(q.take(ax=True))

    def test_observed_version_survives_loading_retry(self):
        for new in (None, "other"):
            q = self.queue(self.ax)
            card = q.confirm(q.take(ax=True), self.search)
            opened = q.confirm(card, replace(self.view, version_ref="first"))
            self.assertEqual(q.fail(opened, "LOADING").status, "retry")
            next_card = q.confirm(q.take(ax=True), replace(self.search))
            self.assertEqual(next_card.stage, "card")
            self.assertIsNone(q.confirm(next_card, replace(self.view, version_ref=new)))
            self.assertEqual(q.history[-1].reason, "AX_MISMATCH")

    def test_queue_refuses_a_consumed_search_or_card_before_resuming(self):
        for stage in ("query", "card"):
            q = self.queue(self.ax, replace(self.ax, origin="b", publisher="p2"))
            card = q.confirm(q.take(ax=True), self.search)
            self.assertEqual(q.fail(q.confirm(card, self.view), "LOADING").status, "retry")
            step = q.take(ax=True)
            if stage == "card":
                step = q.confirm(step, replace(self.search))
            self.assertEqual(step.stage, stage)
            self.assertIsNone(q.confirm(step, self.search if stage == "query" else self.view))
            self.assertEqual([e.reason for e in q.history], ["LOADING", "AX_MISMATCH", "AX_HALTED"])

    def test_no_strong_reference_to_search_card_or_detail_in_a_long_lived_queue(self):
        import gc
        from weakref import ref

        q = self.queue(self.ax)
        search, view = replace(self.search), replace(self.view)
        detail = replace(view, surface="article")
        probes = tuple(map(ref, (search, view, detail)))
        step = q.confirm(q.confirm(q.take(ax=True), search), view)
        self.assertEqual(q.complete(step, view=detail, record_ref="one",
                                    target_ref=self.ax.target_ref, version_ref=None,
                                    state_ref=self.ax.state_ref).status, "read")
        del search, view, detail
        gc.collect()
        self.assertTrue(all(probe() is None for probe in probes))
        self.assertEqual(q.history[-1].status, "read")

    def test_abandoned_foreground_worker_fails_closed(self):
        q = self.queue(self.ax, replace(self.ax, origin="b", publisher="p2"))
        q.take(ax=True)
        self.now = 300
        q.expire()
        self.assertEqual([e.reason for e in q.history], ["SOURCE_TIMEOUT", "AX_HALTED"])
        self.assertIsNone(q.take(ax=True))
