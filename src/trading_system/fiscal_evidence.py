"""Check reviewed fiscal inputs without importing values, files or credentials.

The reviewer authenticates each version, receipt, column and calculation before
issuing the independent digest. This receiver rechecks the exact bindings.
"""
from __future__ import annotations

from .core import ET, check, instant
from .fiscal import _disclosure, _present
from .statement_index import CellKey, _day
from .statements import SourceDocument


_AMOUNT = ("revenue", "free_cash_flow", "debt", "cash")
_FIELDS = _AMOUNT + ("growth_pct", "gross_margin_pct", "operating_margin_pct", "sbc_pct")
# Display an explicitly attested scale only. Do not infer it from magnitude.
_SCALE = {"ones": "元", "thousands": "千", "ten_thousands": "万",
          "millions": "百万", "hundred_millions": "亿", "billions": "十亿"}


def _exact(obj, fields):
    check(type(obj) is dict and obj.keys() == set(fields.split()), "FISCAL_KEYS")


def _calendar(periods, at):
    """The issuer's latest known fiscal periods, earliest first. Never roll 90 days."""
    check(type(periods) is list and 1 <= len(periods) <= 4, "FISCAL_CALENDAR")
    window, last = {}, None
    for p in periods:
        _exact(p, "period_start period_end disclosed_at available_at")
        start, end = p["period_start"], p["period_end"]
        check(_day(start) <= _day(end) and (last is None or last < start), "FISCAL_SEQUENCE")
        first = _disclosure(end, p["disclosed_at"])
        ready = instant(p["available_at"])
        check(first <= ready <= at, "FISCAL_KNOWN")
        window[end] = (start, first, ready)
        last = end
    return window


def _documents(originals, issuer, at):
    check(type(originals) is dict and originals, "FISCAL_ORIGINALS")
    docs, pins = {}, {}
    for ref, data in originals.items():
        check(_present(ref) and type(data) is dict, "FISCAL_ORIGINAL")
        d = SourceDocument(**data)
        check(d.issuer_ref == issuer and instant(d.available_at) <= at, "FISCAL_DOCUMENT")
        identity = d.publisher, d.channel, d.target_ref, d.version_ref
        check(pins.setdefault(identity, d.sha256) == d.sha256, "DOCUMENT_CONFLICT")
        docs[ref] = d
    return docs


class _Locations:
    """A physical cell cannot describe two different columns, even across queries."""

    def __init__(self, docs, metric_map):
        self.docs = docs
        self.positions, self.keys, self.direct = {}, {}, {}
        self.used, self.aliases = set(), set()
        check(type(metric_map) is dict, "FISCAL_METRICS")
        self.metric_map = metric_map

    def measure(self, metric):
        # A vendor alias keeps the same meaning inside a calculation and a
        # direct column. Never replace a standard name with a second meaning.
        if metric in _FIELDS or metric not in self.metric_map:
            return metric
        name = self.metric_map[metric]
        check(name in _FIELDS, "FISCAL_METRIC")
        self.aliases.add(metric)
        return name

    def direct_metric(self, key, metric, name):
        check(self.measure(metric) == name, "FISCAL_METRIC")
        check(self.direct.setdefault(key, name) == name, "FISCAL_DIRECT_REUSE")

    def input_metric(self, key, cell):
        # Bind the input measure, never the computed output, across other
        # reviews of this physical cell, including incomplete draft fields.
        metric = self.measure(cell.metric_ref)
        if metric in _FIELDS:
            check(_money(cell.unit) if metric in _AMOUNT else cell.unit == "%", "FISCAL_UNIT")
            self.direct_metric(key, cell.metric_ref, metric)

    def cell(self, item, end, currency):
        _exact(item, "record_ref position cell")
        ref, pos = item["record_ref"], item["position"]
        check(ref in self.docs and type(pos) is int and pos >= 0
              and type(item["cell"]) is dict, "FISCAL_LOCATION")
        doc = self.docs[ref]
        cell = CellKey(**item["cell"])
        check(cell.issuer_ref == doc.issuer_ref and cell.currency == currency
              and cell.period_end <= end, "FISCAL_CELL_SCOPE")
        _disclosure(cell.period_end, doc.disclosed_at)
        key = doc.sha256, pos
        check(self.positions.setdefault(key, cell) == cell
              and self.keys.setdefault((doc.sha256, cell), pos) == pos, "FISCAL_AMBIGUOUS")
        self.used.add(ref)
        return key, cell


def _money(unit):
    # Unknown monetary scales stay unknown. Even padded or full-width percent
    # symbols must never be treated as an unknown monetary scale.
    return "%" not in unit and "％" not in unit and unit.strip().casefold() not in (
        "percent", "percentage", "百分比")


def _covers(c, cells, start):
    if c.span == "quarter":
        return c.period_start == start
    return c.span in ("annual", "ytd") and any(
        p.period_start == c.period_start and (_day(start) - _day(p.period_end)).days == 1
        and p.span in ("ytd", "quarter") and p.basis_ref == c.basis_ref
        and p.scope_ref == c.scope_ref and p.unit == c.unit
        and p.metric_ref == c.metric_ref for p in cells)


