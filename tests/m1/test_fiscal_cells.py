"""Check reviewed cell metadata without creating a company, amount or score."""
from dataclasses import asdict, replace
from datetime import timedelta
import unittest

from trading_system.core import digest, instant
from trading_system.fiscal_evidence import _Locations, _documents, _field

if __package__:
    from .test_statements import DOC, KEY, RAW
else:
    from test_statements import DOC, KEY, RAW


ROW = dict(currency=KEY.currency, period_end=KEY.period_end)
AT = instant(DOC.available_at)
NEXT = replace(DOC, version_ref="v2", sha256=digest(RAW + b" "))
FLOW = replace(KEY, metric_ref="revenue")
POINT = replace(KEY, period_start=None, span="point", metric_ref="cash")
ANNUAL = replace(FLOW, period_start="2023-04-01", span="annual")
NINE = replace(ANNUAL, period_end="2023-12-31", span="ytd")


def item(cell, pos=0, ref="a"):
    return dict(record_ref=ref, position=pos, cell=asdict(cell))


def direct(cell, pos=0, ref="a"):
    return dict(method="direct", calculation_ref=None, unit=cell.unit, inputs=[item(cell, pos, ref)])


def reviewed(*cells):
    return dict(method="reviewed", calculation_ref="calc", unit=cells[0].unit,
                inputs=[item(cell, i) for i, cell in enumerate(cells)])


def locations(**metric_map):
    docs = _documents({"a": asdict(DOC), "b": asdict(NEXT)}, DOC.issuer_ref, AT)
    return _Locations(docs, metric_map)


