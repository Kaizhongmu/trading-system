"""Explicit local destinations for independently approved statement locators."""
from __future__ import annotations

from dataclasses import dataclass, fields, replace
from typing import Optional

from .core import ET, check, instant
from .fiscal import _disclosure, _present
from .fiscal_evidence import _FIELDS
from .statement_index import _day
from .statements import FieldRequest


@dataclass(frozen=True, repr=False)
class FieldUse:
    index: int
    origin: str
    state_ref: str


@dataclass(frozen=True, repr=False)
class FiscalMetric:
    name: str
    method: str
    calculation_ref: Optional[str]
    unit: str
    uses: tuple[FieldUse, ...]


@dataclass(frozen=True, repr=False)
class FiscalPeriod:
    period_start: str
    period_end: str
    currency: str
    primary: Optional[FieldUse]
    fields: tuple[FiscalMetric, ...]


@dataclass(frozen=True, repr=False)
class FiscalRoute:
    batch_ref: str
    company_id: str
    instrument_id: Optional[str]
    list_version: str
    research_as_of: str
    issuer_ref: str
    periods: tuple[FiscalPeriod, ...]
    aliases: tuple[tuple[str, str], ...] = ()


_KEYS = {cls: frozenset(f.name for f in fields(cls))
         for cls in (FieldUse, FiscalMetric, FiscalPeriod, FiscalRoute)}


def _shape(item, cls):
    check(type(item) is cls and vars(item).keys() == _KEYS[cls], "FISCAL_ROUTE_SHAPE")


def _use(use, rows, issuer, cutoff):
    _shape(use, FieldUse)
    check(type(use.index) is int and 0 <= use.index < len(rows)
          and _present(use.origin) and _present(use.state_ref), "FISCAL_ROUTE_USE")
    row = rows[use.index]
    check(row.target.origin == use.origin and row.target.state_ref == row.document.state_ref == use.state_ref
          and row.document.issuer_ref == row.cell.issuer_ref == issuer
          and instant(row.as_of) == cutoff and instant(row.document.available_at) <= cutoff,
          "FISCAL_ROUTE_SCOPE")
    return row


def _metric(field, rows, issuer, cutoff, observed):
    _shape(field, FiscalMetric)
    check(_present(field.name) and field.name in _FIELDS and _present(field.unit)
          and type(field.uses) is tuple and field.uses and _present(field.method),
          "FISCAL_ROUTE_FIELD")
    check((field.method == "direct" and field.calculation_ref is None and len(field.uses) == 1)
          or (field.method == "reviewed" and _present(field.calculation_ref)), "FISCAL_ROUTE_METHOD")
    # The source locator will still have to prove a unique physical position.
    # Here two names for the exact same requested key already imply reuse.
    physical, uses = set(), []
    for use in field.uses:
        row = _use(use, rows, issuer, cutoff)
        key = row.document.sha256, row.cell
        check(key not in physical, "FISCAL_REPEAT")
        physical.add(key)
        observed.add(row.cell.metric_ref)
        uses.append(replace(use))
    return replace(field, uses=tuple(uses))


def _route(route, rows, batch_ref, cutoff):
    _shape(route, FiscalRoute)
    check(all(map(_present, (route.batch_ref, route.company_id, route.list_version,
                             route.research_as_of, route.issuer_ref)))
          and (route.instrument_id is None or _present(route.instrument_id))
          and route.batch_ref == batch_ref and instant(route.research_as_of) == cutoff,
          "FISCAL_ROUTE_SCOPE")
    check(type(route.periods) is tuple and 1 <= len(route.periods) <= 4, "FISCAL_ROUTE_PERIODS")
    periods, observed, last = [], set(), None
    for period in route.periods:
        _shape(period, FiscalPeriod)
        start, end = _day(period.period_start), _day(period.period_end)
        check((last is None or last < start) and start <= end <= cutoff.astimezone(ET).date()
              and _present(period.currency), "FISCAL_ROUTE_PERIOD")
        last = end
        primary = None
        if period.primary is not None:
            # The explicit primary names a source, not an additional financial input.
            row = _use(period.primary, rows, route.issuer_ref, cutoff)
            _disclosure(period.period_end, row.document.disclosed_at)
            primary = replace(period.primary)
        check(type(period.fields) is tuple and period.fields, "FISCAL_ROUTE_FIELDS")
        metrics = tuple(_metric(m, rows, route.issuer_ref, cutoff, observed) for m in period.fields)
        check(len({m.name for m in metrics}) == len(metrics), "FISCAL_ROUTE_FIELDS")
        periods.append(replace(period, primary=primary, fields=metrics))
    check(type(route.aliases) is tuple, "FISCAL_ROUTE_ALIASES")
    aliases = {}
    for pair in route.aliases:
        check(type(pair) is tuple and len(pair) == 2 and all(map(_present, pair)), "FISCAL_ROUTE_ALIAS")
        source, name = pair
        check(source in observed and source not in _FIELDS and source not in aliases
              and name in _FIELDS, "FISCAL_ROUTE_ALIAS")
        aliases[source] = name
    return replace(route, periods=tuple(periods), aliases=tuple(aliases.items()))


def _routes(routes, approved, rows, *, batch_ref, as_of) -> tuple[FiscalRoute, ...]:
    """Freeze two independent ordered sheets before any provider sees a request."""
    if routes is None and approved is None:
        return ()
    check(type(rows) is tuple and rows and all(type(r) is FieldRequest for r in rows)
          and _present(batch_ref) and _present(as_of), "FISCAL_ROUTE_PLAN")
    check(type(routes) in (list, tuple) and routes and type(approved) in (list, tuple)
          and routes is not approved and len(routes) == len(approved), "FISCAL_ROUTE_PERMISSION")
    cutoff = instant(as_of)
    selected = tuple(_route(r, rows, batch_ref, cutoff) for r in routes)
    allowed = tuple(_route(r, rows, batch_ref, cutoff) for r in approved)
    check(selected == allowed, "FISCAL_ROUTE_PERMISSION")
    check(len({(r.company_id, r.instrument_id, r.list_version) for r in selected}) == len(selected),
          "FISCAL_ROUTE_DUPLICATE")
    return selected
