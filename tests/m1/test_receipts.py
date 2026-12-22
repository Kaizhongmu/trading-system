"""Opaque routing keys and monotonic clock boundaries. No source or article data."""
from dataclasses import replace
import unittest

from trading_system.collection import ReadQueue, ReadRequest


class OutcomeTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.a = ReadRequest("a", "p", "c", "t", "v", "s", screen_ref="one")
        self.b = replace(self.a, origin="b", screen_ref="two")
        self.c = replace(self.a, origin="c", channel="other")

    def queue(self, *requests, fallback_for=None):
        return ReadQueue(iter(requests), batch_started=0, source_seconds=300,
                         batch_seconds=3600, retries=1, ax_window_ref="w",
                         ax_tab_ref="tab", fallback_for=fallback_for, clock=lambda: self.now)

    def finish(self, q, ticket, version="v"):
        return q.complete(ticket, target_ref="t", version_ref=version,
                          state_ref="s", record_ref="receipt")

    def test_original_requests_and_groups_survive_dispatch(self):
        q = self.queue(self.a, self.c, self.b)
        self.assertFalse(q.history)
        before = q.outcomes()
        self.assertEqual(list(before), ["a", "c", "b"])
        for request in (self.a, self.b, self.c):
            row = before[request.origin]
            self.assertIs(row.request, request)
            self.assertEqual((row.origin, row.publisher, row.channel),
                             (request.origin, request.publisher, request.channel))
            self.assertEqual((row.status, row.attempt, row.record_ref), ("queued", 0, None))
        self.assertEqual([before[o].leader for o in before], ["a", "c", "a"])
        t = q.take(ax=False)
        self.assertFalse(q.history)
        self.assertEqual([r.status for r in q.outcomes().values()], ["active", "queued", "active"])
        self.finish(q, t)
        self.now = 3600
        rows = q.outcomes()
        for origin in ("a", "b"):
            self.assertEqual((rows[origin].status, rows[origin].attempt, rows[origin].record_ref),
                             ("read", 1, "receipt"))
            self.assertEqual(before[origin].status, "queued")
        self.assertEqual((rows["c"].status, rows["c"].attempt), ("gap", 0))
        self.assertEqual(len(q.history), 2)
        self.assertEqual(q.outcomes(), rows)
        self.assertEqual(len(q.history), 2)

    def test_retry_late_receipt_and_shared_source_budget(self):
        q = self.queue(self.a, self.b, self.c)
        q.fail(q.take(ax=False), "TRANSIENT")
        row = q.outcomes()["b"]
        self.assertEqual((row.status, row.reason, row.attempt, row.record_ref),
                         ("retry", "TRANSIENT", 1, None))
        self.now = 299
        ticket = q.take(ax=False)
        row = q.outcomes()["a"]
        self.assertEqual((row.status, row.reason, row.attempt), ("active", None, 2))
        self.now = 300
        late = self.finish(q, ticket)
        self.assertEqual(late.record_ref, "receipt")
        rows = q.outcomes()
        self.assertIs(q.history[1], late)
        self.assertEqual([r.attempt for r in rows.values()], [2, 2, 0])
        for r in rows.values():
            self.assertEqual((r.status, r.reason, r.record_ref), ("gap", "SOURCE_TIMEOUT", None))

    def test_expire_inflight_and_pending_retry(self):
        for start, deadline, reason in ((0, 300, "SOURCE_TIMEOUT"), (3500, 3600, "BATCH_TIMEOUT")):
            for retry in (False, True):
                self.now = start
                q = self.queue(self.a)
                ticket = q.take(ax=False)
                if retry:
                    q.fail(ticket, "TRANSIENT")
                self.now = deadline
                row = q.outcomes()["a"]
                self.assertEqual((row.status, row.reason, row.record_ref), ("gap", reason, None))
                self.assertEqual(row.attempt, 1)
                self.assertEqual(q.history[-1].ticket.attempt, 0 if retry else 1)
                with self.assertRaises(ValueError):
                    self.finish(q, ticket)

    def test_mismatch_never_exposes_quarantined_reference(self):
        q = self.queue(self.a, self.b)
        self.finish(q, q.take(ax=False), version="other")
        self.assertEqual(q.history[-1].record_ref, "receipt")
        for row in q.outcomes().values():
            self.assertEqual((row.status, row.reason, row.record_ref), ("gap", "CHANGED", None))

    def test_foreground_gap_does_not_close_other_lane(self):
        a = replace(self.a, channel="apple_news", title="h")
        b = replace(a, origin="b", publisher="another")
        q = self.queue(a, b, self.c)
        q.fail(q.take(ax=True), "AX_MISMATCH")
        self.finish(q, q.take(ax=False))
        rows = q.outcomes()
        self.assertEqual([r.status for r in rows.values()], ["gap", "gap", "read"])
        self.assertEqual((rows["b"].reason, rows["b"].attempt), ("AX_HALTED", 0))
        self.assertEqual(rows["c"].record_ref, "receipt")

    def test_success_skips_entire_merged_fallback_group(self):
        links = {"c": "a", "d": "b"}
        q = self.queue(self.c, replace(self.c, origin="d"), self.a, self.b, fallback_for=links)
        links.clear()
        self.assertEqual(q.fallback_for, {"c": "a", "d": "b"})
        with self.assertRaises(TypeError):
            q.fallback_for["c"] = "b"
        self.assertEqual(q.outcomes()["c"].status, "queued")
        t = q.take(ax=False)
        self.assertEqual(t.group.origins, ("a", "b"))
        self.assertIsNone(q.take(ax=False))
        self.finish(q, t)
        self.assertIsNone(q.take(ax=False))
        for name in ("c", "d"):
            row = q.outcomes()[name]
            self.assertEqual((row.status, row.reason, row.leader, row.attempt),
                             ("gap", "FALLBACK_NOT_NEEDED", "c", 0))

    def test_primary_retry_cannot_race_fallback_or_block_unrelated_work(self):
        main = replace(self.a, channel="apple_news", title="h")
        free = replace(self.b, publisher="another")
        q = self.queue(self.c, main, free, fallback_for={"c": "a"})
        t = q.take(ax=True)
        self.assertEqual(q.take(ax=False).group.origins, ("b",))
        self.assertIsNone(q.take(ax=False))
        q.fail(t, "LOADING")
        self.assertIsNone(q.take(ax=False))
        self.now = 299
        q.fail(q.take(ax=True), "NOT_FOUND")
        fallback = q.take(ax=False)
        self.assertEqual((fallback.group.origins, fallback.deadline), (("c",), t.deadline))
        self.assertEqual(q.fail(fallback, "TRANSIENT").status, "gap")
        self.assertIsNone(q.take(ax=False))
        rows = q.outcomes()
        self.assertEqual((rows["a"].attempt, rows["c"].attempt), (2, 1))

    def test_fallback_keeps_primary_gap_and_cannot_extend_time(self):
        for delay, status in ((299, "read"), (300, "gap")):
            self.now = 0
            q = self.queue(self.a, self.c, fallback_for={"c": "a"})
            t = q.take(ax=False)
            self.now = delay
            q.fail(t, "UNAVAILABLE")
            if status == "read":
                self.finish(q, q.take(ax=False))
            else:
                self.assertIsNone(q.take(ax=False))
            rows = q.outcomes()
            self.assertEqual(rows["a"].status, "gap")
            self.assertEqual(rows["c"].status, status)
            if status == "gap":
                self.assertEqual((rows["c"].reason, rows["c"].attempt), ("SOURCE_TIMEOUT", 0))

    def test_halted_ax_never_restarts_for_later_fallback(self):
        ax = replace(self.c, channel="apple_news", title="h")
        other = replace(ax, origin="b", publisher="another")
        q = self.queue(ax, self.a, other, fallback_for={"c": "a"})
        t = q.take(ax=False)
        q.fail(q.take(ax=True), "AX_MISMATCH")
        q.fail(t, "NOT_FOUND")
        self.assertIsNone(q.take(ax=True))
        self.assertEqual(q.outcomes()["c"].reason, "AX_HALTED")

    def test_invalid_or_mixed_fallback_links(self):
        for links in ({"c": "a", "a": "c"}, {"c": "c"}, {"c": "x"}, {"x": "c"},
                      {"b": "a"}, {"c": "b", "b": "a"}):
            with self.assertRaises(ValueError):
                self.queue(self.a, self.b, self.c, fallback_for=links)
        for wrong in (dict(publisher="another"), dict(state_ref="other"), dict(channel="c")):
            with self.assertRaises(ValueError):
                self.queue(self.a, replace(self.c, **wrong), fallback_for={"c": "a"})
        for links in ({"c": "a"}, {"c": "a", "d": "b"}):
            with self.assertRaises(ValueError):
                self.queue(self.a, replace(self.b, target_ref="x"), self.c,
                           replace(self.c, origin="d"), fallback_for=links)
