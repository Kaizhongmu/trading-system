"""One foreground queue across independently bound runs. Opaque keys only."""
from dataclasses import replace
from unittest import TestCase

from trading_system.collection import ReadQueue, _ObservedViews
from trading_system.targets import confirm_visible, recheck_visible

if __package__:
    from .test_query_reuse import card, complete, request, results, visible
    from .test_search_batch import task
else:
    from test_query_reuse import card, complete, request, results, visible
    from test_search_batch import task


class SequenceQueue(TestCase):
    def setUp(self):
        self.now, self.samples = 10, 0
        self.a = request("a", version_ref="v")
        self.b = request("b", version_ref="v")
        self.c = request("c", version_ref="v", query="z", screen_ref="new")
        self.d = request("d", version_ref="v", screen_ref="again")

    def clock(self):
        self.samples += 1
        return self.now

    def empty(self, items=()):
        return ReadQueue(items, batch_started=1, batch_seconds=60, source_seconds=15,
                         retries=1, ax_window_ref="w", ax_tab_ref="tab", clock=self.clock)

    def queue(self, *items, starts=None):
        q = self.empty()
        q._start_sequence(tuple(task(r, screen_ref=None) for r in items),
                          {"p": 2} if starts is None else starts, _ObservedViews())
        return q

    def read(self, q, r, *tail, reuse=True):
        ticket = q.take(ax=True)
        self.assertEqual(ticket.group.request, r)
        self.assertEqual(q.can_recheck(ticket), reuse)

        def fresh():
            return (results(query=r.query, screen_ref=r.screen_ref, publisher=r.publisher),
                    [visible(r.origin, publisher=r.publisher, version_ref=r.version_ref), *tail])

        if reuse:
            opened = recheck_visible(q, ticket, observe=fresh)
        else:
            step = q.confirm(ticket, card(r, surface="search", query_focused=True))
            opened = confirm_visible(q, step, observe=fresh)
        self.assertEqual(complete(q, opened).status, "read")

    def test_original_plan_and_views_are_reserved_once(self):
        a = task(self.a, screen_ref=None)
        views = _ObservedViews()
        old = results()
        views.claim(old)
        q = self.empty()
        for starts in ({}, {"p": 0}, {"p": 11}, {"p": float("nan")}):
            with self.assertRaises(ValueError):
                q._start_sequence((a,), starts, views)
        for extra in ((a,), (replace(a, origin="x", version_ref="other"),)):
            with self.assertRaises(ValueError):
                q._start_sequence((a, *extra), {"p": 2}, views)
        for delta in (dict(screen_ref="old"), dict(version_ref=None), dict(query=None),
                      dict(target_ref=None), dict(channel="web"), dict(fallback_for="other")):
            with self.assertRaises(ValueError):
                q._start_sequence((replace(a, **delta),), {"p": 2}, views)
        q._start_sequence((a,), {"p": 2, "unselected": 1}, views)
        self.assertFalse(q._views.claim(old))
        for other, context in ((q, _ObservedViews()), (self.empty(), views),
                               (self.empty((self.a,)), _ObservedViews())):
            with self.assertRaises(ValueError):
                other._start_sequence((a,), {"p": 2}, context)

    def test_scope_and_original_order_checked_before_any_ticket(self):
        q = self.queue(self.a, self.b, self.c, self.d)
        bad = [(), (self.a, self.a), (self.b, self.a), (self.a, self.c), (self.a, self.d),
               (self.a, replace(self.b, screen_ref="split")), (replace(self.a, screen_ref=None),)]
        for field in ("origin", "query", "version_ref", "target_ref", "title",
                      "publisher", "channel", "state_ref"):
            bad.append((self.a, replace(self.b, **{field: "x"})))
        for requests in bad:
            with self.assertRaises(ValueError):
                q._append_scope(requests, reuse_first=True)
            self.assertEqual(q.outcomes(), {})
        self.assertTrue(q._append_scope((self.b,), reuse_first=True))
        self.read(q, self.b)
        for late in (self.a, self.b, replace(self.c, screen_ref=self.b.screen_ref)):
            with self.assertRaises(ValueError):
                q._append_scope((late,), reuse_first=True)
        self.assertFalse(q._append_scope((self.d,), reuse_first=False))
        self.read(q, self.d, reuse=False)
        self.assertEqual([t.route for t in q.ax_timings()], ["initial_recheck", "query"])

    def test_original_screen_break_survives_the_unselected_intervening_scope(self):
        q = self.empty()
        plan = tuple(task(r, screen_ref=None) for r in (self.a, self.b, self.c))
        for invalid in ([], ([0], (1,), (2,)), ((0,), (), (1, 2)), ((False, 1), (2,)),
                        ((0, 1),), ((1, 0), (2,)), ((0,), (0, 1), (2,)), ((0,), (1, 2))):
            with self.assertRaisesRegex(ValueError, "SEQUENCE_SCOPES"):
                q._start_sequence(plan, {"p": 2}, _ObservedViews(), scopes=invalid)
        q._start_sequence(plan, {"p": 2}, _ObservedViews(), scopes=((0,), (1,), (2,)))
        with self.assertRaisesRegex(ValueError, "SEQUENCE_ORDER"):
            q._append_scope((self.a, self.b), reuse_first=True)
        for item in (self.a, replace(self.b, screen_ref="second"), self.c):
            self.assertTrue(q._append_scope((item,), reuse_first=True))
            self.read(q, item)
        self.assertEqual([t.route for t in q.ax_timings()], ["initial_recheck"] * 3)

    def test_retry_is_per_source_and_does_not_reopen_at_next_query(self):
        q = self.queue(self.a, self.c)
        q._append_scope((self.a,), reuse_first=True)
        for stage in ("queued", "active", "retry"):
            with self.assertRaises(ValueError):
                q._append_scope((self.c,), reuse_first=True)
            if stage == "queued":
                ticket = q.take(ax=True)
            elif stage == "active":
                self.assertEqual(q.fail(ticket, "LOADING").status, "retry")
        retry = q.take(ax=True)
        self.assertFalse(q.can_recheck(retry))
        self.assertEqual(q.fail(retry, "LOADING").status, "gap")
        self.assertTrue(q._append_scope((self.c,), reuse_first=True))
        self.assertEqual(q.fail(q.take(ax=True), "LOADING").status, "gap")
        self.assertIsNone(q.take(ax=True))
        self.assertEqual([e.ticket.attempt for e in q.history], [1, 2, 1])
        self.assertEqual([e.ticket.deadline for e in q.history], [17, 17, 17])

    def test_conflict_with_queued_row_expires_only_that_row_at_checkpoint(self):
        q = self.queue(self.a, self.b, self.c)
        handed = replace(self.a)
        q._append_scope((handed, self.b), reuse_first=True)
        object.__setattr__(handed, "target_ref", "elsewhere")
        self.read(q, self.a, visible("b", version_ref="changed"))
        b = q.outcomes()["b"]
        self.assertEqual((b.reason, b.attempt, b.record_ref), ("DOCUMENT_CONFLICT", 0, None))
        self.assertTrue(q._append_scope((self.c,), reuse_first=True))
        self.read(q, self.c)
        self.assertEqual([r.status for r in q.outcomes().values()], ["read", "gap", "read"])

    def test_late_tail_quarantines_previous_read_and_future_alias_only(self):
        alias = replace(self.a, origin="alias", screen_ref="another", state_ref="other")
        for change in (dict(publisher="other"), dict(title="other"),
                       dict(version_ref=None), dict(version_ref="changed")):
            for reuse in (False, True):
                with self.subTest(change=change, reuse=reuse):
                    q = self.queue(self.a, self.c, alias)
                    q._append_scope((self.a,), reuse_first=True)
                    self.read(q, self.a)
                    q._append_scope((self.c,), reuse_first=reuse)
                    self.read(q, self.c, visible("a", version_ref="v") | change, reuse=reuse)
                    self.assertFalse(q._append_scope((alias,), reuse_first=True))
                    self.assertIsNone(q.take(ax=True))
                    rows = q.outcomes()
                    for origin in ("a", "alias"):
                        self.assertEqual((rows[origin].reason, rows[origin].record_ref),
                                         ("DOCUMENT_CONFLICT", None))
                    self.assertEqual((rows["a"].attempt, rows["alias"].attempt), (1, 0))
                    self.assertEqual(rows["c"].record_ref, "ref-c")
                    self.assertEqual(q.history[0].record_ref, "ref-a")

    def test_held_first_cannot_lend_its_shortcut_or_reset_the_original_deadline(self):
        starts = {"p": 2, "other": 9}
        q = self.queue(self.a, self.b, replace(self.c, publisher="other"), starts=starts)
        starts["p"] = 10
        q._views.track(visible("a"))
        q._views.track(visible("a", version_ref="v"))
        q._views.track(visible("outside"))
        self.assertFalse(q._views.disputed("toutside"))
        self.assertFalse(q._append_scope((self.a, self.b), reuse_first=True))
        self.read(q, self.b, reuse=False)
        self.assertEqual(q.history[0].ticket.deadline, 17)
        self.now = 24
        self.assertFalse(q._append_scope((replace(self.c, publisher="other"),), reuse_first=True))
        self.assertIsNone(q.take(ax=True))
        self.assertEqual(q.outcomes()["c"].reason, "SOURCE_TIMEOUT")

    def test_stopped_foreground_and_external_clock_loss_do_not_reopen(self):
        for fault in (False, True):
            q = self.queue(self.a, self.b, self.c)
            q._append_scope((self.a, self.b), reuse_first=True)
            self.read(q, self.a)
            ticket = q.take(ax=True)
            if fault:
                before = self.samples
                q._lose_clock()
                self.assertEqual(q.outcomes()["b"].reason, "INVALID_CLOCK")
                self.assertEqual((self.samples, len(q.history)), (before, 1))
            else:
                q.fail(ticket, "AX_MISMATCH")
            with self.assertRaises(ValueError):
                q._append_scope((self.c,), reuse_first=True)
            self.assertEqual(q.outcomes()["a"].record_ref, "ref-a")
            self.assertIsNone(q.take(ax=True))
