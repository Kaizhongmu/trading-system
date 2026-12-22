"""Exercise the local timing report using only opaque queue actions."""
import json
import unittest

from trading_system.collection import ReadQueue, ReadRequest
from trading_system.search_timing import timing_summary

if __package__:
    from .test_query_reuse import card, complete, request
else:
    from test_query_reuse import card, complete, request


def stage(measured, not_entered, median, total):
    return dict(measured=measured, not_entered=not_entered,
                median_seconds=median, sum_seconds=total)


class SearchTiming(unittest.TestCase):
    def queue(self, *items, **options):
        self.now = 10000
        self.reads = 0

        def clock():
            self.reads += 1
            return self.now

        return ReadQueue(items, batch_started=self.now, batch_seconds=3600, source_seconds=300,
                         retries=1, ax_window_ref="w", ax_tab_ref="tab", clock=clock, **options)

    def test_gap_medians_exclude_absent_stages_and_keep_measured_zeros(self):
        q = self.queue(*(request(key) for key in "abcd"))
        for query, scan, detail in ((9, None, None), (1, 0, None), (5, 2, 0), (2, 8, 4)):
            ticket = q.take(ax=True)
            item = ticket.group.request
            self.now += query
            if scan is not None:
                ticket = q.confirm(ticket, card(item, surface="search", query_focused=True))
                self.now += scan
            if detail is not None:
                ticket = q.confirm(ticket, card(item))
                self.now += detail
            q.fail(ticket, "NOT_FOUND")
            self.now += 10  # Idle time is outside every attempt.

        # Check all emitted fields, including the empty preparation sample.
        self.assertEqual(timing_summary(q), dict(
            attempts=4, retries_requested=0, retries_executed=0, timeouts=0, skipped=0,
            groups=[dict(route="query", status="gap", attempts=4, retries_executed=0,
                         timeouts=0, stages=dict(
                             query=stage(4, 0, 3.5, 17), preparation=stage(0, 4, None, None),
                             card=stage(3, 1, 2, 10), detail=stage(2, 2, 2, 4),
                             total=stage(4, 0, 8, 31)))]))

    def test_routes_status_and_shared_requests_without_private_fields_or_order(self):
        direct = request("d", query=None)
        a = request("private-a", query="private-q")
        b = request("private-b", query=a.query)
        shared = request("private-c", target_ref=b.target_ref, title=b.title, query=a.query)
        q = self.queue(direct, a, b, shared, request("f", query=a.query), request("g"))
        complete(q, q.confirm(q.take(ax=True), card(direct)))
        ticket = q.confirm(q.take(ax=True), card(a, surface="search", query_focused=True))
        complete(q, q.confirm(ticket, card(a)))
        ticket = q.take(ax=True)
        self.now += 1
        opened = q.recheck(ticket, observe=lambda: card(b))
        self.now += 3
        complete(q, opened)

        def failed_observation():
            self.now += 2
            raise RuntimeError("private-failure")

        q.recheck(q.take(ax=True), observe=failed_observation)
        report = timing_summary(q)
        self.assertEqual((report["attempts"], report["skipped"]), (4, 1))
        self.assertEqual([(g["route"], g["status"]) for g in report["groups"]],
                         [("query", "read"), ("direct", "read"),
                          ("recheck", "read"), ("recheck", "gap")])
        query, direct, recheck, gap = [group["stages"] for group in report["groups"]]
        self.assertEqual(query["query"], stage(1, 0, 0, 0))
        self.assertEqual(direct["query"], stage(0, 1, None, None))
        self.assertEqual(direct["card"], stage(1, 0, 0, 0))
        self.assertEqual(recheck["preparation"], stage(1, 0, 1, 1))
        self.assertEqual(recheck["detail"], stage(1, 0, 3, 3))
        self.assertEqual(gap["card"], stage(1, 0, 2, 2))
        self.assertEqual(gap["detail"], stage(0, 1, None, None))
        encoded = json.dumps(report, allow_nan=False)
        for token in ("private-", "10000", "history_index", "AX_MISMATCH", "AX_HALTED"):
            self.assertNotIn(token, encoded)

    def test_interleaved_web_fallback_and_late_second_attempt(self):
        web = ReadRequest("w", "p", "web", "target", "v", "s")
        q = self.queue(web, request("f"), request("a"), fallback_for={"f": "w"})
        first = q.take(ax=True)
        q.complete(q.take(ax=False), record_ref="r", target_ref="target", version_ref="v",
                   state_ref="s")
        self.now += 1
        q.fail(first, "TRANSIENT")
        retry = q.take(ax=True)
        pending = timing_summary(q)
        self.assertEqual((pending["attempts"], pending["retries_requested"],
                          pending["retries_executed"], pending["skipped"]), (1, 1, 0, 1))
        self.now += 299
        q.fail(retry, "NOT_FOUND")
        report = timing_summary(q)
        self.assertEqual((report["attempts"], report["retries_requested"],
                          report["retries_executed"], report["timeouts"]), (2, 1, 1, 1))
        self.assertEqual([(g["status"], g["retries_executed"], g["timeouts"])
                          for g in report["groups"]], [("retry", 0, 0), ("gap", 1, 1)])

    def test_queued_retry_expired_before_dispatch_only_counts_as_skipped(self):
        q = self.queue(request("a"), ReadRequest("w", "p", "web", "target"))
        q.fail(q.take(ax=True), "LOADING")
        self.now += 301
        before = timing_summary(q)
        q.expire()
        self.assertEqual(len(q.history), 3)  # Both lanes skipped one item.
        self.assertEqual((before["retries_requested"], before["retries_executed"],
                          before["timeouts"], before["skipped"]), (1, 0, 0, 0))
        self.assertEqual(timing_summary(q), before | dict(skipped=1))

    def test_recovered_retry_joins_first_attempt_reads_and_web_retry_is_excluded(self):
        a, b = request("a", query=None), request("b", query=None)
        q = self.queue(a, b, ReadRequest("w", "other", "web", "target"))
        q.fail(q.take(ax=False), "TRANSIENT")
        q.fail(q.take(ax=True), "LOADING")
        for item, delay in ((a, 0.25), (b, 0.5)):
            opened = q.confirm(q.take(ax=True), card(item))
            self.now += delay
            complete(q, opened)
        q.fail(q.take(ax=False), "NOT_FOUND")
        report = timing_summary(q)
        self.assertEqual((report["attempts"], report["retries_requested"],
                          report["retries_executed"]), (3, 1, 1))
        recovered, queued = report["groups"]
        self.assertEqual((recovered["status"], recovered["attempts"],
                          recovered["retries_executed"]), ("read", 2, 1))
        self.assertEqual(recovered["stages"]["detail"], stage(2, 0, 0.375, 0.75))
        self.assertEqual(queued["stages"]["detail"], stage(0, 1, None, None))

    def test_unstarted_shared_group_has_one_skip_and_no_durations(self):
        q = self.queue(request("a"), request("b", target_ref="ta", title="ha"))
        self.now += 3600
        q.expire()
        self.assertEqual(timing_summary(q), dict(
            attempts=0, retries_requested=0, retries_executed=0, timeouts=0,
            skipped=1, groups=[]))

    def test_snapshot_never_expires_overdue_work_or_reads_clock(self):
        q = self.queue(request("a"))
        q.take(ax=True)
        self.now += 301
        self.assertEqual(timing_summary(q), dict(
            attempts=0, retries_requested=0, retries_executed=0, timeouts=0,
            skipped=0, groups=[]))
        self.assertEqual((self.reads, q.history), (2, ()))
        q.expire()
        report = timing_summary(q)
        self.assertEqual((report["attempts"], report["timeouts"], self.reads), (1, 1, 3))
        report["groups"].clear()
        self.assertEqual(len(timing_summary(q)["groups"]), 1)

    def test_raw_rows_and_external_mappings_are_not_report_inputs(self):
        q = self.queue(request("a"))
        q.fail(q.take(ax=True), "private-error")
        for raw in (q.ax_timings(), q.history, {"query": "private-query"}):
            with self.assertRaisesRegex(ValueError, "^READ_QUEUE$"):
                timing_summary(raw)
