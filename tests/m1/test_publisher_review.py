"""Contract edges of the sequential publisher operator. No production input or GUI."""
from copy import copy, deepcopy
from dataclasses import replace
import json
import pickle
from unittest import TestCase

from trading_system.ax_cards import AXCards, Element, ScreenPin
from trading_system.ax_fields import AXNode, CardTable
from trading_system.collection import AXView
from trading_system.headlines import ScreenPlan
from trading_system.held_screen import HeldScreen, ScreenHold
from trading_system.publisher_review import PublisherReview
from trading_system.screen_plan import ScreenRequest

if __package__:
    from .test_editorial import REQ, RAW, T
    from .test_query_reuse import request
    from .test_search_batch import evidence, task
else:
    from test_editorial import REQ, RAW, T
    from test_query_reuse import request
    from test_search_batch import evidence, task


ITEMS = tuple(request(str(k), publisher=f"p{k}", version_ref="v", screen_ref=f"new-{k}")
              for k in range(3))


def sheet(names):
    return tuple(ScreenRequest(ScreenPlan(str(i), "apple_news", name, "q", "s", "w", "tab"),
                               "batch", "search", "share" + str(i)) for i, name in enumerate(names))


def item(i, **edits):
    t = ITEMS[i]
    return dict(publisher=t.publisher, title=t.title, target_ref=t.target_ref,
                version_ref=t.version_ref) | edits


def focus(i):
    return AXView("w", "tab", True, ITEMS[i].publisher, "search", query="q", query_focused=True)


def screen(i, *extra, ref=None):
    r = ITEMS[i]
    return AXView("w", "tab", True, r.publisher, "results",
                  query="q", screen_ref=ref or r.screen_ref), [item(i), *extra]


def material(i):
    r = ITEMS[i]
    src = replace(REQ.source, channel=r.channel, publisher=r.publisher, leader=r.origin,
                  target_ref=r.target_ref, title=r.title, record_ref=f"record-{i}")
    return replace(REQ, position=i, target=task(r), source=src)


