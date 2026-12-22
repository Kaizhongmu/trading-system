"""Single-owner operator handoffs on anonymous positions only."""
from dataclasses import replace
import json
import unittest

from trading_system.collection import ReadRequest
from trading_system.search_batch import Receipt, SearchBatch
from trading_system.triage import Target

if __package__:
    from .test_query_reuse import card, request, results, visible
else:
    from test_query_reuse import card, request, results, visible


def task(r, **changes):
    return replace(Target(r.origin, r.publisher, r.channel, r.state_ref, r.target_ref, r.title,
                          r.version_ref, query=r.query, screen_ref=r.screen_ref), **changes)


def search(r):
    return card(r, surface="search", query_focused=True)


def evidence(r, ref):
    detail = card(r, surface="article", tab_ref="detail", opened_from="tab", query=None)
    return Receipt(ref, r.target_ref, r.state_ref, r.version_ref, detail)


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.now = 10
        self.a, self.b = request("a"), request("b")
        self.opts = dict(source_started={"p": 0}, batch_started=0, source_seconds=300,
                         batch_seconds=3600, retries=1, ax_window_ref="w", ax_tab_ref="tab",
                         clock=lambda: self.now)
        self.web = ReadRequest("web", "p", "web", "t", "v", "s")

    def batch(self, *items, **opts):
        tasks = tuple(map(task, items))
        return SearchBatch(tasks, items, **(self.opts | dict(approved=tasks) | opts))

    def first(self, batch):
        step = batch.take(ax=True)
        self.assertEqual((step.stage, step.positions), ("query", (0,)))
        step = batch.advance(step, observe=lambda: search(self.a))
        self.assertEqual(step.stage, "card")
        return batch.advance(step, observe=lambda: (results(), [visible("a"), visible("b")]))

    def test_two_paths_keep_original_positions_and_hide_all_content(self):
        copy = replace(self.b, origin="third")
        tasks = [task(self.a), task(self.b), task(copy)]
        batch = SearchBatch(tasks, [copy, self.b, self.a], approved=tasks, **self.opts)
        tasks.clear()
        opened = self.first(batch)
        self.assertEqual(opened.stage, "open")
        self.assertIsNone(batch.advance(opened, observe=lambda: evidence(self.a, "private-1")))
        nxt = batch.take(ax=True)
        self.assertEqual((nxt.stage, nxt.positions), ("recheck", (1, 2)))
        self.assertIsNone(batch.take(ax=True))
        nxt = batch.advance(nxt, observe=lambda: (results(), (visible(i) for i in "ab")))
        self.assertEqual(nxt.stage, "open")
        self.assertIsNone(batch.advance(nxt, observe=lambda: evidence(self.b, "private-2")))
        local, report = batch.checkpoint()
        self.assertEqual([x.record_ref for x in local], ["private-1", "private-2", "private-2"])
        self.assertEqual(report["by_request"], {"awaiting_registration": 3})
        self.assertEqual(report["read_groups"], 2)
        self.assertEqual([g["route"] for g in report["timing"]["groups"]], ["query", "recheck"])
        self.assertFalse(report["coverage_verified"] or report["delivered"])
        self.assertNotIn("private", json.dumps(report))
        self.assertNotIn("third", repr(nxt))

    def test_wrong_receipt_or_reused_reference_does_not_authorize_a_second_read(self):
        for bad in (evidence(self.b, "first"), evidence(self.a, "new"), None,
                    replace(evidence(self.b, "new"), state_ref="x")):
            batch = self.batch(self.a, self.b)
            batch.advance(self.first(batch), observe=lambda: evidence(self.a, "first"))
            opened = batch.advance(batch.take(ax=True), observe=lambda: (results(), [visible("b")]))
            batch.advance(opened, observe=lambda: bad)
            local, report = batch.checkpoint()
            self.assertIsNone(local[1].record_ref)
            self.assertEqual(report["by_request"], {"awaiting_registration": 1, "gap": 1})

    def test_first_search_and_direct_card_also_scan_past_the_first_match(self):
        for word in (None, "q"):
            item = replace(self.a, query=word)
            for tail in [visible("a", title="other"), visible("b", extra="other")]:
                batch = self.batch(item, self.b, self.web)
                t = batch.take(ax=True)
                if word:
                    t = batch.advance(t, observe=lambda: search(item))
                self.assertEqual(t.stage, "card")
                self.assertIsNone(batch.advance(t, observe=lambda: (results(query=word), [visible("a"), tail])))
                self.assertIsNone(batch.take(ax=True))
                self.assertEqual(batch.take(ax=False).positions, (2,))
                rows, _ = batch.checkpoint()
                self.assertEqual([x.reason for x in rows[:2]], ["AX_MISMATCH", "AX_HALTED"])

    def test_wrong_window_or_expiry_before_card_read_never_touches_cards(self):
        for fault in ("window", "before", "start", "during"):
            self.now = 250
            batch = self.batch(self.a)
            step = batch.advance(batch.take(ax=True), observe=lambda: search(self.a))
            calls = []

            def cards():
                calls.append("first")
                self.now = 300
                yield visible("a")
                calls.append("second")

            def observe():
                calls.append("view")
                if fault == "start":
                    self.now = 300
                return results(window_ref="x" if fault == "window" else "w"), cards()

            self.now = 300 if fault == "before" else 299
            self.assertIsNone(batch.advance(step, observe=observe))
            rows, _ = batch.checkpoint()
            self.assertEqual(rows[0].reason, "AX_MISMATCH" if fault == "window" else "SOURCE_TIMEOUT")
            self.assertEqual(calls, [] if fault == "before" else
                             ["view", "first"] if fault == "during" else ["view"])

    def test_step_is_not_transferable_repeatable_or_reentrant(self):
        first, second = self.batch(self.a), self.batch(self.a)
        left, right = first.take(ax=True), second.take(ax=True)
        for stale in (right, replace(left)):
            with self.assertRaises(ValueError):
                first.advance(stale, observe=lambda: search(self.a))

        def observe():
            with self.assertRaises(ValueError):
                first.checkpoint()
            with self.assertRaises(ValueError):
                first.take(ax=False)
            return search(self.a)

        self.assertEqual(first.advance(left, observe=observe).stage, "card")
        with self.assertRaises(ValueError):
            first.advance(left, observe=observe)
        self.now = 301
        local, _ = second.checkpoint()
        self.assertEqual(local[0].state, "gap")
        with self.assertRaises(ValueError):
            second.advance(right, observe=observe)

    def test_all_gaps_and_untouched_intents_are_present_before_and_after_expiry(self):
        tasks = [task(request(k)) for k in "abcde"]
        batch = SearchBatch(tasks, [self.a], approved=tasks[:4], missing=["b"], ambiguous=["c"], **self.opts)
        rows, report = batch.checkpoint()
        self.assertEqual([f.state for f in rows],
                         ["queued", "missing", "ambiguous", "not_dispatched", "not_approved"])
        self.assertEqual(report["timing"]["attempts"], 0)
        self.now = 300
        self.assertIsNone(batch.take(ax=True))
        self.assertEqual(batch.checkpoint()[1]["timing"]["skipped"], 1)

    def test_refuses_conflicts_before_a_single_dispatch(self):
        for options in (dict(approved=[]), dict(missing=["a"]), dict(source_started={})):
            with self.assertRaises(ValueError):
                self.batch(self.a, **options)
        for delta in (dict(query="x"), dict(screen_ref="x"), dict(target_ref="x"), dict(version_ref="v")):
            with self.assertRaises(ValueError):
                SearchBatch([task(self.a)], [replace(self.a, **delta)], approved=[task(self.a)], **self.opts)

    def test_mismatched_echo_keeps_retry_in_same_source_window_and_preserves_original_gap(self):
        self.now = 230
        tasks = [task(self.a), task(self.web, fallback_for="a")]
        batch = SearchBatch(tasks, [self.a, self.web], approved=tasks, **self.opts)
        self.assertIsNone(batch.take(ax=False))
        self.now = 295
        batch.advance(batch.take(ax=True), observe=lambda: replace(search(self.a), query="x"))
        retry = batch.take(ax=True)
        self.assertEqual(retry.attempt, 2)
        self.now = 299
        batch.advance(retry, observe=lambda: replace(search(self.a), query="x"))
        web = batch.take(ax=False)
        self.assertEqual(web.stage, "read")
        batch.advance(web, observe=lambda: Receipt("r", "t", "s", "v"))
        local, report = batch.checkpoint()
        self.assertEqual([x.state for x in local], ["gap", "awaiting_registration"])
        self.assertEqual((report["fallback_requests"], report["timing"]["retries_executed"]), (1, 1))

    def test_skipping_an_unneeded_front_backup_does_not_cancel_ongoing_recheck(self):
        backup = task(request("f"), fallback_for="web")
        targets = [task(self.a), task(self.b), task(request("c")), task(self.web), backup]
        batch = SearchBatch.from_sheet(targets, approved=targets, **self.opts)
        other = batch.take(ax=False)
        batch.advance(self.first(batch), observe=lambda: evidence(self.a, "first"))
        b = batch.take(ax=True)
        self.assertEqual(b.stage, "recheck")
        batch.advance(other, observe=lambda: Receipt("second", "t", "s", "v"))
        self.assertTrue(batch.ready(b))
        opened = batch.advance(b, observe=lambda: (results(), [visible("b")]))
        self.assertIsNotNone(opened)
        batch.advance(opened, observe=lambda: evidence(self.b, "third"))
        self.assertEqual(batch.take(ax=True).stage, "recheck")
        local, report = batch.checkpoint()
        self.assertEqual(local[-1].reason, "FALLBACK_NOT_NEEDED")
        self.assertEqual(report["primary_states"], dict(awaiting_registration=3, active=1))

    def test_initial_miss_without_clock_cannot_restart_source_via_another_channel(self):
        self.now = 310
        x = replace(self.web, origin="other", publisher="elsewhere")
        tasks = [task(self.a), task(self.web), task(x)]
        for key in ("missing", "ambiguous"):
            opts = self.opts | {key: ["a"], "source_started": {}}
            with self.assertRaises(ValueError):
                SearchBatch(tasks, [self.web], approved=tasks, **opts)
            b = SearchBatch.from_sheet(tasks, approved=tasks, **opts)
            self.assertEqual(b.take(ax=False).positions, (2,))
            self.assertIsNone(b.take(ax=False))
            self.assertEqual([r.state for r in b.checkpoint()[0]], [key, "not_dispatched", "active"])
            opts["source_started"] = {"p": 0}
            b = SearchBatch.from_sheet(tasks, approved=tasks, **opts)
            self.assertEqual(b.take(ax=False).positions, (2,))
            self.assertEqual(b.checkpoint()[0][1].reason, "SOURCE_TIMEOUT")

    def test_reserved_recheck_expires_in_preparation_without_input_or_card(self):
        for method in ("ready", "checkpoint", "advance", "fail"):
            self.now = 10
            batch = self.batch(self.a, self.b)
            batch.advance(self.first(batch), observe=lambda: evidence(self.a, "first"))
            repeat = batch.take(ax=True)
            self.now = 300
            calls = []
            if method == "ready":
                self.assertFalse(batch.ready(repeat))
            elif method == "advance":
                self.assertIsNone(batch.advance(repeat, observe=lambda: calls.append(1)))
            elif method == "fail":
                batch.fail(repeat, "LOADING", observe=lambda: calls.append(1))
            local, report = batch.checkpoint()
            self.assertEqual((calls, local[-1].reason), ([], "SOURCE_TIMEOUT"))
            group = report["timing"]["groups"][-1]
            self.assertEqual((group["route"], group["status"]), ("recheck", "gap"))
            for stage, seconds in (("query", None), ("preparation", 290), ("card", None)):
                self.assertEqual(group["stages"][stage]["sum_seconds"], seconds)

    def test_failed_recheck_observation_still_requires_original_window(self):
        batch = self.batch(self.a, self.b, request("c"))
        batch.advance(self.first(batch), observe=lambda: evidence(self.a, "first"))
        repeat = batch.take(ax=True)
        batch.fail(repeat, "LOADING", observe=lambda: results(window_ref="x"))
        local, report = batch.checkpoint()
        self.assertEqual([r.reason for r in local], [None, "AX_MISMATCH", "AX_HALTED"])
        self.assertEqual(report["timing"]["retries_requested"], 0)

    def test_failed_recheck_is_not_input_and_retry_uses_normal_query(self):
        batch = self.batch(self.a, self.b)
        batch.advance(self.first(batch), observe=lambda: evidence(self.a, "first"))
        repeat = batch.take(ax=True)
        self.assertEqual(repeat.stage, "recheck")
        self.now = 12

        def observe():
            self.now = 17
            return results()

        batch.fail(repeat, "LOADING", observe=observe)
        rows, report = batch.checkpoint()
        self.assertEqual(rows[1].state, "retry")
        group = report["timing"]["groups"][-1]
        self.assertEqual((group["route"], group["status"]), ("recheck", "retry"))
        for stage, seconds in (("query", None), ("preparation", 2), ("card", 5), ("total", 7)):
            self.assertEqual(group["stages"][stage]["sum_seconds"], seconds)
        retry = batch.take(ax=True)
        self.assertEqual((retry.stage, retry.attempt), ("query", 2))

    def test_sheet_keeps_unresolved_and_unapproved_rows_without_dispatching_a_backup(self):
        pending = replace(task(self.b), screen_ref=None)
        tasks = [task(self.a), pending, task(self.web, fallback_for="a"), task(request("c"))]
        b = SearchBatch.from_sheet(tasks, approved=tasks[:3], missing=["a"], **self.opts)
        self.assertIsNone(b.take(ax=True))
        self.assertIsNone(b.take(ax=False))
        local, report = b.checkpoint()
        self.assertEqual([f.state for f in local],
                         ["missing", "not_dispatched", "not_dispatched", "not_approved"])
        self.assertEqual(report["primary_states"], dict(missing=1, not_dispatched=1, not_approved=1))
        self.assertEqual(report["fallback_states"], dict(not_dispatched=1))
        self.assertEqual(report["timing"]["attempts"], 0)
        for starts in ({"p": 11}, {"p": False}, {"x": 0}):
            with self.assertRaises(ValueError):
                SearchBatch.from_sheet(tasks, approved=tasks[:3], missing=["a"],
                                       **(self.opts | dict(source_started=starts)))

    def test_suppressed_backup_and_unmeasured_primary_are_distinct(self):
        tasks = [task(self.a), task(self.web, fallback_for="a")]
        batch = SearchBatch.from_sheet(tasks, approved=tasks, **self.opts)
        batch.advance(self.first(batch), observe=lambda: evidence(self.a, "unique"))
        local, report = batch.checkpoint()
        self.assertEqual(local[1].reason, "FALLBACK_NOT_NEEDED")
        self.assertEqual(report["primary_states"], {"awaiting_registration": 1})
        self.assertEqual(report["fallback_states"], {"not_needed": 1})
        b = SearchBatch.from_sheet(tasks, approved=tasks, **(self.opts | dict(source_started={})))
        self.assertIsNone(b.take(ax=True))
        self.assertIsNone(b.take(ax=False))
        self.assertEqual(b.checkpoint()[1]["by_request"], {"not_dispatched": 2})

    def test_loading_retries_only_on_verified_surface_partial_remains_a_gap(self):
        tasks = [task(self.a), task(self.b)]
        batch = SearchBatch.from_sheet(tasks, approved=tasks, **self.opts)
        query = batch.take(ax=True)
        self.assertTrue(batch.ready(query))
        t = batch.advance(query, observe=lambda: search(self.a))
        batch.fail(t, "LOADING", observe=results)
        retry = batch.take(ax=True)
        self.assertEqual((retry.stage, retry.attempt), ("query", 2))
        checked = batch.advance(retry, observe=lambda: search(self.a))
        opened = batch.advance(checked, observe=lambda: (results(), [visible("a")]))
        batch.fail(opened, "PARTIAL", observe=lambda: evidence(self.a, "unused").view)
        self.assertEqual(batch.take(ax=True).positions, (1,))
        rows, report = batch.checkpoint()
        self.assertEqual((rows[0].reason, rows[0].attempt, rows[0].record_ref), ("PARTIAL", 2, None))
        self.assertEqual(report["timing"]["retries_executed"], 1)

    def test_failure_cannot_relabel_wrong_window_unknown_state_or_unseen_target(self):
        for reason, observation in (("LOADING", lambda: results(window_ref="other")),
                                    ("TRANSIENT", None), ("PARTIAL", results),
                                    ("NOT_FOUND", results), ("original-marker", results)):
            b = self.batch(self.a, self.b)
            step = b.advance(b.take(ax=True), observe=lambda: search(self.a))
            b.fail(step, reason, observe=observation)
            rows, report = b.checkpoint()
            self.assertEqual([f.reason for f in rows], ["AX_MISMATCH", "AX_HALTED"])
            self.assertNotIn("original-marker", repr(report))
            self.assertIsNone(b.take(ax=True))

    def test_budget_expired_after_permission_before_manual_action(self):
        b = self.batch(self.a, self.b)
        step = self.first(b)
        self.assertTrue(b.ready(step))
        self.now = 300
        self.assertFalse(b.ready(step))
        with self.assertRaises(ValueError):
            b.advance(step, observe=lambda: evidence(self.a, "late"))
        rows, report = b.checkpoint()
        self.assertEqual(rows[0].reason, "SOURCE_TIMEOUT")
        self.assertEqual(report["timing"]["timeouts"], 1)

    def test_first_scan_time_cannot_be_replaced_after_session_start(self):
        start = {"p": 0}
        tasks = [task(self.a)]
        batch = SearchBatch.from_sheet(tasks, approved=tasks, **(self.opts | dict(source_started=start)))
        step = batch.take(ax=True)
        start["p"] = 299
        self.now = 300
        self.assertFalse(batch.ready(step))
        for now in (float("inf"), 10**400, 1e300):
            with self.assertRaises(ValueError):
                self.batch(self.a, batch_started=now, source_started={"p": now}, clock=lambda: now)

    def test_exception_in_observer_never_escapes_or_succeeds(self):
        def broken():
            raise RuntimeError("original-marker")

        for position in ("query", "card", "open"):
            batch = self.batch(self.a)
            t = batch.take(ax=True)
            if position != "query":
                t = batch.advance(t, observe=lambda: search(self.a))
            if position == "open":
                t = batch.advance(t, observe=lambda: (results(), [visible("a")]))
            self.assertIsNone(batch.advance(t, observe=broken))
            local, report = batch.checkpoint()
            self.assertEqual(local[0].state, "gap")
            self.assertNotIn("original-marker", repr((local, report)))
