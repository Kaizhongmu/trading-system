"""Pre-signature locator comparisons only. No company payload, amount or approval."""
from copy import copy, deepcopy
from dataclasses import asdict, replace
import json
import pickle
import unittest
from unittest.mock import patch

from trading_system.core import canonical, digest
from trading_system.field_review import FieldReview
from trading_system.fiscal_evidence import _Locations, _field
from trading_system.statement_stream import TablePin, table_digest

if __package__:
    from .test_document_pin import OTHER
    from .test_fiscal_routes import FIRST, ONE, PAIR, PERIOD, ROUTE
    from .test_statements import DOC, KEY, RAW, REQUEST, SECOND
else:
    from test_document_pin import OTHER
    from test_fiscal_routes import FIRST, ONE, PAIR, PERIOD, ROUTE
    from test_statements import DOC, KEY, RAW, REQUEST, SECOND


CELLS = (KEY, SECOND.cell)
END = KEY.period_end
MIRROR = replace(SECOND, target=replace(SECOND.target, publisher="q"),
                 document=replace(DOC, publisher="q", sha256=digest(OTHER),
                                  disclosed_at="2024-04-01T06:00:00Z",
                                  available_at="2024-04-02T12:59:00Z"))


def make_route(*metrics, primary=FIRST, **changes):
    period = replace(PERIOD, fields=metrics, primary=primary)
    return replace(ROUTE, periods=(period,), **changes)


