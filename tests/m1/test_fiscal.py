"""Original component metadata, isolated date boundaries and one numeric zero.

No complete company, market, scoring, approval or delivery example is created.
"""
from copy import deepcopy
from dataclasses import replace
import unittest

from trading_system.core import digest, instant
from trading_system.fiscal import check_batch, check_company, review_digest, _timeline
from trading_system.fiscal_evidence import _calendar, _FIELDS

if __package__:
    from .test_statements import DOC, RAW, REQUEST, KEY, SearchBatch
else:
    from test_statements import DOC, RAW, REQUEST, KEY, SearchBatch


AT = instant(REQUEST.as_of)
END = KEY.period_end
GAP = "g"
SCOPE = dict(company_id="c", instrument_id="x", list_version="l", research_as_of=REQUEST.as_of)
RELEASE = dict(disclosed_at=DOC.disclosed_at, available_at=DOC.available_at)
PERIOD = dict(RELEASE, period_start=KEY.period_start, period_end=END)
EVIDENCE = dict(field="f", kind="fact", source_ref="r", source_date="2024-04-01",
                available_at=DOC.available_at)


def timing():
    return dict(SCOPE, quarters=[], missing_fields=["quarters"], evidence=[EVIDENCE.copy()],
                institutional_holdings=[], valuation={"as_of": END}, analyst_snapshot=None)


def zero():
    # Numeric zero is present. Use only a column locator and the live local
    # ticket API, never a fabricated company message or a published value.
    cell = replace(KEY, metric_ref="revenue", unit="millions")
    request = replace(REQUEST, cell=cell)
    targets = (request.target,)
    b = SearchBatch.from_sheet(targets, approved=targets, source_started={"p": 10},
                               batch_started=0, source_seconds=300, batch_seconds=3600,
                               retries=1, clock=lambda: 11, ax_window_ref=None, ax_tab_ref=None)
    b.inspect_fields(b.take(ax=False), requests=(request,), approved=(replace(request),),
                     read=lambda positions: (DOC, "rc", RAW), extract=lambda raw: [KEY, cell])
    observed = b.field_inputs(as_of=REQUEST.as_of)
    row = dict(dict.fromkeys(_FIELDS), revenue=0, source_ref="r", period_end=END,
               disclosed_at=DOC.disclosed_at, currency=cell.currency)
    header = dict(timing(), quarters=[row], missing_fields=[GAP])
    entry = dict(method="direct", unit=cell.unit, inputs=[observed["inputs"][0]],
                 calculation_ref=None)
    review = dict(source_ref="r", record_ref="rc", fields={"revenue": entry},
                  missing={k: GAP for k in _FIELDS if k != "revenue"})
    manifest = dict(scope=SCOPE.copy(), issuer_ref=cell.issuer_ref, calendar=[PERIOD.copy()],
                    originals=observed["originals"], quarters={END: review}, quarter_gap=GAP,
                    metric_map={})
    return header, manifest


def inspect(header, metadata, cutoff=AT, pin=None):
    # The digest is computed here only to isolate the receiver's own semantic
    # checks. This is not the separate authority needed in the real workflow.
    pin = pin or review_digest(header, metadata)
    return check_company(header, cutoff, proof={"manifest": metadata, "verified_digest": pin})


