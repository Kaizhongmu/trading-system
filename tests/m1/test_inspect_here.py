"""One approved physical surface, fresh observations throughout. No news, GUI or I/O."""
from dataclasses import replace
import json
from unittest import TestCase

from trading_system.headlines import HeadlineReview
from trading_system.publisher_review import PublisherReview
from trading_system.held_screen import HeldScreen, ScreenHold
from trading_system.screen_plan import ScreenRequest

if __package__:
    from .test_ax_cards import A, PIN, inputs
    from .test_headline_handoff import INTENT, choose, authorize
    from .test_headlines import FIRST, SECOND, SEARCH, VIEW, NEXT, CARD, PROOF
    from .test_query_reuse import request
    from .test_search_batch import evidence
else:
    from test_ax_cards import A, PIN, inputs
    from test_headline_handoff import INTENT, choose, authorize
    from test_headlines import FIRST, SECOND, SEARCH, VIEW, NEXT, CARD, PROOF
    from test_query_reuse import request
    from test_search_batch import evidence


PINNED = ScreenHold("batch", FIRST.origin, FIRST.state_ref, "mode", "session", VIEW.screen_ref, True)
LIVE = request(INTENT.origin, title=INTENT.title, target_ref=INTENT.target_ref,
               version_ref=INTENT.version_ref)
BOUND = replace(INTENT, screen_ref=VIEW.screen_ref)
ROW = ScreenRequest(FIRST, "batch", "search")


def same(**delta):
    return replace(PINNED, **delta)


def screen(*, hold=None, view=None, rows=None, capture=None):
    view = replace(VIEW) if view is None else view
    if capture is not None:
        raw = PIN._replace(capture_ref=capture, total=1, elements=PIN.elements[:1])
        rows = inputs(view, (A,), raw)
    return HeldScreen(view, [CARD.copy()] if rows is None else rows, same() if hold is None else hold)


