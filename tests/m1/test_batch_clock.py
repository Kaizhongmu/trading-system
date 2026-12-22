"""A single invalid reading must quarantine unfinished work without inventing time."""
from dataclasses import replace
from unittest import TestCase

from trading_system.search_batch import Receipt, SearchBatch

if __package__:
    from .test_search_batch import evidence, request, results, search, task, visible
    from .test_statements import DOC, KEY, RAW, REQUEST, SECOND, TARGET
else:
    from test_search_batch import evidence, request, results, search, task, visible
    from test_statements import DOC, KEY, RAW, REQUEST, SECOND, TARGET


class BatchClock(TestCase):
    def clock(self):
        self.calls += 1
        if self.fault is None:
            return 11
        # Only one bad sample. A second read would look normal again.
        fault, self.fault = self.fault, None
        self.failed_at = self.calls
        if isinstance(fault, Exception):
            raise fault
        return fault

    def batch(self, *targets):
        self.calls, self.fault, self.failed_at = 0, None, None
        return SearchBatch.from_sheet(targets, approved=targets, source_started={"p": 10},
                                      batch_started=0, source_seconds=300, batch_seconds=3600,
                                      retries=1, clock=self.clock, ax_window_ref="w", ax_tab_ref="tab")

    def frozen(self, batch, history=(), timings=()):
        rows, report = batch.checkpoint()
        self.assertTrue(report["clock_failed"])
        self.assertFalse(report["coverage_verified"] or report["delivered"])
        self.assertIsNone(batch.take(ax=False))
        self.assertIsNone(batch.take(ax=True))
        self.assertEqual(batch.checkpoint(), (rows, report))
        self.assertEqual(batch._queue.history, history)
        self.assertEqual(batch._queue.ax_timings(), timings)
        self.assertEqual(self.calls, self.failed_at)
        return rows

    def inspect(self, batch, step, stage, fault):
        stages = ("before", "read", "extract", "first", "second", "end")
        visited = []

        def mark(name):
            visited.append(name)
            if name == stage:
                self.fault = fault

        def read(positions):
            mark("read")
            return DOC, "record", RAW

        def cells():
            mark("first")
            yield KEY
            mark("second")
            yield SECOND.cell
            mark("end")

        def extract(raw):
            mark("extract")
            return cells()

        mark("before")
        result = batch.inspect_fields(step, requests=(REQUEST, SECOND), approved=(SECOND, REQUEST),
                                      read=read, extract=extract)
        self.assertEqual(visited, list(stages[:stages.index(stage) + 1]))
        self.assertEqual(result, dict(status="INVALID_CLOCK", positions=step.positions,
                                      matches=(), missing=(), ambiguous=(),
                                      coverage_verified=False, delivered=False))

    def test_bad_sample_at_each_field_boundary_exposes_no_prefix(self):
        for stage in ("before", "read", "extract", "first", "second", "end"):
            for fault in (10, "11", False, float("nan"), float("inf"), RuntimeError("private")):
                with self.subTest(stage=stage, fault=type(fault).__name__):
                    batch = self.batch(TARGET, SECOND.target)
                    self.inspect(batch, batch.take(ax=False), stage, fault)
                    for row in self.frozen(batch):
                        self.assertEqual((row.state, row.reason, row.record_ref, row.attempt),
                                         ("gap", "INVALID_CLOCK", None, 1))

    def test_prior_terminals_survive_and_all_unfinished_lanes_stop(self):
        done = replace(TARGET, origin="done", target_ref="done")
        skipped = replace(done, origin="skip", channel="backup", fallback_for="done")
        failed = replace(TARGET, origin="failed", target_ref="failed")
        retry = replace(TARGET, origin="retry", target_ref="retry")
        backup = replace(retry, origin="alt", channel="backup", fallback_for="retry")
        queued = replace(TARGET, origin="waiting", target_ref="next")
        batch = self.batch(done, skipped, failed, TARGET, SECOND.target,
                           retry, backup, queued, task(request("ax")))
        batch.advance(batch.take(ax=False), observe=lambda: Receipt("prior", "done", "s", "v"))
        batch.fail(batch.take(ax=False), "UNAVAILABLE")
        fields = batch.take(ax=False)
        batch.fail(batch.take(ax=False), "TRANSIENT")
        self.assertIsNotNone(batch.take(ax=True))
        prior, _ = batch.checkpoint()
        self.assertEqual([r.state for r in prior[3:]],
                         ["active", "active", "retry", "queued", "queued", "active"])
        self.assertEqual([(r.reason, r.record_ref) for r in prior[:3]],
                         [(None, "prior"), ("FALLBACK_NOT_NEEDED", None), ("UNAVAILABLE", None)])
        history = batch._queue.history
        self.inspect(batch, fields, "read", RuntimeError("private"))
        rows = self.frozen(batch, history)
        self.assertEqual(rows[:3], prior[:3])
        self.assertEqual([r.attempt for r in rows[3:]], [1, 1, 1, 0, 0, 1])
        self.assertTrue(all(r.state == "gap" and r.reason == "INVALID_CLOCK"
                            and r.record_ref is None for r in rows[3:]))

    def test_bad_clock_inside_live_recheck_propagates_and_keeps_prior_timing(self):
        a, b = request("a"), request("b")
        batch = self.batch(task(a), task(b))
        card = batch.advance(batch.take(ax=True), observe=lambda: search(a))
        opened = batch.advance(card, observe=lambda: (results(), [visible("a"), visible("b")]))
        batch.advance(opened, observe=lambda: evidence(a, "prior"))
        step = batch.take(ax=True)
        self.assertEqual(step.stage, "recheck")
        history, timings = batch._queue.history, batch._queue.ax_timings()
        self.assertEqual((len(history), len(timings)), (1, 1))
        seen = []

        def cards():
            seen.append("first")
            self.fault = RuntimeError("private")
            yield visible("b")
            seen.append("tail")
            yield visible("a")

        with self.assertRaisesRegex(ValueError, "^INVALID_CLOCK$"):
            batch.advance(step, observe=lambda: (results(), cards()))
        self.assertEqual(seen, ["first"])
        rows = self.frozen(batch, history, timings)
        self.assertEqual([(r.state, r.reason, r.record_ref) for r in rows],
                         [("awaiting_registration", None, "prior"), ("gap", "INVALID_CLOCK", None)])

    def test_ordinary_dispatch_never_relabels_first_fault_as_stale_ticket(self):
        for stage in ("take", "ready", "fail", "advance", "query", "card", "checkpoint"):
            with self.subTest(stage=stage):
                item = request("a")
                batch = self.batch(TARGET, task(item))
                if stage != "take":
                    step = batch.take(ax=stage in ("query", "card"))
                if stage == "card":
                    step = batch.advance(step, observe=lambda: search(item))
                    self.assertEqual(step.stage, "card")
                seen = []

                def cards():
                    seen.append("card")
                    yield visible("a")

                def observe():
                    seen.append("view")
                    self.fault = 10
                    if stage == "card":
                        return results(), cards()
                    return search(item) if stage == "query" else Receipt("r", "d", "s", "v")

                if stage not in ("advance", "query", "card"):
                    self.fault = 10
                try:
                    if stage == "take":
                        self.assertIsNone(batch.take(ax=False))
                    elif stage == "ready":
                        self.assertFalse(batch.ready(step))
                    elif stage == "fail":
                        self.assertIsNone(batch.fail(step, "TRANSIENT"))
                    elif stage == "checkpoint":
                        self.assertTrue(batch.checkpoint()[1]["clock_failed"])
                    else:
                        self.assertIsNone(batch.advance(step, observe=observe))
                except ValueError as exc:
                    self.assertNotEqual(stage, "checkpoint")
                    self.assertEqual(str(exc), "INVALID_CLOCK")
                self.assertEqual(seen, ["view"] if stage in ("advance", "query", "card") else [])
                self.assertEqual([r.reason for r in self.frozen(batch)], ["INVALID_CLOCK"] * 2)
