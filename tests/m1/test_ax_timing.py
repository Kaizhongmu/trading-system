"""Queue clock boundaries on opaque tokens, without live access or article data."""
from dataclasses import asdict, FrozenInstanceError
import unittest

from trading_system.collection import ReadQueue, ReadRequest

if __package__:
    from .test_query_reuse import card, complete, request
else:
    from test_query_reuse import card, complete, request


class AXTimings(unittest.TestCase):
    def queue(self, *items, **options):
        self.now = self.reads = 0

        def clock():
            self.reads += 1
            return self.now

        return ReadQueue(items, batch_started=0, batch_seconds=3600, source_seconds=300,
                         retries=1, ax_window_ref="w", ax_tab_ref="tab", clock=clock, **options)

    def timing(self, row, index, route, stages, total, *, attempt=1, status="read", expired=False):
        query, preparation, scan, detail = stages
        # Exact field and value allowlist excludes identifiers, references and errors.
        self.assertEqual(asdict(row), dict(history_index=index, attempt=attempt, route=route,
                         status=status, timed_out=expired, query_seconds=query,
                         preparation_seconds=preparation, card_seconds=scan,
                         detail_seconds=detail, total_seconds=total))
        self.assertIs(row.timed_out, expired)
        self.assertEqual(sum(v for v in stages if v is not None), total)

    def test_query_recheck_and_direct_keep_existing_clock_reads(self):
        a, b, c = request("a"), request("b"), request("c", query=None)
        q = self.queue(a, b, c, request("d", target_ref="tb", title="hb"))
        self.now = 1
        ticket = q.take(ax=True)
        self.now = 3
        checked = q.confirm(ticket, card(a, surface="search", query_focused=True))
        self.now = 6
        opened = q.confirm(checked, card(a))
        self.now = 10
        complete(q, opened)
        snapshot = q.ax_timings()
        self.assertIsInstance(snapshot, tuple)
        self.timing(snapshot[0], 0, "query", (2, None, 3, 4), 9)
        with self.assertRaises(FrozenInstanceError):
            snapshot[0].status = "gap"
        self.assertEqual(self.reads, 5)  # construction, dispatch, two confirmations, end

        self.now = 11
        ticket = q.take(ax=True)
        self.now = 12
        self.assertTrue(q.can_recheck(ticket))

        def observe():
            self.now = 20
            return card(b)

        self.now = 14
        opened = q.recheck(ticket, observe=observe)
        self.now = 24
        complete(q, opened)
        self.now = 25
        complete(q, q.confirm(q.take(ax=True), card(c)))
        rows = q.ax_timings()
        self.assertEqual(snapshot, rows[:1])
        self.assertEqual(q.history[1].ticket.group.origins, ("b", "d"))
        self.assertEqual(len(rows), 3)
        self.timing(rows[1], 1, "recheck", (None, 3, 6, 4), 13)
        self.timing(rows[2], 2, "direct", (None, None, 0, 0), 0)
        self.assertEqual(self.reads, 13)

    def test_retry_is_separate_and_index_counts_web_and_skipped_entries(self):
        web = ReadRequest("w", "p", "web", "target", "v", "s")
        a = request("a")
        q = self.queue(web, request("f"), a, fallback_for={"f": "w"})
        first = q.take(ax=True)
        self.now = 1
        q.complete(q.take(ax=False), record_ref="ref", target_ref="target", version_ref="v", state_ref="s")
        self.assertEqual(q.history[1].reason, "FALLBACK_NOT_NEEDED")
        self.assertEqual(q.ax_timings(), ())
        self.now = 2
        q.confirm(first, card(a, surface="search", query_focused=True, query="other"))
        self.now = 4
        retry = q.take(ax=True)
        self.now = 5
        checked = q.confirm(retry, card(a, surface="search", query_focused=True))
        self.now = 8
        q.fail(checked, "NOT_FOUND")
        one, two = q.ax_timings()
        self.timing(one, 2, "query", (2, None, None, None), 2, status="retry")
        self.timing(two, 3, "query", (1, None, 3, None), 4, status="gap", attempt=2)

    def test_failed_observation_charges_card_time_without_detail_or_private_error(self):
        a = request("a")
        q = self.queue(a, request("b"), request("c"))
        checked = q.confirm(q.take(ax=True), card(a, surface="search", query_focused=True))
        complete(q, q.confirm(checked, card(a)))
        ticket = q.take(ax=True)

        def observe():
            self.now = 7
            raise RuntimeError("opaque-marker")

        self.now = 2
        self.assertIsNone(q.recheck(ticket, observe=observe))
        self.assertEqual(q.history[-1].reason, "AX_HALTED")
        first, failed = q.ax_timings()
        self.timing(first, 0, "query", (0, None, 0, 0), 0)
        self.timing(failed, 1, "recheck", (None, 2, 5, None), 7, status="gap")

    def test_reading_timings_cannot_expire_work_and_timeout_includes_late_detail(self):
        for end in (300, 301):
            a = request("a", query=None)
            q = self.queue(a, request("b"))
            ticket = q.take(ax=True)
            self.now = 4
            q.confirm(ticket, card(a))
            self.now = end
            self.assertEqual(q.ax_timings(), ())
            self.assertEqual(q.history, ())
            self.assertEqual(self.reads, 3)
            q.expire()
            history = q.history
            report, = q.ax_timings()
            self.timing(report, 0, "direct", (None, None, 4, end - 4), end,
                        status="gap", expired=True)
            self.assertEqual(q.ax_timings(), (report,))
            self.assertEqual(q.history, history)
            self.assertEqual(self.reads, 4)