class Here(TestCase):
    def setUp(self):
        self.now, self.calls, self.samples = 10, [], 0
        self.bad = self.break_at = None

    def clock(self):
        self.samples += 1
        if self.samples == self.break_at:
            raise KeyboardInterrupt
        return True if self.samples == self.bad else self.now

    def packet(self, *rows):
        rows = rows or (ROW,)
        return HeadlineReview.from_requests(
            rows, approved=[replace(r) for r in rows], batch_ref="batch", draft=True,
            untouched=True, no_retries=True, source_started={"p": 1}, batch_started=0,
            batch_seconds=3600, source_seconds=300, retries=1, clock=self.clock)

    def begin(self, *rows, initial=None, approve=authorize):
        packet = self.packet(*rows)
        initial = screen() if initial is None else initial
        self.assertEqual(packet.scan(0, search_view=replace(SEARCH), observe=lambda: initial), "scanned")
        status, series = packet.sequence(verified=PROOF, select=choose, approve=approve)
        self.assertEqual(status["status"], "sequenced")
        return packet, series

    def inspect(self, series, **changes):
        def before():
            self.calls.append("before")
            return replace(VIEW), same()
        def observe():
            self.calls.append("screen")
            return screen()
        def bindings(ids):
            self.calls.append(("bind", ids))
            return [replace(BOUND)]
        return series.inspect_here((0,), **(dict(before=before, observe=observe, bindings=bindings,
                                                approved_hold=same(), reuse_first=True) | changes))

    def stopped(self, series):
        with self.assertRaises(ValueError):
            series.inspect((0,), search=lambda: SEARCH, observe=self.fail, bindings=self.fail)
        summary, batch = series.finish()
        self.assertIsNone(batch)
        self.assertTrue(summary["foreground_halted"])
        self.assertFalse(summary["delivered"] or summary["coverage_verified"])
        for value in (INTENT.title, "session", "mode", VIEW.screen_ref):
            self.assertNotIn(value, json.dumps(summary))

    def test_shared_single_screen_keeps_all_observations_and_final_ticket_recheck(self):
        packet, series = self.begin(replace(ROW, shared_ref="intent"),
                                    replace(ROW, plan=SECOND, shared_ref="intent"),
                                    initial=screen(capture="original"))
        result = self.inspect(series, observe=lambda: screen(capture="after"))
        self.assertEqual(result["status"], "inspected")
        self.assertTrue(result["offered"] and result["in_place"])
        self.assertEqual((result["search_seconds"], result["before_seconds"]), (None, 0))
        self.assertEqual(self.calls, ["before", ("bind", (0,))])
        step = series.take(ax=True)
        self.assertEqual(step.stage, "recheck")
        view = screen(capture="recheck")
        opened = series.advance(step, observe=lambda: (view.view, view.cards))
        self.assertEqual(opened.stage, "open")
        self.assertTrue(series.ready(opened))
        series.advance(opened, observe=lambda: evidence(LIVE, "receipt"))
        with self.assertRaises(ValueError):
            packet.positions_for(0)
        report, batch = series.finish()
        self.assertEqual(report["status"], "complete")
        self.assertEqual(batch.checkpoint()[0][0].record_ref, "receipt")
        self.assertEqual(packet.positions_for(0), packet.positions_for(1))

    def test_cannot_create_hold_by_supplying_a_current_header_at_approval(self):
        _, series = self.begin(initial=(VIEW, [CARD]))
        self.assertEqual(self.inspect(series)["status"], "AX_MISMATCH")
        self.assertEqual(self.calls, [])
        self.stopped(series)

    def test_off_route_scrolling_rescanning_or_other_planned_screen_is_not_continuous(self):
        for scope in ((ROW, replace(ROW, plan=SECOND)),
                      (ROW, replace(ROW, plan=SECOND, after=FIRST.origin, action="scroll")),
                      (replace(ROW, action="rescan"),)):
            packet = self.packet(*scope)
            result = packet.scan(0, search_view=replace(SEARCH), observe=screen)
            self.assertEqual(result, "AX_MISMATCH")
            self.assertTrue(packet.finish()["foreground_halted"])

    def test_no_implicit_reuse_in_ordinary_search_or_after_declining_the_hold(self):
        for result in ((VIEW, [CARD]), screen(), (NEXT, [CARD])):
            _, series = self.begin()
            report = series.inspect((0,), search=lambda: replace(SEARCH), observe=lambda: result,
                                    bindings=lambda ids: [replace(BOUND, screen_ref=NEXT.screen_ref)])
            if type(result) is tuple and result[0] is NEXT:
                self.assertEqual(report["status"], "inspected")
                with self.assertRaises(ValueError):
                    self.inspect(series)
            else:
                self.assertEqual(report["status"], "AX_MISMATCH")
                self.stopped(series)

    def test_fresh_results_and_exact_approval_are_required_before_reading_cards(self):
        for stage in ("approve", "before", "observe"):
            for key in vars(PINNED):
                with self.subTest(stage=stage, key=key):
                    self.setUp()
                    _, series = self.begin()
                    bad = same(**{key: False if key == "continuous" else "different"})
                    def never():
                        self.calls.append("row")
                        yield CARD
                    kwargs = {"approve": dict(approved_hold=bad),
                              "before": dict(before=lambda: (replace(VIEW), bad)),
                              "observe": dict(observe=lambda: screen(hold=bad, rows=never()))}
                    report = self.inspect(series, **kwargs[stage])
                    self.assertEqual(report["status"], "AX_MISMATCH")
                    self.assertEqual(self.calls, ["before"] if stage == "observe" else [])
                    self.stopped(series)

    def test_new_receipt_numbers_do_not_renew_a_view_or_a_capture(self):
        for kind in ("previous", "already", "pre-view", "claim", "initial", "approval", "pre-pin"):
            self.setUp()
            original = screen(capture="unchanged")
            _, series = self.begin(initial=original)
            approval, before, observed = same(), (replace(VIEW), same()), screen(capture="second")
            if kind == "previous":
                before = original.view, same()
            elif kind == "already":
                observed = screen(view=original.view)
            elif kind == "pre-view":
                observed = screen(view=before[0])
            elif kind == "claim":
                observed = screen(capture="unchanged")
            elif kind == "initial":
                approval = original.hold
            elif kind == "approval":
                before = before[0], approval
            else:
                observed = screen(hold=before[1])
            result = self.inspect(series, approved_hold=approval, before=lambda: before,
                                  observe=lambda: observed, bindings=self.fail)
            self.assertEqual(result["status"], "AX_MISMATCH")
            if kind == "claim":
                self.assertEqual(observed.cards.summary()["reason"], "AX_CAPTURE_USED")
                self.assertEqual(observed.cards.summary()["checked"], 0)
            self.stopped(series)

    def test_retry_does_not_reopen_the_first_search_exemption(self):
        _, series = self.begin()
        self.assertTrue(self.inspect(series)["offered"])
        step = series.take(ax=True)
        self.assertEqual(step.stage, "recheck")
        series.fail(step, "TRANSIENT", observe=lambda: replace(VIEW))
        retry = series.take(ax=True)
        self.assertEqual((retry.stage, retry.attempt), ("query", 2))
        with self.assertRaises(ValueError):
            self.inspect(series)

    def test_moved_focus_screen_or_query_at_expiration_is_not_pure_wait(self):
        for stage in ("before", "observe"):
            for changed in (None, dict(frontmost=False), dict(tab_ref="other"), dict(query="other"),
                            dict(screen_ref="different"), dict(query_focused=True), dict(surface="card")):
                self.setUp()
                _, series = self.begin()
                def at_edge():
                    self.now = 301
                    value = screen(view=replace(VIEW, **(changed or {})), rows=never())
                    return (value.view, value.hold) if stage == "before" else value
                def never():
                    self.calls.append("row")
                    yield CARD
                info = self.inspect(series, **{stage: at_edge})
                self.assertEqual(info["status"], "SOURCE_TIMEOUT")
                self.assertEqual(info["foreground_halted"], bool(changed))
                self.assertNotIn("row", self.calls)
                self.assertIsNone(series.finish()[1])

    def test_late_rows_and_unconfirmed_bindings_cannot_open_a_card(self):
        for gap in ("changed", "missing", "refused", "misbound"):
            self.setUp()
            _, series = self.begin()
            chosen = [dict(CARD, version_ref="other")] if gap == "missing" else [CARD]
            if gap == "changed":
                chosen.append(dict(CARD, version_ref=None))
            if gap == "misbound":
                info = self.inspect(series, bindings=lambda ids: [replace(BOUND, screen_ref="new")])
                self.assertEqual(info["status"], "BINDING_REQUIRED")
                self.assertIsNone(series.finish()[1])
                continue
            def bindings(ids):
                self.calls.append("bind")
                return []
            info = self.inspect(series, observe=lambda: screen(rows=chosen), bindings=bindings)
            self.assertFalse(info["offered"])
            self.assertEqual(info["bound"], 0)
            self.assertEqual("bind" in self.calls, gap == "refused")
            self.assertIsNone(series.take(ax=True))
            self.assertEqual(series.finish()[0]["status"], "complete")

    def test_returned_invalid_sources_at_cutoff_halt_before_consuming_any_card(self):
        for held in (False, True):
            for raw in (False, True):
                for cards in (None, [], (), {}, b"", 1, False, range(0)):
                    with self.subTest(held=held, raw=raw, kind=type(cards)):
                        self.setUp()
                        p = self.packet()
                        view = replace(VIEW)
                        nodes = inputs(view, cards) if raw else cards

                        # None must stay absent, not trigger screen()'s normal default.
                        def initial():
                            self.now = 301
                            return HeldScreen(view, nodes, same()) if held else (view, nodes)

                        self.assertEqual(p.scan(0, search_view=replace(SEARCH), observe=initial),
                                         "SOURCE_TIMEOUT")
                        self.assertTrue(p.finish()["foreground_halted"])
                        if raw:
                            self.assertEqual(nodes.summary()["reason"], "AX_COUNT")
                            self.assertEqual(nodes.summary()["checked"], 0)
                        self.setUp()
                        _, series = self.begin()
                        current = replace(VIEW)
                        invalid = inputs(current, cards) if raw else cards

                        def again():
                            self.now = 301
                            return HeldScreen(current, invalid, same())

                        info = self.inspect(series, observe=again)
                        self.assertEqual(info["status"], "SOURCE_TIMEOUT")
                        self.stopped(series)

    def test_known_oversized_or_short_node_sequence_at_cutoff_is_a_failed_header(self):
        for held in (False, True):
            for container in (list, tuple):
                for size in (1, 3):
                    self.setUp()
                    raw = container([A] * size)
                    packet, view = self.packet(), replace(VIEW)
                    cards = inputs(view, raw)

                    def initial():
                        self.now = 301
                        return HeldScreen(view, cards, same()) if held else (view, cards)

                    self.assertEqual(packet.scan(0, search_view=replace(SEARCH), observe=initial),
                                     "SOURCE_TIMEOUT")
                    self.assertTrue(packet.finish()["foreground_halted"])
                    self.assertEqual(cards.summary()["position"], min(size, PIN.total))
                    self.assertEqual(cards.summary()["checked"], 0)
                    self.setUp()
                    _, series = self.begin()
                    fresh = replace(VIEW if held else NEXT)
                    nodes = inputs(fresh, raw, PIN._replace(screen_ref=fresh.screen_ref))

                    def result():
                        self.now = 301
                        return HeldScreen(fresh, nodes, same()) if held else (fresh, nodes)

                    status = (self.inspect(series, observe=result) if held else series.inspect(
                        (0,), search=lambda: replace(SEARCH), observe=result, bindings=self.fail))
                    self.assertEqual(status["status"], "SOURCE_TIMEOUT")
                    self.assertEqual(nodes.summary()["reason"], "AX_COUNT")
                    self.assertEqual(nodes.summary()["checked"], 0)
                    self.stopped(series)

    def test_checking_known_empty_input_never_probes_a_custom_provider_at_deadline(self):
        calls = []

        class Untouched(list):
            def __len__(self):
                calls.append("length")
                raise AssertionError

            def __iter__(self):
                calls.append("iter")
                raise AssertionError

            def __bool__(self):
                calls.append("truth")
                raise AssertionError

        for raw in (False, True):
            self.setUp()
            _, series = self.begin()

            def observe():
                self.now = 301
                current = replace(VIEW)
                nodes = inputs(current, Untouched()) if raw else Untouched()
                return HeldScreen(current, nodes, same())

            report = self.inspect(series, observe=observe)
            self.assertEqual(report["status"], "SOURCE_TIMEOUT")
            self.assertFalse(report["foreground_halted"])
        self.assertFalse(calls)

    def test_already_allocated_control_objects_cannot_restart_in_an_observation(self):
        for independent in (False, True):
            self.setUp()
            args = dict(batch_ref="batch", batch_started=0, batch_seconds=3600, source_seconds=300,
                        retries=1, clock=self.clock)
            if independent:
                options = dict(requests=[ROW], approved=[replace(ROW)], draft=True, untouched=True,
                               no_retries=True, independent=True, unstarted=True, **args)
                packet = PublisherReview(**options)
                packet.begin((0,))
            else:
                packet = self.packet()
                options = dict(plans=(FIRST,), approved=(FIRST,), source_started={"p": 1}, **args)

            def attempt():
                with self.assertRaisesRegex(ValueError, "INITIALIZED"):
                    packet.__init__(**options)
                return screen()

            self.assertEqual(packet.scan(0, search_view=replace(SEARCH), observe=attempt), "scanned")
            if independent:
                packet.cancel()
            else:
                packet.finish()
            attempt()

    def test_total_loss_of_clock_or_interruption_never_releases_positions(self):
        def run(reason=None, i=None):
            self.setUp()
            packet, series = self.begin()
            self.samples = 0
            self.bad = i if reason == "INVALID_CLOCK" else None
            self.break_at = i if reason == "INTERRUPTED" else None
            try:
                info = self.inspect(series)
            except KeyboardInterrupt:
                self.assertEqual(reason, "INTERRUPTED")
            if reason is None:
                self.assertTrue(info["offered"])
                return self.samples
            report, batch = series.finish()
            self.assertEqual((report["status"], self.samples, batch), (reason, i, None))
            self.assertTrue(report["foreground_halted"])
            with self.assertRaises(ValueError):
                packet.positions_for(0)
        for i in range(1, run() + 1):
            for reason in ("INVALID_CLOCK", "INTERRUPTED"):
                with self.subTest(point=i, reason=reason):
                    run(reason, i)