class FiscalCells(unittest.TestCase):
    def field(self, name, entry, *, seen=None, start=KEY.period_start):
        return _field(name, entry, locations() if seen is None else seen, ROW, start)

    def test_standard_metric_cannot_be_relabelled_and_alias_requires_exact_mapping(self):
        debt = replace(POINT, metric_ref="debt")
        for name, wrong in (("cash", debt), ("debt", POINT)):
            with self.assertRaisesRegex(ValueError, "FISCAL_METRIC"):
                self.field(name, direct(wrong), seen=locations(**{wrong.metric_ref: name}))
        alias = replace(POINT, metric_ref="external")
        for seen in (locations(), locations(external="debt"), locations(External="cash")):
            with self.assertRaisesRegex(ValueError, "FISCAL_METRIC"):
                self.field("cash", direct(alias), seen=seen)
        seen = locations(external="cash")
        self.assertEqual(self.field("cash", direct(alias), seen=seen), (POINT.unit, {"a"}))
        self.assertEqual(seen.aliases, {"external"})

    def test_single_physical_position_cannot_supply_two_direct_metrics(self):
        seen = locations()
        self.field("cash", direct(POINT), seen=seen)
        with self.assertRaisesRegex(ValueError, "FISCAL_AMBIGUOUS"):
            self.field("debt", direct(replace(POINT, metric_ref="debt")), seen=seen)
        with self.assertRaisesRegex(ValueError, "FISCAL_DIRECT_REUSE"):
            seen.direct_metric((DOC.sha256, 0), "debt", "debt")

    def test_zero_position_and_revision_scope_are_independent(self):
        seen = locations()
        self.field("cash", direct(POINT), seen=seen)
        debt = replace(POINT, metric_ref="debt")
        self.assertEqual(self.field("debt", direct(debt, ref="b"), seen=seen), (debt.unit, {"b"}))
        self.assertEqual(seen.used, {"a", "b"})
        with self.assertRaisesRegex(ValueError, "FISCAL_AMBIGUOUS"):
            self.field("cash", direct(POINT, pos=1), seen=seen)
        for pos in (-1, True, 1.0, None):
            with self.assertRaisesRegex(ValueError, "FISCAL_LOCATION"):
                self.field("cash", direct(POINT, pos=pos))

    def test_original_cutoff_is_inclusive_but_even_one_microsecond_late_is_held(self):
        original = asdict(DOC)
        self.assertEqual(_documents({"r": original}, DOC.issuer_ref, AT), {"r": DOC})
        for issuer, at in (("other", AT), (DOC.issuer_ref, AT - timedelta(microseconds=1))):
            with self.assertRaisesRegex(ValueError, "FISCAL_DOCUMENT"):
                _documents({"r": original}, issuer, at)
        with self.assertRaisesRegex(ValueError, "DOCUMENT_CONFLICT"):
            _documents({"r": original, "s": dict(original, sha256=NEXT.sha256)},
                       DOC.issuer_ref, AT)

    def test_issuer_currency_dates_and_units_must_match_the_cell(self):
        for change in (dict(currency="other"), dict(issuer_ref="other"),
                       dict(period_end="2024-04-01")):
            with self.assertRaisesRegex(ValueError, "FISCAL_CELL_SCOPE"):
                self.field("revenue", direct(replace(FLOW, **change)))
        for change in (dict(unit="other"), dict(unit="%"), dict(calculation_ref="calc")):
            with self.assertRaises(ValueError):
                self.field("revenue", dict(direct(FLOW), **change))
        pct = replace(FLOW, unit="%", metric_ref="growth_pct")
        self.assertEqual(self.field("growth_pct", direct(pct))[0], "%")
        with self.assertRaisesRegex(ValueError, "FISCAL_UNIT"):
            self.field("growth_pct", direct(replace(pct, unit=FLOW.unit)))

    def test_balance_is_a_point_and_flow_uses_the_issuers_actual_start(self):
        for name, wrong in (("cash", replace(FLOW, metric_ref="cash")),
                            ("revenue", replace(POINT, metric_ref="revenue")),
                            ("revenue", ANNUAL)):
            with self.assertRaisesRegex(ValueError, "FISCAL_DIRECT"):
                self.field(name, direct(wrong))
        for start in ("2023-12-25", "2024-01-08"):
            cell = replace(FLOW, period_start=start)
            self.assertEqual(self.field("revenue", direct(cell), start=start)[0], FLOW.unit)
            with self.assertRaisesRegex(ValueError, "FISCAL_DIRECT"):
                self.field("revenue", direct(cell))

    def test_annual_minus_nine_months_is_a_quarter_but_minus_six_is_not(self):
        for pair in ((ANNUAL, NINE), (NINE, ANNUAL)):
            self.assertEqual(self.field("revenue", reviewed(*pair)), (FLOW.unit, {"a"}))
        for end in ("2023-09-30", "2023-12-30", "2024-01-01"):
            with self.assertRaisesRegex(ValueError, "FISCAL_DERIVATION"):
                self.field("revenue", reviewed(ANNUAL, replace(NINE, period_end=end)))
        bridge = replace(NINE, period_end="2023-12-24")
        self.assertEqual(self.field("revenue", reviewed(ANNUAL, bridge), start="2023-12-25"),
                         (FLOW.unit, {"a"}))

    def test_earlier_column_matches_fiscal_basis_scope_and_accounting_unit(self):
        for change in (dict(period_start="2023-04-02"), dict(scope_ref="other"),
                       dict(basis_ref="other"), dict(metric_ref="other"), dict(unit="other"),
                       dict(currency="other"), dict(span="annual")):
            with self.assertRaises(ValueError):
                self.field("revenue", reviewed(ANNUAL, replace(NINE, **change)))
        with self.assertRaisesRegex(ValueError, "FISCAL_REPEAT"):
            self.field("revenue", dict(reviewed(ANNUAL), inputs=[item(ANNUAL)] * 2))
        for ref in (None, " "):
            with self.assertRaisesRegex(ValueError, "FISCAL_DERIVATION"):
                self.field("revenue", dict(reviewed(ANNUAL, NINE), calculation_ref=ref))

    def test_single_input_calculation_cannot_relabel_a_standard_measure(self):
        for name, source in (("cash", replace(POINT, metric_ref="debt")), ("debt", POINT),
                             ("revenue", replace(FLOW, metric_ref="free_cash_flow"))):
            entry = dict(reviewed(source), unit="millions")
            for seen in (locations(), locations(**{source.metric_ref: name})):
                with self.assertRaisesRegex(ValueError, "FISCAL_METRIC"):
                    self.field(name, entry, seen=seen)

    def test_reviewed_amount_requires_an_amount_and_the_correct_reported_measure(self):
        other = dict(metric_ref="free_cash_flow")
        wrong_unit = replace(FLOW, unit="%")
        unrelated = replace(FLOW, metric_ref="growth_pct", unit="%")
        for entry in (dict(reviewed(wrong_unit), unit="millions"),
                      reviewed(replace(ANNUAL, **other), replace(NINE, **other)),
                      reviewed(ANNUAL, replace(NINE, period_end="2023-09-30"), unrelated)):
            with self.subTest(), self.assertRaises(ValueError):
                self.field("revenue", entry)

    def test_known_measure_dimensions_and_legitimate_multi_input_growth(self):
        previous = replace(FLOW, period_start="2023-01-01", period_end="2023-03-31")
        entry = dict(reviewed(FLOW, previous), unit="%")
        self.assertEqual(self.field("growth_pct", entry), ("%", {"a"}))
        for unit in ("%", " % ", "％", "％ ", "percent", "百分比"):
            value = replace(FLOW, unit=unit)
            with self.assertRaisesRegex(ValueError, "FISCAL_UNIT"):
                self.field("revenue", direct(value))
            with self.assertRaisesRegex(ValueError, "FISCAL_UNIT"):
                self.field("revenue", dict(reviewed(value), unit="thousands"))
            with self.assertRaisesRegex(ValueError, "FISCAL_UNIT"):
                self.field("revenue", dict(reviewed(FLOW), unit=unit))
        current = replace(FLOW, metric_ref="growth_pct", unit="%")
        self.assertEqual(self.field("growth_pct", reviewed(current)), ("%", {"a"}))
        with self.assertRaisesRegex(ValueError, "FISCAL_UNIT"):
            self.field("growth_pct", dict(reviewed(replace(current, unit="ones")), unit="%"))

    def test_reviewed_unit_conversion_keeps_the_original_measure(self):
        for source in (POINT, FLOW):
            name = source.metric_ref
            cell = replace(source, unit="thousands")
            entry = dict(reviewed(cell), unit="millions")
            self.assertEqual(self.field(name, entry), ("millions", {"a"}))
            alias = dict(reviewed(replace(cell, metric_ref="external")), unit="millions")
            with self.assertRaisesRegex(ValueError, "FISCAL_METRIC"):
                self.field(name, alias)
            self.assertEqual(self.field(name, alias, seen=locations(external=name)),
                             ("millions", {"a"}))
            with self.assertRaisesRegex(ValueError, "FISCAL_DERIVATION"):
                self.field(name, dict(entry, calculation_ref=None))
