"""Pre-read permission checks on anonymous locators. No company snapshot, value or signature."""
from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
from unittest import TestCase

from trading_system.fiscal_routes import FieldUse, FiscalMetric, FiscalPeriod, FiscalRoute, _routes

if __package__:
    from .test_statements import DOC, KEY, REQUEST, SECOND
else:
    from test_statements import DOC, KEY, REQUEST, SECOND


ROWS = (REQUEST, SECOND)
FIRST = FieldUse(0, REQUEST.target.origin, DOC.state_ref)
NEXT = FieldUse(1, SECOND.target.origin, DOC.state_ref)
ONE = FiscalMetric("revenue", "direct", None, KEY.unit, (FIRST,))
PAIR = FiscalMetric("growth_pct", "reviewed", "calc", "%", (FIRST, NEXT))
PERIOD = FiscalPeriod(KEY.period_start, KEY.period_end, KEY.currency, FIRST, (ONE, PAIR))
ROUTE = FiscalRoute("b", "c", "x", "l", REQUEST.as_of, DOC.issuer_ref,
                    (PERIOD,), ((KEY.metric_ref, ONE.name),))


def review(*routes, rows=ROWS):
    return _routes(routes, deepcopy(routes), rows, batch_ref="b", as_of=REQUEST.as_of)


class FiscalRoutes(TestCase):
    def test_both_sheets_are_rechecked_and_detached_at_every_level(self):
        requests = [deepcopy(ROUTE)]
        approved = deepcopy(requests)
        frozen, = _routes(requests, approved, ROWS, batch_ref="b", as_of=REQUEST.as_of)
        for source in (requests, approved):
            object.__setattr__(source[0].periods[0].fields[1].uses[0], "index", 1)
            object.__setattr__(source[0].periods[0], "currency", "other")
            source.clear()
        self.assertEqual(frozen, ROUTE)
        with self.assertRaises(FrozenInstanceError):
            frozen.issuer_ref = "other"
        self.assertNotIn(REQUEST.as_of, repr(frozen))

    def test_no_approval_cannot_acquire_a_route_or_change_its_order(self):
        x, y = ROUTE, replace(ROUTE, instrument_id=None)
        self.assertEqual(review(x, y), (x, y))
        same = [x]
        opts = dict(batch_ref="b", as_of=REQUEST.as_of)
        self.assertEqual(_routes(None, None, ROWS, **opts), ())
        for requested, approved in ((None, [x]), ([x], None), (same, same), ([x, y], [y, x]),
                                   ([x], [y]), ([x], [replace(x, research_as_of=DOC.available_at)])):
            with self.assertRaises(ValueError):
                _routes(requested, approved, ROWS, **opts)
        for changes in (dict(batch_ref="other"), dict(issuer_ref="other"), dict(company_id=" "),
                        dict(instrument_id=""), dict(research_as_of="2024-04-02T13:01:00Z")):
            with self.assertRaises(ValueError):
                review(replace(x, **changes))
        with self.assertRaises(ValueError):
            review(x, x)

    def test_only_permitted_original_ordered_position_origin_and_purpose(self):
        for change in (dict(index=-1), dict(index=True), dict(index=0.0), dict(index=2),
                       dict(index=1), dict(origin="other"), dict(state_ref="other")):
            bad = replace(FIRST, **change)
            for period in (replace(PERIOD, primary=bad),
                           replace(PERIOD, fields=(replace(ONE, uses=(bad,)),))):
                with self.assertRaises(ValueError):
                    review(replace(ROUTE, periods=(period,)))
        with self.assertRaises(ValueError):
            review(ROUTE, rows=(replace(REQUEST, as_of="2024-04-03T00:00:00Z"), SECOND))

    def test_equal_approval_with_boolean_instead_of_position_is_invalid(self):
        changed = replace(PAIR, uses=(FIRST, replace(NEXT, index=True)))
        malformed = replace(ROUTE, periods=(replace(PERIOD, fields=(ONE, changed)),))
        self.assertEqual(ROUTE, malformed)
        with self.assertRaisesRegex(ValueError, "FISCAL_ROUTE_USE"):
            _routes([ROUTE], [malformed], ROWS, batch_ref="b", as_of=REQUEST.as_of)

    def test_primary_requires_a_document_for_this_period_not_a_substitute_value(self):
        prior = replace(KEY, period_start="2023-10-01", period_end="2023-12-31", currency="other")
        route = replace(ROUTE, periods=(replace(PERIOD, primary=NEXT, fields=(ONE,)),))
        for disclosed, valid in (("2024-03-31T04:00:00Z", True), ("2024-03-31T03:59:59Z", False)):
            row = replace(SECOND, cell=prior, document=replace(DOC, disclosed_at=disclosed))
            if valid:
                self.assertEqual(review(route, rows=(REQUEST, row)), (route,))
            else:
                with self.assertRaises(ValueError):
                    review(route, rows=(REQUEST, row))
        no_main = replace(ROUTE, periods=(replace(PERIOD, primary=None, fields=(ONE,)),))
        self.assertIsNone(review(no_main)[0].periods[0].primary)
        primary_only = replace(SECOND, cell=replace(SECOND.cell, metric_ref="primary-only"))
        with self.assertRaisesRegex(ValueError, "FISCAL_ROUTE_ALIAS"):
            review(replace(route, aliases=(("primary-only", ONE.name),)), rows=(REQUEST, primary_only))

    def test_duplicate_physical_input_even_across_independently_approved_purposes(self):
        other = replace(SECOND, target=replace(SECOND.target, state_ref="second"),
                        document=replace(DOC, state_ref="second"), cell=KEY)
        for duplicate in (FIRST, replace(NEXT, state_ref="second")):
            field = replace(PAIR, uses=(FIRST, duplicate))
            with self.assertRaises(ValueError):
                review(replace(ROUTE, periods=(replace(PERIOD, fields=(field,)),)),
                       rows=(REQUEST, other))

    def test_periods_fields_and_uses_have_no_implicit_fill(self):
        for periods in ((), [PERIOD], (PERIOD, PERIOD), (PERIOD,) * 5,
                        (replace(PERIOD, period_start="2024-04-01"),),
                        (replace(PERIOD, currency=""),)):
            with self.assertRaises(ValueError):
                review(replace(ROUTE, periods=periods))
        for group in ((), [ONE], (ONE, ONE), (replace(ONE, name="other"),),
                      (replace(ONE, method="other"),), (replace(ONE, calculation_ref="calc"),),
                      (replace(ONE, uses=(FIRST, NEXT)),), (replace(ONE, uses=[FIRST]),),
                      (replace(PAIR, calculation_ref=" "),), (replace(PAIR, uses=()),)):
            with self.assertRaises(ValueError):
                review(replace(ROUTE, periods=(replace(PERIOD, fields=group),)))

    def test_rejects_hidden_keys_and_unused_or_ambiguous_aliases(self):
        for aliases in ((("missing", "cash"),), (("revenue", "debt"),),
                        (("m", "other"),), (("m", "cash"), ("m", "revenue")),
                        (["m", "revenue"],), (("m",),)):
            with self.assertRaises(ValueError):
                review(replace(ROUTE, aliases=aliases))
        route = deepcopy(ROUTE)
        object.__setattr__(route.periods[0].fields[0], "extra", "other")
        with self.assertRaises(ValueError):
            review(route)
