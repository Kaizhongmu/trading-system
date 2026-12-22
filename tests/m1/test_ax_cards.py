"""One live guarded path for raw cards. No app, site, article, account or schedule."""
from dataclasses import replace
import gc
import json
import pickle
import unittest
from weakref import ref

from trading_system.ax_cards import AXCards, ScreenPin, Element
from trading_system.ax_fields import AXNode, CardTable, Span
from trading_system.core import digest
from trading_system.headlines import HeadlineReview
from trading_system.search_batch import SearchBatch, Receipt
from trading_system.triage import Target

if __package__:
    from .test_headline_handoff import INTENT, FRESH, choose, authorize
    from .test_headlines import SEARCH, VIEW, NEXT, FIRST, SECOND, CARD, PROOF
    from .test_search_batch import task, evidence
    from .test_query_reuse import request
else:
    from test_headline_handoff import INTENT, FRESH, choose, authorize
    from test_headlines import SEARCH, VIEW, NEXT, FIRST, SECOND, CARD, PROOF
    from test_search_batch import task, evidence
    from test_query_reuse import request


URL = "https://apple.news/a"
A = AXNode("x", False, ("post", "keep"), URL, "P", CARD["title"])
B = A._replace(element_ref="y")
EDITION = ("p", A.title, "r", "v")
E = Element("x", edition=EDITION)
PIN = ScreenPin("batch", "s", "first", "w", "tab", "p", "q", "frame", 2,
                (E, E._replace(element_ref="y")))
OPTIONS = dict(batch_ref="batch", state_ref="s", publishers=(("P", "p"), ("Z", "z")),
               share_actions=("post",), save_actions=("keep",), links=((URL, "r"),))
TABLE = CardTable(**OPTIONS)


def inputs(view=VIEW, rows=(A, B), pin=PIN, table=TABLE):
    return AXCards(view, rows, approved=pin, table=table)