def _applicable(name, cells, start, end, locations):
    if name in ("debt", "cash"):
        if not all(c.span == "point" and c.period_end == end for c in cells):
            return False
        eligible = cells
    else:
        eligible = [c for c in cells if c.period_end == end and _covers(c, cells, start)]
    if name not in _AMOUNT:
        # A percentage such as growth can use the same amount over two periods.
        return bool(eligible)
    measures = {locations.measure(c.metric_ref) for c in eligible if _money(c.unit)}
    return bool(measures) and not (len(measures) == 1 and measures <= set(_AMOUNT)
                                   and name not in measures)


def _field(name, entry, locations, row, start):
    _exact(entry, "method calculation_ref unit inputs")
    unit, inputs = entry["unit"], entry["inputs"]
    end = row["period_end"]
    check(_present(unit) and type(inputs) is list and inputs
          and (_money(unit) if name in _AMOUNT else unit == "%"), "FISCAL_UNIT")
    resolved = [locations.cell(i, end, row["currency"]) for i in inputs]
    check(len(set(k for k, _ in resolved)) == len(resolved), "FISCAL_REPEAT")
    cells = [cell for _, cell in resolved]
    if len(cells) == 1:
        # A conversion does not turn one reported measure into another.
        locations.direct_metric(resolved[0][0], cells[0].metric_ref, name)
        check(_money(cells[0].unit) if name in _AMOUNT else cells[0].unit == "%", "FISCAL_UNIT")
    for key, c in resolved:
        locations.input_metric(key, c)
    if entry["method"] == "direct":
        c = cells[0]
        check(len(cells) == 1 and entry["calculation_ref"] is None and c.unit == unit
              and c.period_end == end and (c.span == "point" if name in ("debt", "cash")
              else c.span == "quarter" and c.period_start == start), "FISCAL_DIRECT")
    else:
        # An audited calculation names its inputs, including any comparative
        # columns. No arithmetic or substitution is performed by the receiver.
        check(entry["method"] == "reviewed" and _present(entry["calculation_ref"])
              and _applicable(name, cells, start, end, locations), "FISCAL_DERIVATION")
    return unit, {i["record_ref"] for i in inputs}


def _quarter(q, review, window, sources, gaps, locations):
    end = q["period_end"]
    check(end in window, "FISCAL_WINDOW")
    start, first, known = window[end]
    _exact(review, "source_ref record_ref fields missing")
    main = review["record_ref"]
    check(main in locations.docs and review["source_ref"] == q["source_ref"], "FISCAL_SOURCE")
    records = {main}
    locations.used.add(main)
    fields, missing = review["fields"], review["missing"]
    check(type(fields) is dict and fields.keys() == {k for k in _FIELDS if q[k] is not None}
          and type(missing) is dict and missing.keys() == {k for k in _FIELDS if q[k] is None}
          and all(reason in gaps for reason in missing.values()), "FISCAL_FIELDS")
    units = []
    for name, field in fields.items():
        unit, refs = _field(name, field, locations, q, start)
        records.update(refs)
        if name in _AMOUNT and unit in _SCALE:
            units.append((end, name, _SCALE[unit]))
    # A composite must carry the last disclosure and cannot be observed
    # before its slowest input, even if a single primary is already on file.
    public = max(instant(locations.docs[r].disclosed_at) for r in records)
    ready = max(instant(locations.docs[r].available_at) for r in records)
    check(first <= public == instant(q["disclosed_at"]) and known <= ready and any(
        day == public.astimezone(ET).date() and ready <= available
        for day, available in sources[q["source_ref"]]), "FISCAL_RELEASE")
    return units


def verified_fields(company, at, sources, manifest):
    _exact(manifest, "scope issuer_ref calendar originals quarters quarter_gap metric_map")
    check(_present(manifest["issuer_ref"]), "FISCAL_SCOPE")
    window = _calendar(manifest["calendar"], at)
    docs = _documents(manifest["originals"], manifest["issuer_ref"], at)
    locations = _Locations(docs, manifest["metric_map"])
    quarters, gaps = company["quarters"], company["missing_fields"]
    reviews, reason = manifest["quarters"], manifest["quarter_gap"]
    check(type(reviews) is dict and reviews.keys() == {q["period_end"] for q in quarters}
          and (reason in gaps if len(quarters) < 4 else reason is None), "FISCAL_MISSING")
    units = []
    for q in quarters:
        units.extend(_quarter(q, reviews[q["period_end"]], window, sources, gaps, locations))
    check(locations.used == locations.docs.keys(), "FISCAL_UNUSED")
    check(locations.aliases == locations.metric_map.keys(), "FISCAL_UNUSED_MAPPING")
    originals = {(d.publisher, d.channel, d.target_ref, d.version_ref, d.sha256)
                 for d in docs.values()}
    cells = tuple((k, c, locations.direct.get(k)) for k, c in locations.positions.items())
    return tuple(sorted(units)), tuple(sorted(originals)), cells