class FiscalTests(unittest.TestCase):
    def test_original_ticket_through_the_receiver_requires_a_separate_pin(self):
        header, m = zero()
        self.assertEqual(m["quarters"][END]["fields"]["revenue"]["inputs"][0]["position"], 1)
        with self.assertRaisesRegex(ValueError, "MISSING_FISCAL_PROOF"):
            check_company(header, AT)
        result = inspect(header, m)
        self.assertEqual(result.units, ((END, "revenue", "百万"),))
        self.assertEqual(result.originals, (("p", "web", "d", "v", DOC.sha256),))
        for group, name in (("scope", "instrument_id"), ("scope", "list_version"),
                            ("scope", "research_as_of"), ("scope", "company_id")):
            new = deepcopy(m)
            new[group][name] = None
            with self.assertRaisesRegex(ValueError, "FISCAL_BINDING"):
                inspect(header, new, pin=result.pin)
            with self.assertRaisesRegex(ValueError, "FISCAL_SCOPE"):
                inspect(header, new)
        for kind in ("value", "amount", "proof", "unused"):
            new, old = deepcopy(m), deepcopy(header)
            if kind == "value":
                old["quarters"][0]["revenue"] = None
            if kind == "amount":
                old["quarters"][0]["currency"] = "other"
            if kind == "proof":
                new["originals"]["rc"]["sha256"] = digest(RAW + b" ")
            if kind == "unused":
                new["extra"] = True
            with self.assertRaisesRegex(ValueError, "FISCAL_BINDING"):
                inspect(old, new, pin=result.pin)

    def test_original_timeline_matches_every_cutoff(self):
        header, m = zero()
        early = "2024-04-02T12:59:59.999999Z"
        with self.assertRaisesRegex(ValueError, "FUTURE_RESEARCH"):
            inspect(header, m, cutoff=instant(early))
        for change in (dict(field=" "), dict(source_ref=" "), dict(source_ref="other"),
                       dict(source_date="2024-04-03"), dict(available_at="2024-04-01T03:00:00Z"),
                       dict(available_at="2024-04-02T13:00:00.000001Z")):
            new = dict(header, evidence=[dict(EVIDENCE, **change)])
            with self.subTest(change=change), self.assertRaises(ValueError):
                _timeline(new, AT)
        for k in ("valuation", "analyst_snapshot"):
            with self.assertRaisesRegex(ValueError, "RESEARCH_SNAPSHOT"):
                _timeline(dict(header, **{k: dict(as_of="2024-04-03")}), AT)
        for change in (dict(available_at=early), dict(source_date=END)):
            new = dict(header, evidence=[dict(EVIDENCE, **change)])
            with self.assertRaisesRegex(ValueError, "FISCAL_RELEASE"):
                inspect(new, m)

    def test_et_day_ends_and_fund_quarters_are_distinct(self):
        h, _ = zero()
        q, = h["quarters"]
        with self.assertRaisesRegex(ValueError, "DUPLICATE_FISCAL_PERIOD"):
            _timeline(dict(h, quarters=[q, q.copy()]), AT)
        wrong = dict(q, period_end="2024-04-02")
        with self.assertRaisesRegex(ValueError, "PERIOD_AFTER_DISCLOSURE"):
            _timeline(dict(h, quarters=[wrong]), AT)
        holding = dict(quarter_end="2024-04-01", disclosed_at="2024-04-01T04:00:00Z",
                       change_ref="x")
        _timeline(dict(h, institutional_holdings=[holding, dict(holding, change_ref="y")]), AT)
        for delta in (dict(disclosed_at="2024-04-01T03:59:59Z"), dict(change_ref=" ")):
            with self.assertRaises(ValueError):
                _timeline(dict(h, institutional_holdings=[dict(holding, **delta)]), AT)

    def test_empty_periods_require_a_specific_reason(self):
        h = timing()
        self.assertFalse(check_company(h, AT).originals)
        other = dict(h, missing_fields=["analysts"])
        for missing in ([], [""], ["not_quarters"], other["missing_fields"]):
            with self.assertRaises(ValueError):
                check_company(dict(h, missing_fields=missing), AT)
        custom = dict(h, missing_fields=[GAP])
        receipt = dict(scope=SCOPE, quarter_gap=GAP)
        self.assertFalse(inspect(custom, receipt).units)
        with self.assertRaisesRegex(ValueError, "NO_QUARTER_EVIDENCE"):
            inspect(other, receipt)

    def test_valid_calendar_is_not_a_fixed_ninety_day_interval(self):
        periods = [dict(RELEASE, period_start=s, period_end=e) for s, e in (
            ("2023-04-01", "2023-06-30"), ("2023-07-01", "2023-09-29"),
            ("2023-09-30", "2023-12-29"), ("2023-12-30", "2024-03-31"))]
        self.assertEqual(len(_calendar(periods, AT)), 4)
        for bad in ([], periods[::-1], periods * 2, [PERIOD] * 4,
                    [dict(PERIOD, available_at="2024-04-02T13:00:01Z")],
                    [dict(PERIOD, period_start="2024-04-01")]):
            with self.assertRaises(ValueError):
                _calendar(bad, AT)
        h, m = zero()
        older = dict(PERIOD, period_start="2023-10-01", period_end="2023-12-31")
        with self.assertRaisesRegex(ValueError, "FISCAL_WINDOW"):
            inspect(h, dict(m, calendar=[older]))

    def test_zero_and_missing_must_use_distinct_evidence(self):
        h, m = zero()
        row = m["quarters"][END]
        for diff in (dict(fields={}), dict(missing={}), dict(source_ref="s"),
                     dict(record_ref="extra"), dict(missing=dict(row["missing"], cash="other"))):
            with self.assertRaises(ValueError):
                inspect(h, dict(m, quarters={END: dict(row, **diff)}))
        for diff in (dict(quarter_gap=None), dict(metric_map={"other": "revenue"}),
                     dict(issuer_ref="other"), dict(quarters={}), dict(calendar=None)):
            with self.assertRaises(ValueError):
                inspect(h, dict(m, **diff))
        h["quarters"][0]["cash"] = 0
        with self.assertRaisesRegex(ValueError, "FISCAL_FIELDS"):
            inspect(h, m)

    def test_same_edition_cannot_change_bytes_in_another_review(self):
        h, m = zero()
        first = inspect(h, m)
        m["originals"]["rc"]["sha256"] = digest(RAW + b" ")
        second = inspect(h, m)
        check_batch([first, first])
        for rows in ((first, second), (second, first)):
            with self.assertRaisesRegex(ValueError, "DOCUMENT_CONFLICT"):
                check_batch(rows)
        m["originals"]["rc"]["version_ref"] = "v2"
        check_batch([first, inspect(h, m)])

    def test_cross_share_class_conflicts_check_cell_identity_and_output_in_both_orders(self):
        def balance(instrument, name, metric, pos=1):
            h, m = zero()
            m["scope"]["instrument_id"] = h["instrument_id"] = instrument
            q = h["quarters"][0]
            q["revenue"], q[name] = None, 0
            review = m["quarters"][END]
            review["missing"] = {k: GAP for k in _FIELDS if k != name}
            entry = review["fields"].pop("revenue")
            review["fields"][name] = entry
            inp = entry["inputs"][0]
            inp["position"] = pos
            inp["cell"].update(period_start=None, span="point", metric_ref=metric)
            if metric != name:
                m["metric_map"][metric] = name
            return inspect(h, m)

        one = balance("x", "cash", "cash")
        alias = balance("x", "cash", "column")
        check_batch([one, balance("y", "cash", "cash")])
        check_batch([alias, balance("z", "cash", "column")])
        for left, right in ((one, balance("y", "debt", "debt")),
                            (alias, balance("y", "debt", "column")),
                            (one, balance("y", "cash", "cash", pos=2))):
            for a, b in ((left, right), (right, left)):
                with self.subTest(), self.assertRaisesRegex(ValueError, "FISCAL_"):
                    check_batch([a, b])

    def test_reused_calculation_inputs_do_not_claim_exclusive_single_cell_ownership(self):
        h, m = zero()
        one = inspect(h, m)
        h["instrument_id"] = m["scope"]["instrument_id"] = "second"
        q = h["quarters"][0]
        q["growth_pct"], q["revenue"] = 0, None
        review = m["quarters"][END]
        review["missing"] = {k: GAP for k in _FIELDS if k != "growth_pct"}
        field = review["fields"].pop("revenue")
        prev = deepcopy(field["inputs"][0])
        prev.update(position=2)
        prev["cell"].update(period_start="2023-01-01", period_end="2023-03-31")
        field["inputs"].append(prev)
        field.update(method="reviewed", unit="%", calculation_ref="calc")
        review["fields"]["growth_pct"] = field
        two = inspect(h, m)
        check_batch([one, two])
        check_batch([two, one])

    def test_reviewed_cumulative_pair_cannot_evade_the_approved_alias(self):
        h, m = zero()
        q = h["quarters"][0]
        review = m["quarters"][END]
        item = review["fields"].pop("revenue")
        item["inputs"][0].update(position=2)
        item["inputs"][0]["cell"]["metric_ref"] = "column"
        other = deepcopy(item)
        earlier = deepcopy(other["inputs"][0])
        earlier.update(position=1)
        earlier["cell"].update(span="ytd", period_start="2023-04-01", period_end="2023-12-31")
        annual, = other["inputs"]
        annual.update(position=0)
        annual["cell"].update(span="annual", period_start="2023-04-01")
        other.update(method="reviewed", calculation_ref="calc", inputs=[annual, earlier])
        m["metric_map"]["column"] = "free_cash_flow"
        q["free_cash_flow"] = 0
        del review["missing"]["free_cash_flow"]
        for order in ((("revenue", other), ("free_cash_flow", item)),
                      (("free_cash_flow", item), ("revenue", other))):
            review["fields"] = dict(order)
            with self.subTest(), self.assertRaisesRegex(ValueError, "FISCAL_DERIVATION"):
                inspect(h, m)
        q["revenue"] = None
        review["missing"]["revenue"] = GAP
        review["fields"] = {"free_cash_flow": other}
        self.assertEqual(inspect(h, m).units, ((END, "free_cash_flow", "百万"),))
        m["metric_map"]["column"] = "growth_pct"
        with self.assertRaisesRegex(ValueError, "FISCAL_UNIT"):
            inspect(h, m)

    def test_shared_alias_cannot_disappear_when_another_class_uses_the_same_pair(self):
        def cumulative(symbol, name, mapping, reverse):
            h, m = zero()
            h["instrument_id"] = m["scope"]["instrument_id"] = symbol
            h["quarters"][0].update(revenue=None)
            h["quarters"][0][name] = 0
            review = m["quarters"][END]
            entry = review["fields"].pop("revenue")
            review["fields"][name] = entry
            review["missing"] = {k: GAP for k in _FIELDS if k != name}
            annual = entry["inputs"][0]
            annual["cell"].update(span="annual", metric_ref="alias", period_start="2023-04-01")
            prior = deepcopy(annual)
            prior.update(position=0)
            prior["cell"].update(span="ytd", period_end="2023-12-31")
            entry.update(method="reviewed", calculation_ref="calc",
                         inputs=[prior, annual] if reverse else [annual, prior])
            m["metric_map"] = mapping
            return inspect(h, m)

        mapped = {"alias": "free_cash_flow"}
        a = cumulative("x", "free_cash_flow", mapped, False)
        for reverse in (False, True):
            b = cumulative("y", "revenue", {}, reverse)
            for rows in ((a, b), (b, a)):
                with self.subTest(), self.assertRaisesRegex(ValueError, "FISCAL_"):
                    check_batch(rows)
            check_batch([a, cumulative("z", "free_cash_flow", mapped, reverse)])
            check_batch([b, cumulative("z", "revenue", {}, not reverse)])

    def test_composite_must_wait_for_the_last_original(self):
        h, m = zero()
        q = h["quarters"][0]
        review = m["quarters"][END]
        m["originals"]["other"] = dict(m["originals"]["rc"], target_ref="other",
                                         disclosed_at="2024-04-02T12:59:59Z")
        review["record_ref"] = "other"
        with self.assertRaisesRegex(ValueError, "FISCAL_RELEASE"):
            inspect(h, m)
        q["disclosed_at"] = "2024-04-02T12:59:59Z"
        with self.assertRaisesRegex(ValueError, "FISCAL_RELEASE"):
            inspect(h, m)
        h["evidence"][0]["source_date"] = "2024-04-02"
        self.assertTrue(inspect(h, m).units)
        del m["originals"]["rc"]
        with self.assertRaisesRegex(ValueError, "FISCAL_LOCATION"):
            inspect(h, m)