class RawCardFlow(unittest.TestCase):
    def setUp(self):
        self.now = 12
        self.calls = []
        self.options = dict(source_started={"p": 10}, batch_ref="batch", batch_started=0,
                            source_seconds=300, batch_seconds=3600, retries=1, clock=lambda: self.now)

    def packet(self, two=False, **changes):
        plans = (FIRST, SECOND) if two else (FIRST,)
        return HeadlineReview(plans, approved=plans, **(self.options | changes))

    def scan(self, cards, *, view=VIEW, packet=None, two=False):
        p = packet or self.packet(two)
        status = p.scan(0, search_view=SEARCH, observe=lambda: (view, cards))
        return status, p

    def stopped(self, cards, *, reason=None, position=None, **options):
        status, packet = self.scan(cards, **options)
        self.assertEqual(status, "AX_MISMATCH")
        report = packet.finish(verified=PROOF)
        self.assertTrue(report["foreground_halted"])
        self.assertFalse(report["groups"] or report["conflicts"])
        counts = cards.summary()
        self.assertEqual((counts["position"], counts["reason"]), (position, reason))
        self.assertFalse(counts["coverage_verified"] or counts["delivered"])
        for marker in (URL, A.title, "batch", "post", "keep", "frame"):
            self.assertNotIn(marker, json.dumps(counts))

    def never(self):
        self.calls.append("iterated")
        yield A

    def test_batch_and_surface_checks_precede_the_first_node_including_same_value_other_view(self):
        for key, value in (("batch_ref", "z"), ("state_ref", "z"), ("capture_ref", " "),
                           ("window_ref", "z"), ("tab_ref", "z"), ("publisher", "z"),
                           ("query", "z"), ("screen_ref", "z"), ("total", True), ("total", 3),
                           ("elements", list(PIN.elements))):
            with self.subTest(key=key):
                self.stopped(inputs(rows=self.never(), pin=PIN._replace(**{key: value})),
                             reason="AX_SCOPE")
        for change in (dict(batch_ref="z"), dict(state_ref="z")):
            self.stopped(inputs(rows=self.never(), table=CardTable(**(OPTIONS | change))),
                         reason="AX_SCOPE")
        self.stopped(inputs(rows=self.never()), reason="AX_SCOPE", view=replace(VIEW))
        self.stopped(inputs(rows=self.never()), reason="AX_SCOPE", packet=self.packet(batch_ref=None))
        self.assertEqual(self.calls, [])

    def test_every_slot_must_be_present_in_order_even_when_the_first_card_matches(self):
        for rows, issue, i in (((B, A), "AX_ORDER", 0), ((A, A), "AX_ORDER", 1),
                               ((), "AX_COUNT", 0), ((A,), "AX_COUNT", 1), ((A, B, A), "AX_COUNT", 2),
                               ((A, B._replace(url=None)), "AX_LINK", 1),
                               ((A, B._replace(actions=("post",))), "AX_ACTIONS", 1),
                               ((A, B._replace(title="alt")), "AX_EDITION", 1),
                               ((A, B._replace(publisher="unknown")), "AX_PUBLISHER", 1)):
            with self.subTest(issue=issue):
                self.stopped(inputs(rows=rows), reason=issue, position=i)
        self.stopped(inputs(rows=(A, A), pin=PIN._replace(elements=(E, E))),
                     reason="AX_ORDER", position=1)
        for bad in ((EDITION[:3] + (URL,)), ("p", A.title, "r", "r"),
                    ("p", A.title, "r", " "), ("p", A.title, "v"), list(EDITION)):
            pin = PIN._replace(elements=(E._replace(edition=bad), PIN.elements[1]))
            self.stopped(inputs(pin=pin), reason="AX_EDITION", position=0)

    def test_reject_unexpected_fields_in_a_screen_or_at_the_original_position(self):
        for extra in (True, False):
            def altered(obj):
                return tuple.__new__(type(obj), tuple(obj) + ("x",) if extra else obj[:-1])

            self.stopped(inputs(rows=self.never(), pin=altered(PIN)), reason="AX_SCOPE")
            self.assertFalse(self.calls)
            self.stopped(inputs(pin=PIN._replace(elements=(E, altered(PIN.elements[1])))),
                         reason="AX_ORDER", position=1)
            self.stopped(inputs(rows=(A, altered(B))), reason="AX_ORDER", position=1)

    def test_preserve_raw_positions_ambiguous_time_and_out_of_scope_collisions(self):
        title = "x, 1h, y"
        text = "P, " + title + ", 2h"
        span = Span(digest(text.encode()), (0, 1), (3, 3 + len(title)))
        row = B._replace(publisher=None, title=None, description=text)
        pin = PIN._replace(elements=(E, Element("y", span, ("p", title, "r", "v"))))
        cards = inputs(rows=(A, row), pin=pin)
        status, packet = self.scan(cards)
        self.assertEqual(status, "scanned")
        self.assertEqual(packet.finish(verified=PROOF)["conflicts"], [(0, 0), (0, 1)])
        self.assertEqual(cards.summary()["spans"], 1)
        foreign = B._replace(publisher="Z")
        pin = PIN._replace(elements=(E, Element("y", edition=("z", A.title, "r", "v"))))
        _, packet = self.scan(inputs(rows=(A, foreign), pin=pin))
        self.assertEqual(packet.finish(verified=PROOF)["conflicts"], [(0, 0)])
        no_version = inputs(pin=PIN._replace(elements=(Element("x"), Element("y"))))
        _, packet = self.scan(no_version)
        self.assertEqual(packet.finish(verified=PROOF)["groups"], [[(0, 0), (0, 1)]])
        self.assertEqual(no_version.summary()["editions"], 0)

    def test_a_fresh_view_does_not_entitle_reusing_a_capture(self):
        _, packet = self.scan(inputs(), two=True)
        second = inputs(NEXT, self.never(), PIN._replace(screen_ref=NEXT.screen_ref))
        self.assertEqual(packet.scan(1, search_view=replace(VIEW),
                                     observe=lambda: (NEXT, second)), "AX_MISMATCH")
        self.assertFalse(packet.finish(verified=PROOF)["groups"])
        self.assertEqual((second.summary()["reason"], self.calls), ("AX_CAPTURE_USED", []))
        # Handoff to a live query and then the first recheck uses the same ledger.
        _, packet = self.scan(inputs())
        new_pin = PIN._replace(screen_ref="fresh", capture_ref="new")
        new = inputs(FRESH, (A, B), new_pin)
        report, batch = packet.handoff(
            verified=PROOF, select=choose, approve=authorize, search=lambda: replace(SEARCH),
            observe=lambda: (FRESH, new), reuse_first=True,
            bindings=lambda _: [replace(INTENT, screen_ref="fresh")])
        self.assertEqual(report["status"], "prepared")
        now = replace(FRESH)
        recharge = inputs(now, self.never(), new_pin)
        self.assertIsNone(batch.advance(batch.take(ax=True), observe=lambda: (now, recharge)))
        self.assertEqual(batch.checkpoint()[0][0].reason, "AX_MISMATCH")
        self.assertFalse(self.calls)

    def test_original_deadline_applies_to_iterator_start_body_and_terminal_boundary(self):
        for when in ("iter", "body", "missing", "extra", "complete"):
            self.now = 12
            visits = []

            class Seen:
                def __iter__(inner):
                    if when == "iter":
                        self.now = 310
                    return rows()

            def rows():
                visits.append(0)
                if when == "body":
                    self.now = 310
                yield A
                if when != "missing":
                    visits.append(1)
                    yield B
                self.now = 310
                if when == "extra":
                    yield A
                self.calls.append("done")

            cards = inputs(rows=Seen())
            with self.subTest(when=when):
                status, packet = self.scan(cards)
                self.assertEqual(status, "SOURCE_TIMEOUT")
                report = packet.finish()
                self.assertFalse(report["groups"])
                self.assertEqual(report["foreground_halted"], when in ("missing", "extra"))
                if when in ("iter", "body"):
                    self.assertEqual(visits, [] if when == "iter" else [0])
                    self.assertEqual(cards.summary()["checked"], 0)

    def test_physical_sheet_rejects_bad_tail_without_touching_next_channel(self):
        original = request("a", target_ref="r", title=A.title, version_ref="v")
        a = task(original)
        b = replace(a, origin="b", target_ref="z")
        web = Target("c", "z", "web", "s", "w")
        for valid in (True, False):
            batch = SearchBatch.from_sheet(
                (a, b, web), approved=(a, b, web), ax_window_ref="w", ax_tab_ref="tab",
                **(self.options | {"source_started": {"p": 10, "z": 11}}))
            step = batch.advance(batch.take(ax=True), observe=lambda: SEARCH)
            cards = inputs(rows=(A, B) if valid else (A,))
            opened = batch.advance(step, observe=lambda: (VIEW, cards))
            if valid:
                self.assertEqual(opened.stage, "open")
                batch.advance(opened, observe=lambda: evidence(original, "one"))
                self.assertEqual(batch.checkpoint()[0][0].record_ref, "one")
            else:
                self.assertIsNone(opened)
                self.assertEqual([r.reason for r in batch.checkpoint()[0][:2]],
                                 ["AX_MISMATCH", "AX_HALTED"])
            step = batch.take(ax=False)
            batch.advance(step, observe=lambda: Receipt("backup", "w", "s", None))
            self.assertEqual(batch.checkpoint()[0][-1].record_ref, "backup")

    def test_changed_mapping_in_a_later_table_fails_but_extra_approved_links_are_usable(self):
        for change, expected in ((dict(links=((URL, "z"),)), "AX_MAPPING"),
                                 (dict(publishers=(("P", "z"),)), "AX_MAPPING"),
                                 (dict(links=((URL, "r"), ("https://apple.news/b", "new"))), None)):
            with self.subTest(reason=expected, field=tuple(change)):
                _, packet = self.scan(inputs(), two=True)
                pin = PIN._replace(screen_ref="next", capture_ref="next",
                                   elements=(Element("x"), Element("y")))
                second = inputs(NEXT, pin=pin, table=CardTable(**(OPTIONS | change)))
                status = packet.scan(1, search_view=replace(VIEW), observe=lambda: (NEXT, second))
                report = packet.finish(verified=PROOF)
                self.assertEqual(second.summary()["reason"], expected)
                if expected:
                    self.assertEqual((status, report["groups"], report["foreground_halted"]),
                                     ("AX_MISMATCH", [], True))
                else:
                    self.assertEqual(status, "scanned")
                    self.assertEqual(report["groups"], [[(0, 0), (0, 1)], [(1, 0), (1, 1)]])

    def test_initial_binding_survives_new_search_and_ticket_issue(self):
        change = CardTable(**(OPTIONS | dict(links=((URL, "z"),))))
        for stage in ("fresh", "recheck"):
            with self.subTest(stage=stage):
                _, packet = self.scan(inputs())
                revised = PIN._replace(screen_ref="fresh", capture_ref="new")
                fresh = inputs(FRESH, pin=revised, table=change if stage == "fresh" else TABLE)
                report, batch = packet.handoff(
                    verified=PROOF, select=choose, approve=authorize, search=lambda: replace(SEARCH),
                    observe=lambda: (FRESH, fresh), reuse_first=True,
                    bindings=lambda _: [replace(INTENT, screen_ref="fresh")])
                if stage == "fresh":
                    self.assertIsNone(batch)
                    self.assertTrue(report["foreground_halted"])
                    self.assertFalse(report["groups"])
                    self.assertEqual(fresh.summary()["reason"], "AX_MAPPING")
                else:
                    view = replace(FRESH)
                    raw = inputs(view, pin=revised._replace(capture_ref="last"), table=change)
                    self.assertIsNone(batch.advance(batch.take(ax=True), observe=lambda: (view, raw)))
                    self.assertEqual(batch.checkpoint()[0][0].reason, "AX_MISMATCH")
                    self.assertEqual(raw.summary()["reason"], "AX_MAPPING")

    def test_cannot_reset_an_input_before_during_or_after_a_scan(self):
        def reset():
            with self.assertRaisesRegex(ValueError, "AX_CAPTURE_USED"):
                stream.__init__(NEXT, (A, B), approved=PIN, table=TABLE)

        def rows():
            yield A
            reset()
            yield B

        stream = inputs(rows=rows())
        reset()
        start, packet = self.scan(stream)
        self.assertEqual(start, "scanned")
        self.assertEqual(packet.finish(verified=PROOF)["groups"], [[(0, 0), (0, 1)]])
        reset()
        # An explicitly short tuple fails its header before any node is touched.
        stream = inputs(rows=(B,))
        self.stopped(stream, reason="AX_COUNT", position=1)
        self.assertEqual(stream.summary()["checked"], 0)
        reset()
        stream = inputs(rows=iter((B,)))
        self.stopped(stream, reason="AX_ORDER", position=0)
        reset()

    def test_fault_diagnostics_never_interpolate_provider_text(self):
        from trading_system.ax_cards import _fault
        for error in (ValueError("private-marker"), ValueError("AX_LINK", "private-marker"),
                      ValueError({"AX_LINK": "private-marker"}), ValueError()):
            self.assertEqual(_fault(error), "AX_FIELDS")
        self.assertEqual(_fault(ValueError("AX_LINK")), "AX_LINK")

    def test_header_already_returned_at_deadline_is_checked_without_starting_nodes(self):
        class Stream:
            def __iter__(inner):
                self.calls.append("iter")
                return iter(())

        for mode in ("scan", "discovery", "card", "recheck"):
            for fault in ("batch", "scope", "window", "tab", "screen", "count", "view", "used",
                          "recapture", "none"):
                if fault == "recapture" and mode not in ("scan", "recheck"):
                    continue
                with self.subTest(mode=mode, fault=fault):
                    self.now = 12
                    v = replace(NEXT if mode == "scan" else VIEW)
                    pin = PIN._replace(screen_ref=v.screen_ref, capture_ref="new")
                    changes = {"batch": dict(batch_ref="other"), "scope": dict(state_ref="x"),
                               "window": dict(window_ref="x"), "tab": dict(tab_ref="x"),
                               "screen": dict(screen_ref="x"), "count": dict(total=3),
                               "recapture": dict(capture_ref=PIN.capture_ref)}
                    cards = inputs(replace(v) if fault == "view" else v, Stream(),
                                   pin._replace(**changes.get(fault, {})))
                    if fault == "used":
                        cards = inputs()
                        self.assertEqual(self.scan(cards)[1].finish()["status"], "review")

                    def observe():
                        self.now = 310
                        return v, cards

                    if mode == "scan":
                        _, packet = self.scan(inputs(), two=True)
                        status = packet.scan(1, search_view=replace(VIEW), observe=observe)
                        self.assertEqual(status, "SOURCE_TIMEOUT")
                        report = packet.finish()
                        self.assertEqual(report["foreground_halted"], fault != "none")
                        self.assertFalse(report["groups"])
                    else:
                        a = replace(INTENT, screen_ref="frame")
                        b = replace(a, origin="b", publisher="z", target_ref="z", screen_ref="other")
                        targets = (a, b, Target("c", "z", "web", "s", "x"))
                        opts = dict(self.options, approved=targets, ax_window_ref="w", ax_tab_ref="tab",
                                    source_started={"p": 10, "z": 11})
                        if mode == "card":
                            batch = SearchBatch.from_sheet(targets, **opts)
                            step = batch.advance(batch.take(ax=True), observe=lambda: SEARCH)
                            self.assertIsNone(batch.advance(step, observe=observe))
                        else:
                            batch = SearchBatch.from_discovery(
                                targets, origins=("a",), search_view=SEARCH, reuse_first=True,
                                observe=observe if mode == "discovery" else lambda: (VIEW, inputs()),
                                **opts)
                            if mode == "recheck":
                                step = batch.take(ax=True)
                                self.assertEqual(step.stage, "recheck")
                                self.assertIsNone(batch.advance(step, observe=observe))
                        rows, _ = batch.checkpoint()
                        self.assertEqual(rows[0].reason, "SOURCE_TIMEOUT")
                        if mode == "discovery" and fault == "none":
                            self.assertEqual(batch.take(ax=True).positions, (1,))
                        else:
                            self.assertEqual(rows[1].reason, "AX_HALTED")
                            self.assertIsNone(batch.take(ax=True))
                        self.assertEqual(batch.take(ax=False).positions, (2,))
                    self.assertFalse(self.calls)

    def test_missing_end_at_expiry_halts_another_foreground_on_discovery_and_recheck(self):
        a = replace(INTENT, screen_ref="frame")
        b = replace(a, origin="b", target_ref="z", publisher="z", screen_ref="other")
        for where in ("discovery", "recheck"):
            self.now = 12

            def short():
                yield A
                self.now = 310

            nodes = inputs(rows=short() if where == "discovery" else (A, B))
            batch = SearchBatch.from_discovery(
                (a, b), approved=(a, b), origins=("a",), search_view=SEARCH, reuse_first=True,
                observe=lambda: (VIEW, nodes), ax_window_ref="w", ax_tab_ref="tab",
                **(self.options | {"source_started": {"p": 10, "z": 11}}))
            if where == "recheck":
                fresh = replace(VIEW)
                raw = inputs(fresh, short(), PIN._replace(capture_ref="again"))
                step = batch.take(ax=True)
                self.assertEqual(step.stage, "recheck")
                self.assertIsNone(batch.advance(step, observe=lambda: (fresh, raw)))
            rows, _ = batch.checkpoint()
            self.assertEqual([r.reason for r in rows], ["SOURCE_TIMEOUT", "AX_HALTED"])
            self.assertIsNone(batch.take(ax=True))

    def test_cannot_serialize_or_use_as_unchecked_stream_and_releases_inputs(self):
        view = replace(VIEW)
        source = (row for row in (A, B))
        probes = ref(view), ref(source)
        cards = inputs(view, source)
        with self.assertRaises(TypeError):
            pickle.dumps(cards)
        with self.assertRaises(TypeError):
            iter(cards)
        status, packet = self.scan(cards, view=view)
        self.assertEqual(status, "scanned")
        self.assertEqual(packet.finish()["groups"], [[(0, 0), (0, 1)]])
        self.assertEqual(cards.summary()["status"], "fields_checked")
        self.assertIsNone(cards._pending)
        del source, view
        gc.collect()
        self.assertEqual([r() for r in probes], [None, None])
        self.assertEqual(self.scan(cards)[0], "AX_MISMATCH")
