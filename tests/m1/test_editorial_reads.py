"""Local read provenance only. Anonymous controls, no models or source access."""
from dataclasses import FrozenInstanceError, replace
import unittest

from trading_system.collection import AXView
from trading_system.editorial_reads import ReadPin, _confirmed
from trading_system.search_batch import Receipt, SearchBatch
from trading_system.triage import Target

if __package__:
    from .test_document_pin import CHANGED, OTHER
    from .test_query_reuse import request, results, visible
    from .test_search_batch import evidence, task
    from .test_statements import RAW, REQUEST
else:
    from test_document_pin import CHANGED, OTHER
    from test_query_reuse import request, results, visible
    from test_search_batch import evidence, task
    from test_statements import RAW, REQUEST


WEB = Target("a", "p", "web", "s", "x", version_ref="v")
SECOND = replace(WEB, origin="b", query="different")


def receipt(ref="private", version="v"):
    return Receipt(ref, "x", "s", version)


def review(batch):
    # Precondition failures must stop before consulting any editorial material.
    return batch.editorial_work([], approved=[], originals={}, as_of="2024-01-01T00:00:00Z")


class EditorialReads(unittest.TestCase):
    def setUp(self):
        self.now = 11
        self.options = dict(batch_ref="batch", source_started={"p": 10}, batch_started=0,
                            source_seconds=300, batch_seconds=3600, retries=1,
                            ax_window_ref="w", ax_tab_ref="tab", clock=lambda: self.now)

    def batch(self, *targets, **changes):
        targets = targets or (WEB,)
        return SearchBatch.from_sheet(targets, approved=targets, **(self.options | changes))

    def test_late_observation_keeps_original_positions_and_does_not_rewrite_scope(self):
        first = replace(WEB, version_ref=None, screen_ref="screen")
        alias = replace(first, origin="c")
        second = replace(SECOND, version_ref=None)
        batch = self.batch(first, second, alias)
        batch.advance(batch.take(ax=False), observe=lambda: receipt(version="later"))
        batch.advance(batch.take(ax=False), observe=lambda: receipt("second", None))
        rows = batch.checkpoint()[0]
        pins = _confirmed(rows, batch._queue.history)
        self.assertEqual(list(pins), [0, 1, 2])
        self.assertEqual(pins, {
            0: ReadPin(0, first, "a", 1, "private", "later"),
            1: ReadPin(1, second, "b", 1, "second", None),
            2: ReadPin(2, alias, "a", 1, "private", "later")})
        self.assertNotIn("private", repr(pins))
        with self.assertRaises(FrozenInstanceError):
            pins[0].attempt = 2
        with self.assertRaises(ValueError):
            _confirmed(rows[:-1], batch._queue.history)

    def test_receipt_number_is_reserved_even_when_changed_but_never_a_success(self):
        batch = self.batch(WEB, SECOND)
        batch.advance(batch.take(ax=False), observe=lambda: receipt(version="other"))
        batch.advance(batch.take(ax=False), observe=receipt)
        rows = batch.checkpoint()[0]
        self.assertEqual([f.reason for f in rows], ["CHANGED", "UNVERIFIED_RECEIPT"])
        self.assertEqual(_confirmed(rows, batch._queue.history), {})
        forged = replace(rows[0], state="awaiting_registration", record_ref="private", reason=None)
        with self.assertRaises(ValueError):
            _confirmed((forged, rows[1]), batch._queue.history)

    def test_out_of_order_completion_does_not_authorize_a_shared_record_across_groups(self):
        batch = self.batch(WEB, SECOND)
        a, b = batch.take(ax=False), batch.take(ax=False)
        batch.advance(b, observe=lambda: receipt("second"))
        batch.advance(a, observe=receipt)
        rows, history = batch.checkpoint()[0], batch._queue.history
        self.assertEqual([p.record_ref for p in _confirmed(rows, history).values()],
                         ["private", "second"])
        with self.assertRaisesRegex(ValueError, "EDITORIAL_RECEIPT"):
            _confirmed((rows[0], replace(rows[1], record_ref="private")),
                       (replace(history[0], record_ref="private"), history[1]))

    def test_retry_needs_its_own_history_observation_and_original_deadline(self):
        batch = self.batch()
        batch.fail(batch.take(ax=False), "TRANSIENT")
        batch.advance(batch.take(ax=False), observe=receipt)
        rows, history = batch.checkpoint()[0], batch._queue.history
        self.assertEqual(_confirmed(rows, history)[0].attempt, 2)
        retry, last = history
        ticket = last.ticket
        for change in (dict(observed_version="wrong"), dict(observed_version=None),
                       dict(ended=ticket.deadline), dict(ended=ticket.started - 1),
                       dict(ended=float("nan")), dict(record_ref="unrelated"),
                       dict(ticket=replace(ticket, attempt=True)), dict(ticket=replace(ticket, stage="open"))):
            with self.assertRaises(ValueError):
                _confirmed(rows, (retry, replace(last, **change)))
        for altered in ((last,), history[::-1], (replace(retry, status="gap"), last),
                        (replace(retry, ticket=replace(retry.ticket, deadline=301)), last)):
            with self.assertRaises(ValueError):
                _confirmed(rows, altered)
        for change in (dict(target=SECOND), dict(leader="b"), dict(attempt=1),
                       dict(target=replace(WEB, state_ref="t"))):
            with self.assertRaises(ValueError):
                _confirmed((replace(rows[0], **change),), history)

    def test_backup_aliases_need_their_shared_failed_primary_before_issue(self):
        alias = replace(WEB, origin="b")
        backup = replace(WEB, channel="other", origin="c", fallback_for="a")
        other = replace(backup, origin="d", fallback_for="b")
        batch = self.batch(WEB, backup, alias, other)
        batch.fail(batch.take(ax=False), "NOT_FOUND")
        batch.advance(batch.take(ax=False), observe=receipt)
        rows, history = batch.checkpoint()[0], batch._queue.history
        self.assertEqual(tuple(_confirmed(rows, history)), (1, 3))
        for altered in (history[1:], history[::-1], (replace(history[0], reason="CHANGED"), history[1])):
            with self.assertRaises(ValueError):
                _confirmed(rows, altered)
        wrong = replace(rows[3], target=replace(other, fallback_for=None))
        with self.assertRaisesRegex(ValueError, "EDITORIAL_PARENT"):
            _confirmed((*rows[:3], wrong), history)

    def test_later_document_conflict_withdraws_an_original_success(self):
        batch = self.batch(REQUEST.target, CHANGED.target)
        for row, record, raw in ((REQUEST, "one", RAW), (CHANGED, "two", OTHER)):
            batch.inspect_fields(batch.take(ax=False), requests=[row], approved=[replace(row)],
                                 read=lambda positions: (row.document, record, raw),
                                 extract=lambda data: [row.cell])
        rows = batch.checkpoint()[0]
        self.assertEqual(batch._queue.history[0].status, "read")
        self.assertTrue(all(f.reason == "DOCUMENT_CONFLICT" for f in rows))
        self.assertEqual(_confirmed(rows, batch._queue.history), {})

    def test_discovery_validates_batch_before_observation_and_checks_detail_stage(self):
        item = request("a", version_ref="v")
        targets = [task(item)]
        options = dict(self.options, approved=targets, origins=["a"], reuse_first=True,
                       search_view=AXView("w", "tab", True, "p", "search", query="q", query_focused=True))
        for invalid in ("", " ", True):
            with self.assertRaisesRegex(ValueError, "EDITORIAL_BATCH"):
                SearchBatch.from_discovery(targets, **dict(options, batch_ref=invalid, observe=self.fail))

        def screen():
            return results(), [visible("a", version_ref="v")]

        batch = SearchBatch.from_discovery(targets, observe=screen, **options)
        opened = batch.advance(batch.take(ax=True), observe=screen)
        batch.advance(opened, observe=lambda: evidence(item, "r"))
        pin = _confirmed(batch.checkpoint()[0], batch._queue.history)[0]
        self.assertEqual(pin, ReadPin(0, targets[0], "a", 1, "r", "v"))
        self.assertEqual(batch._batch_ref, "batch")

    def test_missing_batch_pending_reentry_and_broken_clock_block_review(self):
        with self.assertRaisesRegex(ValueError, "EDITORIAL_BATCH"):
            review(self.batch(batch_ref=None))
        batch = self.batch()
        for expected in ("queued", "active", "retry"):
            self.assertEqual(batch.checkpoint()[0][0].state, expected)
            with self.assertRaisesRegex(ValueError, "EDITORIAL_PENDING"):
                review(batch)
            if expected == "queued":
                step = batch.take(ax=False)
            elif expected == "active":
                batch.fail(step, "TRANSIENT")

        def read():
            with self.assertRaisesRegex(ValueError, "OBSERVATION_IN_PROGRESS"):
                review(batch)
            return receipt()

        batch.advance(batch.take(ax=False), observe=read)
        self.now = 10
        with self.assertRaisesRegex(ValueError, "INVALID_CLOCK"):
            review(batch)
        self.assertEqual(batch.checkpoint()[0][0].record_ref, "private")