class FiscalDrafts(unittest.TestCase):
    def setUp(self):
        self.events, self.now, self.samples = [], 200, 0

    def clock(self):
        self.samples += 1
        return self.now

    def book(self, *plans, requests=(REQUEST, SECOND), cells=CELLS, **overrides):
        plans = plans or (ROUTE,)
        docs = dict.fromkeys(row.document for row in requests)
        args = dict(approved=deepcopy(requests), batch_ref="b", as_of=REQUEST.as_of,
                    tables=tuple(TablePin(d, "full-v1", len(cells), table_digest(cells)) for d in docs),
                    source_started={d.publisher: 1 if d.publisher == "p" else 150 for d in docs},
                    routes=plans, approved_routes=deepcopy(plans),
                    batch_started=0, source_seconds=300, batch_seconds=3600, retries=1, clock=self.clock)
        return FieldReview(requests, **(args | overrides))

    def observe(self, b, doc=DOC, raw=RAW, cells=CELLS, record="private"):
        step = b.take()
        def read(positions):
            self.events.append(("read", positions))
            return doc, record, raw
        def extract(original):
            self.assertIs(original, raw)
            self.events.append("extract")
            return iter(cells)
        b.inspect_fields(step, read=read, extract=extract)
        return b.seal_source(step.positions)

    def packet(self, *routes):
        self.setUp()
        b = self.book(*routes)
        self.observe(b)
        report, packet = b.finish_fiscal()
        self.assertEqual(report["status"], "complete")
        return packet

    def test_frozen_before_reads_earliest_misuse_does_not_poison_the_sheet(self):
        plan = deepcopy(ROUTE)
        b = self.book(plan)
        vars(plan.periods[0].fields[0].uses[0])["index"] = 1
        vars(plan)["company_id"] = "changed"
        with self.assertRaisesRegex(ValueError, "FIELD_ROUTE_MODE"):
            b.finish()
        with self.assertRaisesRegex(ValueError, "FIELDS_UNSEALED"):
            b.finish_fiscal()
        self.observe(b)
        self.now = 350
        info, packet = b.finish_fiscal()
        self.assertEqual(info["fields"], 2)
        self.assertEqual(info["released"], 2)
        self.assertEqual(info["subjects"], 1)
        self.assertFalse(info["approved"] or info["coverage_verified"] or info["delivered"])
        self.assertNotIn("private", json.dumps(info))
        self.assertNotIn("originals", info)
        self.assertEqual(self.events, [("read", (0, 1)), "extract"])
        for method in (b.finish, b.finish_fiscal):
            with self.assertRaisesRegex(ValueError, "FIELD_CLOSED"):
                method()
        draft = packet.draft(0)
        self.assertEqual(draft["scope"]["company_id"], ROUTE.company_id)
        self.assertEqual(draft["originals"], {"private": asdict(DOC)})
        row = draft["quarters"][END]
        self.assertEqual(row["record_ref"], "private")
        self.assertEqual(row["gaps"], {})
        self.assertEqual(row["fields"][ONE.name]["inputs"], [
            dict(record_ref="private", position=0, cell=asdict(KEY))])
        self.assertEqual(row["fields"][PAIR.name]["inputs"][1]["position"], 1)
        self.assertIsNot(row["fields"][ONE.name]["inputs"][0], row["fields"][PAIR.name]["inputs"][0])
        self.assertTrue(packet.compare(0, draft))

    def test_routes_cannot_be_supplied_after_read_or_inferred_from_calls(self):
        b = self.book(routes=None, approved_routes=None)
        self.observe(b)
        with self.assertRaisesRegex(ValueError, "FIELD_ROUTE_MODE"):
            b.finish_fiscal()
        self.assertEqual(b.finish()[0]["released"], 2)
        self.setUp()
        for change in (dict(routes=None), dict(approved_routes=None),
                       dict(approved_routes=[replace(ROUTE, list_version="changed")])):
            with self.assertRaises(ValueError):
                self.book(**change)
        self.assertEqual((self.samples, self.events), (0, []))

    def test_unbound_or_mutated_items_do_not_pass_the_pre_signature_comparison(self):
        for pos in (1, 32, 33, -1, False, 0.0, "0"):
            packet = self.packet()
            draft = packet.draft(0)
            field = draft["quarters"][END]["fields"][ONE.name]
            field["inputs"][0]["position"] = pos
            # A non-negative position can be internally plausible in isolation.
            if type(pos) is int and pos >= 0:
                seen = _Locations({"private": DOC}, dict(ROUTE.aliases))
                _field(ONE.name, field, seen, dict(currency=KEY.currency, period_end=END), KEY.period_start)
            self.assertFalse(packet.compare(0, draft))
            with self.assertRaisesRegex(ValueError, "DRAFT_DESTINATION"):
                packet.compare(0, draft)

    def test_exact_copy_scope_and_real_input_order_are_required(self):
        for change in ("receipt", "list", "batch", "purpose", "order", "unit", "map", "main",
                       "latest", "extra", "sequence", "copy", "origin"):
            with self.subTest(change=change):
                packet = self.packet()
                draft = packet.draft(0)
                row = draft["quarters"][END]
                inputs = row["fields"][PAIR.name]["inputs"]
                if change == "receipt":
                    inputs[-1]["record_ref"] = "changed"
                elif change == "list":
                    draft["scope"]["list_version"] = "changed"
                elif change == "batch":
                    draft["batch_ref"] = "changed"
                elif change == "purpose":
                    draft["originals"]["private"]["state_ref"] = "changed"
                elif change == "order":
                    inputs.reverse()
                elif change == "unit":
                    inputs[0]["cell"]["unit"] = "changed"
                elif change == "map":
                    draft["metric_map"] = {}
                elif change == "main":
                    row["record_ref"] = None
                elif change == "latest":
                    row["latest_available_at"] = None
                elif change == "extra":
                    draft["unused"] = None
                elif change == "sequence":
                    row["fields"][PAIR.name]["inputs"] = tuple(inputs)
                elif change == "copy":
                    draft = deepcopy(draft)
                else:
                    draft = self.packet().draft(0)
                self.assertFalse(packet.compare(0, draft))

    def test_only_local_one_time_delivery_and_independent_destinations(self):
        packet = self.packet(ROUTE, replace(ROUTE, instrument_id=None))
        for copier in (copy, deepcopy, pickle.dumps):
            with self.assertRaises(TypeError):
                copier(packet)
        for wrong in (True, False, -1, 2, 0.0):
            with self.assertRaisesRegex(ValueError, "DRAFT_DESTINATION"):
                packet.draft(wrong)
        a, b = packet.draft(0), packet.draft(1)
        with self.assertRaisesRegex(ValueError, "DRAFT_DESTINATION"):
            packet.draft(0)
        a["originals"].clear()
        self.assertFalse(packet.compare(0, a))
        self.assertIsNone(b["scope"]["instrument_id"])
        self.assertTrue(packet.compare(1, b))

    def test_missing_or_ambiguous_input_withholds_whole_recipe_and_nothing_else(self):
        for cells in ((KEY,), (KEY, SECOND.cell, SECOND.cell)):
            b = self.book(cells=cells)
            self.observe(b, cells=cells)
            report, packet = b.finish_fiscal()
            self.assertEqual((report["missing_fields"], report["fields"], report["released"]), (1, 1, 1))
            row = packet.draft(0)["quarters"][END]
            self.assertEqual(row["gaps"], {PAIR.name: [1]})
            self.assertEqual(list(row["fields"]), [ONE.name])
            self.assertNotIn('"calculation_ref": "calc"', json.dumps(row["fields"]))
        b = self.book(make_route(PAIR, primary=None), cells=(KEY,))
        self.observe(b, cells=(KEY,))
        report, packet = b.finish_fiscal()
        self.assertEqual(report["released"], 0)
        draft = packet.draft(0)
        row = draft["quarters"][END]
        self.assertIsNone(row["record_ref"])
        self.assertIsNone(row["latest_available_at"])
        self.assertIsNone(row["latest_disclosed_at"])
        self.assertEqual((draft["originals"], draft["metric_map"], row["fields"]), ({}, {}, {}))

    def test_only_used_records_cross_sources_with_explicit_primary_and_both_clocks(self):
        for route, expected in ((ROUTE, 2), (make_route(ONE, primary=None), 1),
                                (make_route(ONE, primary=PAIR.uses[1]), 2)):
            self.setUp()
            b = self.book(route, requests=(REQUEST, MIRROR))
            self.observe(b)
            self.now = 320
            self.observe(b, MIRROR.document, OTHER, record="another")
            report, packet = b.finish_fiscal()
            self.assertEqual(report["released"], expected)
            draft = packet.draft(0)
            row = draft["quarters"][END]
            self.assertEqual(len(draft["originals"]), expected)
            self.assertEqual(row["latest_available_at"], DOC.available_at)
            if expected == 1:
                self.assertIsNone(row["record_ref"])
                self.assertEqual(row["latest_disclosed_at"], DOC.disclosed_at)
                self.assertNotIn("another", canonical(draft).decode())
            else:
                self.assertEqual(row["latest_disclosed_at"], MIRROR.document.disclosed_at)
                self.assertEqual(row["record_ref"], "private" if route is ROUTE else "another")

    def test_late_conflict_leaves_no_earlier_original_or_alias(self):
        other = replace(MIRROR, document=replace(DOC, publisher="q"))
        b = self.book(requests=(REQUEST, other),
                      tables=(TablePin(DOC, "full-v1", 2, table_digest(CELLS)),
                              TablePin(other.document, "full-v1", 2, table_digest(CELLS[::-1]))))
        self.observe(b)
        self.now = 320
        self.observe(b, other.document, cells=CELLS[::-1], record="other")
        report, packet = b.finish_fiscal()
        self.assertEqual((report["fields"], report["missing_fields"], report["released"]), (0, 2, 0))
        draft = packet.draft(0)
        self.assertFalse(draft["originals"] or draft["metric_map"])
        self.assertNotIn("private", canonical(draft).decode())

    def test_first_approval_cannot_relax_unit_currency_date_or_alias_consistency(self):
        for route in (make_route(replace(ONE, unit="%")),
                      replace(ROUTE, periods=(replace(PERIOD, currency="other"),)),
                      replace(ROUTE, periods=(replace(PERIOD, period_start="2024-01-02"),)),
                      replace(ROUTE, aliases=((KEY.metric_ref, "cash"),))):
            b = self.book(route)
            self.observe(b)
            info, packet = b.finish_fiscal()
            self.assertEqual((info["status"], packet), ("FIELD_REJECTED", None))
        for alias in ((), ((KEY.metric_ref, "free_cash_flow"),)):
            y = make_route(PAIR, instrument_id="y", aliases=alias)
            for plans in ((ROUTE, y), (y, ROUTE)):
                b = self.book(*plans)
                self.observe(b)
                self.assertEqual(b.finish_fiscal()[0]["status"], "FIELD_REJECTED")

    def test_packet_cannot_be_redrafted_or_rebuilt_with_a_corrected_copy(self):
        for stage in ("pending", "accepted", "rejected"):
            packet = self.packet()
            draft = packet.draft(0)
            changed = deepcopy(draft)
            changed["quarters"][END]["fields"][ONE.name]["inputs"][0]["position"] = 33
            if stage == "rejected":
                draft.update(changed)
            if stage != "pending":
                self.assertIs(packet.compare(0, draft), stage == "accepted")
            for build in (packet.__init__, type(packet)):
                with self.assertRaisesRegex(ValueError, "LOCAL_FISCAL_DRAFT"):
                    build([canonical(changed)])
            with self.assertRaises(AttributeError):
                packet._frozen = (canonical(changed),)
            with self.assertRaises(AttributeError):
                del packet._gate
            with self.assertRaisesRegex(ValueError, "DRAFT_DESTINATION"):
                packet.draft(0)
            if stage == "pending":
                self.assertTrue(packet.compare(0, draft))
            with self.assertRaisesRegex(ValueError, "DRAFT_DESTINATION"):
                packet.compare(0, changed)

    def test_original_book_is_not_reinitializable_before_during_or_after_close(self):
        book = self.book()

        def try_again():
            with self.assertRaisesRegex(ValueError, "FIELD_INITIALIZED"):
                book.__init__((REQUEST,), approved=[REQUEST], tables=(), batch_ref="changed",
                              as_of=REQUEST.as_of, source_started={"p": 1}, batch_started=0,
                              source_seconds=300, batch_seconds=3600, retries=1, clock=self.clock)

        def read(_):
            try_again()
            return DOC, "r", RAW

        try_again()
        book.inspect_fields(book.take(), read=read, extract=lambda raw: CELLS)
        book.seal_source((0, 1))
        try_again()
        _, packet = book.finish_fiscal()
        try_again()
        self.assertEqual(packet.draft(0)["batch_ref"], "b")
        with self.assertRaisesRegex(ValueError, "FIELD_CLOSED"):
            book.finish_fiscal()

    def test_partial_input_checks_both_orders_but_releases_only_the_complete_field(self):
        x = make_route(ONE)
        for aliases in (ROUTE.aliases, (), ((KEY.metric_ref, "free_cash_flow"),)):
            y = make_route(PAIR, primary=None, instrument_id="y", aliases=aliases)
            for plans in ((x, y), (y, x)):
                b = self.book(*plans, cells=(KEY,))
                self.observe(b, cells=(KEY,))
                report, packet = b.finish_fiscal()
                if aliases != ROUTE.aliases:
                    self.assertEqual((report["status"], report["released"], packet),
                                     ("FIELD_REJECTED", 0, None))
                    continue
                self.assertEqual((report["released"], report["fields"], report["missing_fields"]),
                                 (1, 1, 1))
                missing = packet.draft(plans.index(y))
                self.assertEqual((missing["originals"], missing["metric_map"]), ({}, {}))
                quarter = missing["quarters"][END]
                self.assertEqual(quarter["gaps"], {PAIR.name: [1]})
                self.assertIsNone(quarter["latest_available_at"])
                self.assertIsNone(quarter["latest_disclosed_at"])
                self.assertIn(ONE.name, packet.draft(plans.index(x))["quarters"][END]["fields"])

    def test_no_attribution_for_an_unobserved_cell_or_withdrawn_record(self):
        x = make_route(ONE)
        y = make_route(PAIR, primary=None, instrument_id="y", aliases=())
        b = self.book(x, y, cells=(SECOND.cell,))
        self.observe(b, cells=(SECOND.cell,))
        report, packet = b.finish_fiscal()
        self.assertEqual((report["status"], report["released"]), ("complete", 0))
        self.assertFalse(packet.draft(1)["originals"])
        b = self.book(x, y, requests=(REQUEST, MIRROR))
        self.observe(b)
        self.observe(b, MIRROR.document, OTHER)
        report, packet = b.finish_fiscal()
        self.assertEqual((report["status"], report["released"]), ("complete", 0))
        self.assertFalse(packet.draft(0)["originals"])

    def test_interruption_and_expiry_at_final_projection_withhold_every_route(self):
        for reason in ("INTERRUPTED", "BATCH_TIMEOUT", "INVALID_CLOCK"):
            self.setUp()
            b = self.book(ROUTE, replace(ROUTE, instrument_id=None))
            self.observe(b)
            calls = []

            def project(data):
                calls.append(True)
                if len(calls) == 2:
                    if reason == "INTERRUPTED":
                        raise KeyboardInterrupt
                    self.now = 3600 if reason == "BATCH_TIMEOUT" else 0
                return canonical(data)

            with patch("trading_system.fiscal_drafts.canonical", project):
                if reason == "INTERRUPTED":
                    with self.assertRaises(KeyboardInterrupt):
                        b.finish_fiscal()
                count = self.samples
                info, packet = b.finish_fiscal()
            self.assertEqual((len(calls), info["status"], info["released"], packet), (2, reason, 0, None))
            if reason == "INTERRUPTED":
                self.assertEqual(count, self.samples)