class Publishers(TestCase):
    def setUp(self):
        self.now = 10
        self.samples = []
        self.interrupt = None
        self.bad = None
        self.calls = []

    def clock(self):
        self.samples.append(len(self.calls))
        if len(self.samples) == self.interrupt:
            raise KeyboardInterrupt
        return -1 if len(self.samples) == self.bad else self.now

    def runbook(self, names=("p0", "p1"), rows=None, **changes):
        rows = rows or sheet(names)
        return PublisherReview(rows, **(dict(
            approved=sheet(names), batch_ref="batch", draft=True, untouched=True, no_retries=True,
            independent=True, unstarted=True, batch_started=0, batch_seconds=3600, source_seconds=300,
            retries=1, clock=self.clock) | changes))

    def start(self, book, i, *, tails=()):
        self.assertEqual(book.begin((i,))["status"], "started")
        self.assertEqual(book.scan(i, search_view=focus(i),
                                   observe=lambda: screen(i, *tails, ref=f"old-{i}")), "scanned")

    def select(self, book, i, **changes):
        intent = task(ITEMS[i], screen_ref=None, **changes)
        return book.sequence(verified=frozenset({tuple(item(i).values())}),
                             select=lambda gs: [(gs[0], intent)],
                             approve=lambda gs: [(gs[0], replace(intent))])

    def inspect(self, book, i, **changes):
        def bind(positions):
            self.calls.append(("bindings", i))
            return [task(ITEMS[i])]
        return book.inspect((0,), **(dict(search=lambda: focus(i), observe=lambda: screen(i),
                                         bindings=bind, reuse_first=True) | changes))

    def read(self, book, i, *, tail=(), ref=None):
        step = book.take(ax=True)
        self.assertEqual(step.positions, (0,))
        self.assertTrue(book.ready(step))
        opened = book.advance(step, observe=lambda: screen(i, *tail))
        self.assertTrue(book.ready(opened))
        self.assertIsNone(book.advance(opened, observe=lambda: evidence(
            ITEMS[i], ref or f"record-{i}")))

    def complete(self, book, i, **changes):
        self.start(book, i)
        self.assertEqual(self.select(book, i)["status"], "sequenced")
        self.assertTrue(self.inspect(book, i)["offered"])
        self.read(book, i, **changes)
        self.assertEqual(book.finish_source()["status"], "complete")

    @staticmethod
    def headers(i):
        return [ScreenHold("batch", str(i), "s", "mode", f"run-{i}", ITEMS[i].screen_ref, True)
                for _ in range(4)]

    def held_source(self, book, i, holds):
        self.assertEqual(book.begin((i,))["status"], "started")
        self.assertEqual(book.scan(i, search_view=focus(i),
                                   observe=lambda: HeldScreen(*screen(i), holds[0])), "scanned")
        self.assertEqual(self.select(book, i)["status"], "sequenced")

    def held_inspect(self, book, i, holds, **changes):
        return book.inspect_here((0,), **(dict(
            approved_hold=holds[1], before=lambda: (screen(i)[0], holds[2]),
            observe=lambda: HeldScreen(*screen(i), holds[3]),
            bindings=lambda ids: [task(ITEMS[i])], reuse_first=True) | changes))

    def test_held_foreground_loss_at_stream_end_or_binding_withdraws_prior_source(self):
        for phase in ("approval", "before", "fresh", "initial", "end", "bind", "pure"):
            for late in (False, True):
                with self.subTest(phase=phase, late=late):
                    self.now = 10
                    book = self.runbook()
                    self.complete(book, 0)
                    holds = self.headers(1)
                    before, later = screen(1)[0], screen(1)[0]

                    def change(obj):
                        if phase != "pure":
                            vars(obj)["continuous" if type(obj) is ScreenHold else "frontmost"] = False
                        if late:
                            self.now = 310

                    def rows():
                        yield item(1)
                        change(holds[0] if phase == "initial" else later)

                    def start():
                        if phase == "approval":
                            change(holds[1])
                        return before, holds[2]

                    def observe():
                        if phase == "before":
                            change(before)
                        return HeldScreen(later, rows() if phase == "end" else [item(1)], holds[3])

                    def bind(positions):
                        self.assertIn(phase, ("fresh", "bind", "pure"))
                        change(later if phase == "fresh" else holds[3])
                        return [task(ITEMS[1])]

                    if phase == "initial":
                        book.begin((1,))
                        status = book.scan(1, search_view=focus(1),
                                           observe=lambda: HeldScreen(later, rows(), holds[0]))
                    else:
                        self.held_source(book, 1, holds)
                        result = self.held_inspect(book, 1, holds, before=start,
                                                   observe=observe, bindings=bind)
                        status = result["status"]
                        if phase == "pure" and not late:
                            self.assertTrue(result["offered"])
                            self.read(book, 1)
                        else:
                            self.assertFalse(result.get("offered"))
                    self.assertEqual(status, "SOURCE_TIMEOUT" if late else
                                     "inspected" if phase == "pure" else "AX_MISMATCH")
                    self.assertEqual(book.finish_source()["foreground_halted"], phase != "pure")
                    info, batch = book.finish()
                    if phase == "pure":
                        self.assertEqual(batch.checkpoint()[0][0].record_ref, "record-0")
                    else:
                        self.assertTrue(info["foreground_halted"])
                        self.assertIsNone(batch)

    def test_expired_focus_claim_prevents_cross_publisher_replay(self):
        for here in (False, True):
            for later in ("initial", "before", "observe"):
                with self.subTest(here=here, later=later):
                    self.now = 10
                    book = self.runbook()
                    old, new = self.headers(0), self.headers(1)
                    self.held_source(book, 0, old)
                    reused = screen(0)[0] if here else focus(0)

                    def last():
                        self.now = 310
                        return (reused, old[2]) if here else reused

                    result = (self.held_inspect(book, 0, old, before=last)
                              if here else self.inspect(book, 0, search=last))
                    self.assertEqual(result["status"], "SOURCE_TIMEOUT")
                    self.assertFalse(book.finish_source()["foreground_halted"])
                    reused.__init__(**vars(screen(1)[0]))
                    if later == "initial":
                        book.begin((1,))
                        status = book.scan(1, search_view=focus(1),
                                           observe=lambda: HeldScreen(reused, [item(1)], new[0]))
                    else:
                        self.held_source(book, 1, new)
                        changes = (dict(before=lambda: (reused, new[2])) if later == "before" else
                                   dict(observe=lambda: HeldScreen(reused, [item(1)], new[3])))
                        status = self.held_inspect(book, 1, new, **changes)["status"]
                    self.assertEqual(status, "AX_MISMATCH")
                    self.assertIsNone(book.finish()[1])

    def test_held_declarations_cannot_be_reinitialized_across_sources(self):
        for previous in range(4):
            for current in range(4):
                with self.subTest(previous=previous, current=current):
                    book = self.runbook()
                    old, new = self.headers(0), self.headers(1)
                    self.held_source(book, 0, old)
                    self.assertTrue(self.held_inspect(book, 0, old)["offered"])
                    self.read(book, 0)
                    self.assertEqual(book.finish_source()["status"], "complete")
                    old[previous].__init__(**vars(new[current]))
                    new[current] = old[previous]
                    if current == 0:
                        book.begin((1,))
                        status = book.scan(1, search_view=focus(1),
                                           observe=lambda: HeldScreen(*screen(1), new[0]))
                    else:
                        self.held_source(book, 1, new)
                        status = self.held_inspect(book, 1, new)["status"]
                    self.assertEqual(status, "AX_MISMATCH")
                    self.assertIsNone(book.finish()[1])

    def test_explicit_unstarted_contiguous_declaration_and_single_owner(self):
        for name in ("draft", "untouched", "unstarted", "independent", "no_retries"):
            for value in (False, 1):
                with self.assertRaises(ValueError):
                    self.runbook(**{name: value})
        with self.assertRaisesRegex(ValueError, "NONCONTIGUOUS_SOURCE"):
            self.runbook(names=("p0", "p1", "p0"))
        plan = sheet(("p0", "p1"))
        with self.assertRaises(ValueError):
            self.runbook(rows=plan, approved=plan)
        with self.assertRaises(ValueError):
            self.runbook(approved=plan[::-1])
        book = self.runbook(rows=plan)
        vars(plan[1].plan).update(query="other", publisher="p0")
        for method in (copy, deepcopy, pickle.dumps):
            with self.assertRaises(TypeError):
                method(book)
        for wrong in ((False,), (1,), (0, 1), [0]):
            with self.assertRaisesRegex(ValueError, "PUBLISHER_ORDER"):
                book.begin(wrong)
        self.complete(book, 0)
        with self.assertRaisesRegex(ValueError, "PUBLISHER_ORDER"):
            book.begin((0,))
        with self.assertRaisesRegex(ValueError, "PUBLISHER_UNFINISHED"):
            book.finish()
        self.complete(book, 1)
        self.assertEqual(book.finish()[0]["status"], "complete")
        with self.assertRaisesRegex(ValueError, "PUBLISHER_CLOSED"):
            book.finish()

    def test_delay_before_first_action_is_charged_and_no_source_can_restart(self):
        b = self.runbook()
        b.begin((0,))
        self.now = 310
        self.assertEqual(b.scan(0, search_view=focus(0), observe=self.fail), "SOURCE_TIMEOUT")
        self.assertEqual(b.finish_source()["seconds"], 300)
        self.now = 320
        self.complete(b, 1)
        info, result = b.finish()
        self.assertEqual(info["seconds"], 320)
        self.assertEqual(result.checkpoint()[1]["source_ranges"], ((0, 0), (0, 1)))
        self.assertEqual(b.positions_for(0)["status"], "SOURCE_TIMEOUT")
        self.assertEqual(b.positions_for(1)["groups"], ((0,),))

    def test_expiration_with_lost_focus_or_active_ticket_halts_other_sources(self):
        for cause in ("focus", "ticket", "empty"):
            self.now = 10
            b = self.runbook()
            if cause == "ticket":
                self.start(b, 0)
                self.select(b, 0)
                self.inspect(b, 0)
                self.assertIsNotNone(b.take(ax=True))
                self.now = 310
            else:
                b.begin((0,))
                def bad():
                    view, rows = screen(0)
                    if cause == "focus":
                        self.now = 310
                        return replace(view, frontmost=False), rows
                    def empty():
                        self.now = 310
                        yield from ()
                    return view, empty()
                b.scan(0, search_view=focus(0), observe=bad)
            self.assertTrue(b.finish_source()["foreground_halted"])
            with self.assertRaises(ValueError):
                b.begin((1,))
            self.assertIsNone(b.finish()[1])

    def test_cutoff_on_returned_unchecked_row_is_not_a_pure_source_timeout(self):
        links = tuple((f"https://apple.news/a{i}", f"t{i}") for i in range(2))
        table = CardTable(batch_ref="batch", state_ref="s", publishers=(("P0","p0"), ("P1","p1")),
                          links=links, share_actions=("x",), save_actions=("y",))

        for route in ("initial", "fresh"):
            for fields in (False, True):
                for end in ("before", "row", "after"):
                    with self.subTest(route=route, fields=fields, end=end):
                        self.now = 10
                        b = self.runbook()
                        self.complete(b, 0)
                        b.begin((1,))
                        visits = []

                        def cards():
                            for index in (1, 0):
                                visits.append(index)
                                if index == 0:
                                    self.now = 310 if end == "row" else 309
                                if fields:
                                    yield AXNode(str(index), False, ("x", "y"), links[index][0],
                                                 "P"+str(index), "h"+str(index))
                                else:
                                    yield item(index, version_ref="v" if index else "w")
                            visits.append("end")
                            if end == "after":
                                self.now = 310

                        def observe():
                            view = screen(1, ref="old-1" if route == "initial" else "new-1")[0]
                            if not fields:
                                return view, cards()
                            slots = (Element("1", edition=("p1", "h1", "t1", "v")),
                                     Element("0", edition=("p0", "h0", "t0", "w")))
                            pin = ScreenPin("batch", "s", "cap", "w", "tab", "p1", "q",
                                            view.screen_ref, 2, slots)
                            return view, AXCards(view, cards(), approved=pin, table=table)

                        status = b.scan(1, search_view=focus(1), observe=observe if route == "initial"
                                        else lambda: screen(1, ref="old-1"))
                        if status == "scanned":
                            self.select(b, 1)
                            info = self.inspect(b, 1, observe=observe if route == "fresh"
                                                else lambda: screen(1))
                            if info["status"] == "inspected":
                                self.read(b, 1)
                        source = b.finish_source()
                        final, result = b.finish()
                        self.assertEqual(source["foreground_halted"], end == "row")
                        if end == "row":
                            self.assertEqual(visits, [1, 0])
                            self.assertIsNone(result)
                            self.assertTrue(final["foreground_halted"])
                        else:
                            self.assertEqual(visits, [1, 0, "end"])
                            self.assertEqual(result.checkpoint()[0][0].reason, "DOCUMENT_CONFLICT")
                            self.assertEqual(b.positions_for(0)["conflicts"], (0,))

    def test_timed_out_source_never_supplies_prefix_or_releases_receipt_number(self):
        for reused in (True, False):
            self.now = 10
            b = self.runbook()
            self.start(b, 0)
            self.select(b, 0)
            self.inspect(b, 0)
            self.read(b, 0)
            self.now = 310
            self.assertEqual(b.finish_source()["status"], "SOURCE_TIMEOUT")
            self.start(b, 1)
            self.select(b, 1)
            self.inspect(b, 1)
            self.read(b, 1, ref="record-0" if reused else None)
            b.finish_source()
            report, result = b.finish()
            if reused:
                self.assertIsNone(result)
                self.assertTrue(report["foreground_halted"])
            else:
                rows, summary = result.checkpoint()
                self.assertEqual(summary["source_ranges"], ((0, 1), (1, 2)))
                self.assertEqual((rows[0].state, rows[0].reason, rows[0].record_ref),
                                 ("gap", "SOURCE_TIMEOUT", None))
                self.assertEqual(rows[1].record_ref, "record-1")
                self.assertEqual(b.positions_for(0)["groups"], ())

    def test_late_unchosen_card_withdraws_source_and_editorial_permission(self):
        for phase in ("initial", "new", "ticket"):
            b = self.runbook()
            self.complete(b, 0)
            with self.assertRaisesRegex(ValueError, "PUBLISHER_UNFINISHED"):
                b.positions_for(0)
            self.assertFalse(hasattr(b, "editorial_work"))
            tail = (item(0, version_ref=None),)
            self.start(b, 1, tails=tail if phase == "initial" else ())
            self.select(b, 1)
            self.inspect(b, 1, observe=lambda: screen(1, *(tail if phase == "new" else ())))
            self.read(b, 1, tail=tail if phase == "ticket" else ())
            b.finish_source()
            info, result = b.finish()
            rows, report = result.checkpoint()
            self.assertNotIn("record-", json.dumps((info, report)))
            self.assertEqual(b.positions_for(0)["conflicts"], (0,))
            self.assertEqual(b.positions_for(1)["groups"], ((0,),))
            self.assertEqual((rows[0].reason, rows[0].record_ref), ("DOCUMENT_CONFLICT", None))
            self.assertEqual(rows[1].record_ref, "record-1")
            self.assertEqual(report["read_groups"], 1)
            with self.assertRaisesRegex(ValueError, "EDITORIAL_RECEIPT"):
                self.work(result, material(0))
            self.assertEqual(len(self.work(result, material(1)).tasks), 3)
            with self.assertRaisesRegex(ValueError, "EDITORIAL_RECEIPT"):
                self.work(result, replace(material(1), position=0))

    def work(self, result, row):
        return result.editorial_work([row], approved=[replace(row)],
                                     originals={row.source.key: RAW}, as_of=T[3])

    def test_expired_decisions_and_identity_failures_are_not_pure_waits(self):
        for stage in ("select", "approve", "bindings"):
            for behavior in ("throw", "none", "number", "empty", "foreign", "repeated", "late"):
                with self.subTest(stage=stage, behavior=behavior):
                    self.now = 10
                    b = self.runbook(("p0", "p1", "p2"))
                    self.complete(b, 0)
                    self.start(b, 1)

                    def selected(groups):
                        return [(groups[0], task(ITEMS[1], screen_ref=None))]

                    def callback(positions):
                        self.now = 310
                        if behavior == "throw":
                            raise RuntimeError("private-marker")
                        if behavior in ("none", "number", "empty"):
                            return {"none": None, "number": 2, "empty": []}[behavior]
                        t = ITEMS[0] if behavior == "foreign" else ITEMS[1]
                        values = ([task(t)] if stage == "bindings"
                                  else [(positions[0], task(t, screen_ref=None))])
                        return values * (2 if behavior == "repeated" else 1)

                    if stage == "bindings":
                        self.select(b, 1)
                        info = self.inspect(b, 1, bindings=callback)
                    else:
                        info = b.sequence(verified=frozenset({tuple(item(1).values())}),
                                          select=callback if stage == "select" else selected,
                                          approve=callback if stage == "approve" else selected)
                    pure = behavior == "late" or (behavior == "empty" and stage == "bindings")
                    self.assertEqual(info["status"], "SOURCE_TIMEOUT")
                    source = b.finish_source()
                    self.assertNotIn("private", json.dumps(source))
                    self.assertEqual(source["foreground_halted"], not pure)
                    self.assertEqual(source["response_error"] is None, pure)
                    if pure:
                        self.complete(b, 2)
                        _, result = b.finish()
                        self.assertEqual(result.checkpoint()[1]["read_groups"], 2)
                    else:
                        with self.assertRaisesRegex(ValueError, "PUBLISHER_ORDER"):
                            b.begin((2,))
                        self.assertIsNone(b.finish()[1])

    def test_disordered_or_already_occupied_choices_cannot_age_into_a_valid_wait(self):
        for cause in ("reverse", "repeat", "approve"):
            for late in ("select", "approve", "neither"):
                with self.subTest(cause=cause, late=late):
                    self.now = 10
                    b = self.runbook(("p0", "p1", "p2"))
                    self.complete(b, 0)
                    other = replace(ITEMS[1], origin="other", title="extra", target_ref="t-extra")
                    self.start(b, 1, tails=(item(1, title=other.title, target_ref=other.target_ref),))
                    calls = []
                    proofs = frozenset((r.publisher, r.title, r.target_ref, r.version_ref)
                                       for r in (ITEMS[1], other))

                    def answer(groups, stage):
                        calls.append(stage)
                        if late == stage:
                            self.now = 310
                        row = replace(ITEMS[1], origin="0") if cause == "repeat" else ITEMS[1]
                        table = [(g, task(r, screen_ref=None)) for g, r in zip(groups, (row, other))]
                        return table[::-1] if cause == ("reverse" if stage == "select" else "approve") else table

                    info = b.sequence(verified=proofs, select=lambda g: answer(g, "select"),
                                      approve=lambda g: answer(g, "approve"))
                    # An otherwise valid late selection never asks for an approval.
                    pure = cause == "approve" and late == "select"
                    self.assertEqual(info["foreground_halted"], not pure)
                    if cause != "approve":
                        self.assertEqual(calls, ["select"])
                    if late in calls:
                        self.assertEqual(info["status"], "SOURCE_TIMEOUT")
                        self.assertEqual(info["response_error"] is None, pure)
                    b.finish_source()
                    if pure:
                        self.complete(b, 2)
                        self.assertIsNotNone(b.finish()[1])
                    else:
                        self.assertIsNone(b.finish()[1])

    def test_rejected_inner_packets_stay_rejected_after_deadline(self):
        for cause in ("empty", "type", "order"):
            self.now = 10
            b = self.runbook(("p0", "p1", "p1", "p2"))
            self.complete(b, 0)
            b.begin((1, 2))
            if cause == "order":
                with self.assertRaisesRegex(ValueError, "HEADLINE_ORDER"):
                    b.scan(2, search_view=focus(1), observe=self.fail)
            else:
                for i in (1, 2):
                    b.scan(i, search_view=focus(1), observe=lambda: screen(1, ref=f"old-{i}"))
                proofs = set() if cause == "type" else frozenset({("p1", "h1", "t1", "")})
                with self.assertRaisesRegex(ValueError, "HEADLINE_PROOFS"):
                    b.sequence(verified=proofs, select=self.fail, approve=self.fail)
            expected = "HEADLINE_ORDER" if cause == "order" else "REJECTED"
            self.assertEqual(b.progress()["status"], expected)
            self.now = 310
            self.assertEqual(b.finish_source()["status"], expected)
            with self.assertRaises(ValueError):
                b.begin((3,))
            self.assertIsNone(b.finish()[1])

    def test_early_outer_check_can_be_corrected_without_another_clock(self):
        b = self.runbook()
        b.begin((0,))
        with self.assertRaisesRegex(ValueError, "PUBLISHER_SCREEN"):
            b.scan(1, search_view=focus(1), observe=self.fail)
        b.scan(0, search_view=focus(0), observe=lambda: screen(0, ref="old-0"))
        self.select(b, 0)
        with self.assertRaisesRegex(ValueError, "SEQUENCE_UNFINISHED"):
            b.finish_source()
        self.inspect(b, 0)
        self.read(b, 0)
        b.finish_source()
        self.complete(b, 1)
        self.assertEqual(b.finish()[1].checkpoint()[1]["read_groups"], 2)

    def test_final_results_are_private_detached_and_not_new_tickets(self):
        b = self.runbook()
        for i in range(2):
            self.complete(b, i)
        report, result = b.finish()
        self.assertFalse(report["delivered"] or report["coverage_verified"])
        for method in (copy, deepcopy, pickle.dumps):
            with self.assertRaises(TypeError):
                method(result)
        self.assertFalse(hasattr(result, "take"))
        before = len(self.samples)
        findings, summary = result.checkpoint()
        vars(findings[1].target)["publisher"] = "forged"
        summary["by_request"].clear()
        self.assertEqual(result.checkpoint()[0][1].target.publisher, "p1")
        self.assertEqual(len(self.work(result, material(1)).tasks), 3)
        self.assertEqual(len(self.samples), before)

    def test_previous_foreign_card_blocks_new_source_before_binding(self):
        b = self.runbook()
        self.complete(b, 0, tail=(item(1, version_ref="other"),))
        self.start(b, 1)
        self.select(b, 1)
        self.assertEqual(self.inspect(b, 1, bindings=self.fail)["bound"], 0)
        b.finish_source()
        result = b.finish()[1]
        rows, report = result.checkpoint()
        self.assertEqual(rows[1].reason, "DOCUMENT_CONFLICT")
        self.assertEqual(report["read_groups"], 1)
        self.assertEqual(b.positions_for(1)["conflicts"], (0,))

    def test_global_origins_and_all_previous_screen_refs_stay_reserved(self):
        for case in ("origin", "old-0", "new-0", "share0"):
            b = self.runbook()
            self.complete(b, 0)
            self.start(b, 1)
            if case == "origin":
                status = self.select(b, 1, origin="0")
                self.assertEqual(status["status"], "DUPLICATE_ORIGIN")
            else:
                self.select(b, 1)
                status = self.inspect(b, 1, observe=lambda: screen(1, ref=case))
                self.assertEqual(status["status"], "AX_MISMATCH")
            self.assertIsNone(b.finish()[1])

    def test_no_escape_through_unstarted_sources_or_cancel(self):
        b = self.runbook()
        self.complete(b, 0)
        b.begin((1,))
        def observe():
            for reader in (b.finish, b.finish_source, b.progress, b.cancel, lambda: b.positions_for(0)):
                with self.assertRaisesRegex(ValueError, "PUBLISHER_BUSY"):
                    reader()
            return screen(1, ref="old-1")
        self.assertEqual(b.scan(1, search_view=focus(1), observe=observe), "scanned")
        self.assertEqual(b.cancel()["status"], "CANCELLED")
        self.assertIsNone(b.finish()[1])
        with self.assertRaisesRegex(ValueError, "PUBLISHER_UNFINISHED"):
            b.positions_for(0)

    def test_fault_at_any_tick_after_freeze_cannot_issue_new_work_or_export_prior_receipts(self):
        def step(book, i):
            if book.begin((i,))["status"] != "started":
                return False
            if book.scan(i, search_view=focus(i),
                         observe=lambda: screen(i, ref=f"old-{i}")) != "scanned":
                return False
            if self.select(book, i)["status"] != "sequenced":
                return False
            if self.inspect(book, i)["status"] != "inspected":
                return False
            ticket = book.take(ax=True)
            if ticket is None or not book.ready(ticket):
                return False
            opened = book.advance(ticket, observe=lambda: screen(i))
            if opened is None or not book.ready(opened):
                return False
            book.advance(opened, observe=lambda: evidence(ITEMS[i], f"record-{i}"))
            return book.finish_source()["status"] == "complete"

        b = self.runbook()
        self.assertTrue(step(b, 0) and step(b, 1))
        self.assertIsNotNone(b.finish()[1])
        samples = len(self.samples)
        for kind, code in (("bad", "INVALID_CLOCK"), ("interrupt", "INTERRUPTED")):
            for tick in range(2, samples + 1):
                with self.subTest(kind=kind, tick=tick):
                    self.samples.clear()
                    self.calls.clear()
                    self.bad = self.interrupt = None
                    b = self.runbook()
                    setattr(self, kind, tick)
                    try:
                        if step(b, 0):
                            step(b, 1)
                        info, result = b.finish()
                    except KeyboardInterrupt:
                        self.assertEqual(kind, "interrupt")
                        info, result = b.finish()
                    self.assertEqual(info["status"], code)
                    self.assertIsNone(result)
                    self.assertEqual(len(self.samples), tick)
                    self.assertEqual(len(self.calls), self.samples[-1])
                    with self.assertRaises(ValueError):
                        b.positions_for(0)

    def test_no_independent_version_is_an_explicit_gap_not_a_new_query(self):
        b = self.runbook()
        self.start(b, 0)
        entry = b.sequence(verified=frozenset(), select=lambda g: self.fail(), approve=lambda g: self.fail())
        self.assertEqual(entry["status"], "NO_VERIFIED_GROUP")
        self.assertEqual(b.finish_source()["status"], "NO_VERIFIED_GROUP")
        self.complete(b, 1)
        report, result = b.finish()
        self.assertEqual(report["status"], "complete")
        self.assertEqual(result.checkpoint()[1]["source_ranges"], ((0, 0), (0, 1)))
        self.assertEqual(b.positions_for(0)["groups"], ())

    def test_global_deadline_when_idle_between_sources_or_waiting_for_reconciliation(self):
        for completed in (1, 2):
            self.now = 10
            b = self.runbook()
            for i in range(completed):
                self.complete(b, i)
            self.now = 3600
            if completed == 1:
                self.assertEqual(b.begin((1,))["status"], "BATCH_TIMEOUT")
            report, result = b.finish()
            self.assertEqual(report["status"], "BATCH_TIMEOUT")
            self.assertIsNone(result)
            with self.assertRaises(ValueError):
                b.positions_for(0)
