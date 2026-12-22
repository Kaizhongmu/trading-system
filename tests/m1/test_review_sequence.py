"""Authorized position tokens only, with a deterministic local clock and no UI."""
from copy import copy, deepcopy
from dataclasses import replace
import json
import pickle
import unittest

from trading_system.collection import AXView
from trading_system.headlines import HeadlineReview, ScreenPlan
from trading_system.screen_plan import ScreenRequest

if __package__:
    from .test_query_reuse import request
    from .test_search_batch import evidence, task
else:
    from test_query_reuse import request
    from test_search_batch import evidence, task


class Sequence(unittest.TestCase):
    def setUp(self):
        self.now = 20
        self.sampling = []
        self.bad = None
        self.actions = []
        self.items = [request(str(i), publisher=p, query=w, state_ref=s, version_ref="v",
                              screen_ref="new-" + str(i)) for i, (p, w, s) in enumerate(
                                  (("p", "a", "one"), ("q", "b", "one"), ("p", "a", "one"),
                                   ("p", "a", "two")))]

    def clock(self):
        self.sampling.append(len(self.actions))
        return -1 if len(self.sampling) == self.bad else self.now

    def focus(self, i):
        self.actions.append(("search", i))
        row = self.items[i]
        return AXView("w", "tab", True, row.publisher, "search", query=row.query, query_focused=True)

    def screen(self, i, *, first=False, extra=(), items=None, screen=None):
        self.actions.append(("observe", i))
        row = self.items[i]
        view = AXView("w", "tab", True, row.publisher, "results", query=row.query,
                      screen_ref=screen or (f"old-{i}" if first else row.screen_ref))
        cards = [self.row(j) for j in ((i,) if items is None else items)]
        return view, [*cards, *extra]

    def row(self, i, **edits):
        r = self.items[i]
        return dict(publisher=r.publisher, title=r.title, target_ref=r.target_ref,
                    version_ref=r.version_ref) | edits

    def plan(self, count=2):
        plans = [ScreenPlan(r.origin, r.channel, r.publisher, r.query, r.state_ref, "w", "tab")
                 for r in self.items[:count]]
        rows = [ScreenRequest(plan, "private-batch", "search") for plan in plans]
        starts = {"p": 10, "q": 0}
        packet = HeadlineReview.from_requests(
            rows, approved=[replace(r) for r in rows], batch_ref="private-batch",
            draft=True, untouched=True, no_retries=True, batch_started=0, source_seconds=300,
            source_started={r.publisher: starts[r.publisher] for r in plans},
            batch_seconds=3600, retries=1, clock=self.clock)
        for i in range(count):
            self.assertEqual(packet.scan(i, search_view=self.focus(i),
                                         observe=lambda: self.screen(i, first=True)), "scanned")
        return packet

    def seal(self, packet, *, select=None, approve=None):
        def sheet(groups):
            return [(h, task(r, screen_ref=None)) for h, r in zip(groups, self.items)]
        proofs = frozenset((r.publisher, r.title, r.target_ref, r.version_ref) for r in self.items)
        return packet.sequence(verified=proofs, select=select or sheet,
                               approve=approve or (lambda g: sheet(g)))

    def inspect(self, series, i, positions=None, **kwargs):
        def bind(hits):
            self.actions.append(("bind", hits))
            return [task(self.items[i])]
        opts = dict(search=lambda: self.focus(i), observe=lambda: self.screen(i),
                    bindings=bind, reuse_first=True)
        return series.inspect((i,) if positions is None else positions, **(opts | kwargs))

    def read(self, series, i, *, ref=None, extra=(), pos=None, first=None):
        step = first or series.take(ax=True)
        self.assertEqual(step.positions, (i if pos is None else pos,))
        if step.stage == "query":
            step = series.advance(step, observe=lambda: self.focus(i))
        opened = series.advance(step, observe=lambda: self.screen(i, extra=extra))
        self.assertEqual(opened.stage, "open")
        series.advance(opened, observe=lambda: evidence(self.items[i], ref or f"private-{i}"))

    def test_both_sheets_must_match_in_original_order(self):
        for order, checked in (((0, 1), (1, 0)), ((1, 0), (1, 0)), ((0,), (0, 1)), ((1,), ())):
            def choose(groups, rows):
                return [(groups[i], task(self.items[i], screen_ref=None)) for i in rows]
            packet = self.plan()
            info, series = self.seal(packet, select=lambda g: choose(g, order),
                                     approve=lambda g: choose(g, checked))
            self.assertEqual(info["status"], "APPROVAL_MISMATCH")
            self.assertIsNone(series)
            with self.assertRaisesRegex(ValueError, "HEADLINE_INACTIVE"):
                self.seal(packet)
        self.assertEqual(self.seal(self.plan(), select=lambda g: [])[0]["status"], "CANCELLED")
        self.assertEqual(self.seal(self.plan(), select=tuple, approve=tuple)[0]["status"],
                         "APPROVAL_MISMATCH")

    def test_global_order_breaks_on_unselected_screen_and_purpose(self):
        def select(groups):
            return [(groups[i], task(self.items[i], screen_ref=None)) for i in (0, 2, 3)]
        packet = self.plan(4)
        report, series = self.seal(packet, select=select, approve=lambda g: select(g))
        self.assertEqual(report["scopes"], ((0,), (1,), (2,)))
        self.assertFalse({"groups", "conflicts", "selected_groups"} & report.keys())
        for pos, i in enumerate((0, 2, 3)):
            self.assertTrue(self.inspect(series, i, (pos,))["offered"])
            with self.assertRaisesRegex(ValueError, "REVIEW_UNFINISHED"):
                packet.positions_for(i)
            self.read(series, i, pos=pos)
        final, batch = series.finish()
        self.assertEqual(final["status"], "complete")
        self.assertEqual([f.record_ref for f in batch.checkpoint()[0]],
                         ["private-0", "private-2", "private-3"])
        self.assertEqual([e[1] for e in self.actions if e[0] == "bind"], [(0,), (1,), (2,)])
        self.assertEqual(packet.positions_for(1)["status"], "review")
        self.assertNotIn("private", json.dumps(final))

    def test_late_conflict_reaches_original_applicant_only_after_closure(self):
        packet = self.plan()
        report, series = self.seal(packet)
        self.assertFalse({"groups", "conflicts", "selected_groups"} & report.keys())
        self.inspect(series, 0)
        self.read(series, 0)
        self.inspect(series, 1)
        self.read(series, 1, extra=(self.row(0, publisher="q"),))
        with self.assertRaisesRegex(ValueError, "REVIEW_UNFINISHED"):
            packet.positions_for(0)
        findings, _ = series.finish()[1].checkpoint()
        self.assertEqual(findings[0].reason, "DOCUMENT_CONFLICT")
        self.assertEqual(packet.positions_for(0)["groups"], ())
        self.assertEqual(packet.positions_for(0)["conflicts"], (0,))
        self.assertEqual(packet.positions_for(1)["groups"], ((0,),))

    def test_a_changed_plan_does_not_authorize_another_search_or_erase_a_break(self):
        for change in ("before", "during"):
            plans = [ScreenPlan(r.origin, r.channel, r.publisher, r.query, r.state_ref, "w", "tab")
                     for r in self.items[:3]]
            packet = HeadlineReview(plans, approved=[replace(p) for p in plans],
                                    batch_started=0, source_seconds=300, source_started={"p": 0, "q": 0},
                                    batch_seconds=3600, retries=1, clock=self.clock)

            def change_middle():
                vars(plans[1]).update(publisher="p", query="a", state_ref="one")
            if change == "before":
                change_middle()
            for i in range(3):
                self.assertEqual(packet.scan(i, search_view=self.focus(i),
                                             observe=lambda: self.screen(i, first=True)), "scanned")

            def select(groups):
                change_middle()
                return [(groups[i], task(self.items[i], screen_ref=None)) for i in (0, 2)]
            report, series = self.seal(packet, select=select, approve=lambda g: select(g))
            self.assertEqual(report["scopes"], ((0,), (1,)))
            series.cancel()
            series.finish()

    def test_adjacent_scopes_only_and_immutable_selection(self):
        self.items[1] = replace(self.items[1], publisher="p", query="a")
        def approve(gs):
            return [(g, task(r, screen_ref=None)) for g, r in zip(gs, self.items)]
        report, series = self.seal(self.plan(), approve=approve)
        self.assertEqual(report["scopes"], ((0, 1),))
        known = task(self.items[0])
        info = self.inspect(series, 0, (0, 1), observe=lambda: self.screen(0, items=(1, 0)),
                            bindings=lambda hits: [known])
        self.assertEqual((info["bound"], info["held"]), (1, 1))
        object.__setattr__(known, "title", "edited")
        self.read(series, 0)
        findings, _ = series.finish()[1].checkpoint()
        self.assertEqual(findings[0].target, task(self.items[0]))
        self.assertEqual(findings[1].reason, "BINDING_REQUIRED")

    def test_refuse_reentry_replay_and_early_handoff(self):
        packet = self.plan()
        info, series = self.seal(packet)
        self.assertEqual(info["scopes"], ((0,), (1,)))
        for method in (copy, deepcopy, pickle.dumps):
            with self.assertRaises(TypeError):
                method(series)
        with self.assertRaisesRegex(ValueError, "SEQUENCE_UNFINISHED"):
            series.finish()
        for pos in ((False,), (1,), (0, 1), [0]):
            with self.assertRaisesRegex(ValueError, "SEQUENCE_ORDER"):
                self.inspect(series, 0, pos)

        def fresh():
            for action in (series.finish, series.cancel, series.progress, lambda: series.take(ax=True)):
                with self.assertRaisesRegex(ValueError, "SEQUENCE_BUSY"):
                    action()
            return self.screen(0)

        self.inspect(series, 0, observe=fresh)
        step = series.take(ax=True)
        with self.assertRaisesRegex(ValueError, "SEQUENCE_PENDING"):
            self.inspect(series, 1)
        with self.assertRaisesRegex(ValueError, "INVALID_STEP"):
            series.ready(copy(step))
        self.read(series, 0, first=step)
        self.assertNotIn("private", json.dumps(series.progress()))
        self.assertFalse(hasattr(series, "checkpoint") or hasattr(series, "editorial_work"))
        with self.assertRaisesRegex(ValueError, "SEQUENCE_UNFINISHED"):
            series.finish()
        self.assertEqual(series.cancel()["status"], "CANCELLED")
        self.assertIsNone(series.finish()[1])
        with self.assertRaisesRegex(ValueError, "SEQUENCE_CLOSED"):
            series.finish()
        with self.assertRaisesRegex(ValueError, "REVIEW_UNFINISHED"):
            packet.positions_for(0)

    def test_conflict_before_its_own_scope_skips_binding_and_does_not_block_neighbours(self):
        _, series = self.seal(self.plan(3))
        self.inspect(series, 0)
        self.read(series, 0, extra=(self.row(1, version_ref=None),))
        scan = self.inspect(series, 1, bindings=lambda *_: self.fail())
        self.assertEqual((scan["bound"], scan["held"]), (0, 1))
        self.assertIsNone(series.take(ax=True))
        self.inspect(series, 2)
        self.read(series, 2)
        batch = series.finish()[1]
        findings, report = batch.checkpoint()
        self.assertEqual(findings[1].reason, "DOCUMENT_CONFLICT")
        self.assertEqual(report["by_request"], {"awaiting_registration": 2, "not_dispatched": 1})

    def test_old_screen_or_focus_on_last_scope_suppresses_all_outputs(self):
        for route in ("focus", "first", "fresh", "bad_binding", "replayed_view"):
            packet = self.plan()
            _, series = self.seal(packet)
            old = self.focus(0)
            self.inspect(series, 0, search=lambda: old)
            self.read(series, 0)
            bad = dict(focus=dict(search=lambda: old),
                       first=dict(observe=lambda: self.screen(1, screen="old-0")),
                       fresh=dict(observe=lambda: self.screen(1, screen="new-0")),
                       bad_binding=dict(bindings=lambda _: [task(self.items[0])]),
                       replayed_view=dict(search=lambda: replace(old, surface="results")))
            result = self.inspect(series, 1, **bad[route])
            self.assertEqual(result["status"], "BINDING_REQUIRED" if route == "bad_binding"
                             else "AX_MISMATCH")
            self.assertIsNone(series.take(ax=True))
            self.assertIsNone(series.finish()[1])
            with self.assertRaisesRegex(ValueError, "REVIEW_UNFINISHED"):
                packet.positions_for(0)

    def test_joint_deadline_is_not_replaced_by_later_deadline_of_last_source(self):
        for where in ("before", "search", "bad", "bind", "after"):
            self.now = 299
            packet = self.plan(3)
            _, series = self.seal(packet)
            for i in (0, 1):
                self.inspect(series, i)
                self.read(series, i)

            def focus():
                if where in ("bad", "search"):
                    self.now = 300
                return self.focus(1 if where == "bad" else 2)

            def bind(_):
                if where == "bind":
                    self.now = 300
                return [task(self.items[2])]

            if where == "before":
                self.now = 300
            before = len(self.actions)
            info = self.inspect(series, 2, search=focus, bindings=bind)
            if where == "after":
                self.now = 301
                self.assertTrue(info["offered"])
                self.read(series, 2)
                self.assertEqual(series.finish()[0]["status"], "complete")
            else:
                self.assertEqual(info["status"], "SOURCE_TIMEOUT")
                self.assertEqual(info["foreground_halted"], where == "bad")
                self.assertIsNone(series.finish()[1])
                self.assertEqual(len(self.actions) - before, 0 if where == "before"
                                 else 2 if where == "bind" else 1)

    def test_cancel_clock_or_interruption_never_releases_earlier_scope(self):
        for failure in ("interrupt", "clock", "cancel"):
            self.now = 20
            _, series = self.seal(self.plan())
            self.inspect(series, 0)
            self.read(series, 0)
            if failure == "interrupt":
                def broken():
                    raise KeyboardInterrupt
                with self.assertRaises(KeyboardInterrupt):
                    self.inspect(series, 1, observe=broken)
                expected = "INTERRUPTED"
            elif failure == "clock":
                self.now = 19
                expected = self.inspect(series, 1)["status"]
                self.assertEqual(expected, "INVALID_CLOCK")
            else:
                expected = series.cancel()["status"]
            final, batch = series.finish()
            self.assertEqual(final["status"], expected)
            self.assertIsNone(batch)
            self.assertNotIn("private", json.dumps(final))

    def test_interruption_during_early_close_or_position_projection_cancels_everything(self):
        from unittest.mock import patch

        for phase in ("early", "projection"):
            packet = self.plan()
            _, series = self.seal(packet)
            for i in ((0,) if phase == "early" else (0, 1)):
                self.inspect(series, i)
                self.read(series, i)
            owner, method = ((series._batch, "checkpoint") if phase == "early"
                             else (packet._routes, "dispute"))
            with patch.object(owner, method, side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    series.finish()
            with self.assertRaisesRegex(ValueError, "SEQUENCE_PENDING"):
                self.inspect(series, 1)
            self.assertIsNone(series.take(ax=True))
            self.assertIsNone(series.finish()[1])
            with self.assertRaisesRegex(ValueError, "REVIEW_UNFINISHED"):
                packet.positions_for(0)

    def test_interruption_in_final_checkpoint_is_permanent(self):
        for signal in (KeyboardInterrupt, SystemExit, GeneratorExit):
            with self.subTest(signal=signal):
                calls = []
                original = self.clock

                def clock():
                    if calls:
                        calls.append(1)
                        if len(calls) == 2:
                            raise signal
                    return original()

                self.clock = clock
                packet = self.plan()
                _, series = self.seal(packet)
                for i in (0, 1):
                    self.inspect(series, i)
                    self.read(series, i)
                calls.append(0)
                with self.assertRaises(signal):
                    series.finish()
                self.assertEqual(series.progress()["status"], "INTERRUPTED")
                report, batch = series.finish()
                self.assertTrue(report["foreground_halted"])
                self.assertEqual(report["status"], "INTERRUPTED")
                self.assertIsNone(batch)
                self.assertNotIn("private", json.dumps(report))
                with self.assertRaisesRegex(ValueError, "REVIEW_UNFINISHED"):
                    packet.positions_for(0)
                self.assertEqual(calls, [0, 1])
                self.clock = original

    def test_every_clock_failure_from_selection_to_final_ledger_stops_without_prefix(self):
        def run():
            packet = self.plan()
            start = len(self.sampling)
            entry, series = self.seal(packet)
            if series is None:
                return start, entry, None
            for i in range(2):
                if self.inspect(series, i)["status"] != "inspected":
                    break
                first = series.take(ax=True)
                if first is None or not series.ready(first):
                    break
                opened = series.advance(first, observe=lambda: self.screen(i))
                if opened is None or not series.ready(opened):
                    break
                series.advance(opened, observe=lambda: evidence(self.items[i], f"id-{i}"))
                if series.progress()["status"] != "in_progress":
                    break
            return start, *series.finish()
        start, report, _ = run()
        self.assertEqual(report["status"], "complete")
        for sample in range(start + 1, len(self.sampling) + 1):
            with self.subTest(sample=sample):
                self.sampling.clear()
                self.actions.clear()
                self.bad = sample
                _, report, batch = run()
                self.assertEqual(report["status"], "INVALID_CLOCK")
                self.assertTrue(report["foreground_halted"])
                self.assertIsNone(batch)
                self.assertEqual(len(self.sampling), sample)
                self.assertEqual(len(self.actions), self.sampling[-1])

    def test_failures_cannot_create_a_second_budget_or_reuse_a_previous_shortcut(self):
        _, series = self.seal(self.plan(3))
        self.inspect(series, 0)
        series.fail(series.take(ax=True), "LOADING", observe=lambda: self.screen(0)[0])
        with self.assertRaisesRegex(ValueError, "SEQUENCE_PENDING"):
            self.inspect(series, 1)
        retry = series.take(ax=True)
        self.assertEqual((retry.stage, retry.attempt), ("query", 2))
        self.read(series, 0, first=retry)
        self.inspect(series, 1)
        series.discard_first()
        second = series.take(ax=True)
        self.assertEqual(second.stage, "query")
        self.read(series, 1, first=second)
        self.inspect(series, 2)
        series.fail(series.take(ax=True), "LOADING", observe=lambda: self.screen(2)[0])
        self.assertIsNone(series.take(ax=True))
        info, batch = series.finish()
        self.assertEqual(info["timing"]["retries_executed"], 1)
        self.assertEqual(batch.checkpoint()[0][2].reason, "LOADING")
