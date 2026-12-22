"""Private, unsigned fiscal input drafts built only from the live batch's sealed cells."""
from __future__ import annotations

import json
from threading import Lock

from .core import canonical, check, instant
from .fiscal_evidence import _documents, _field, _Locations


def _same(expected, received):
    """Use the exact JSON types. Equality alone would allow True for position 1."""
    if type(expected) is not type(received):
        return False
    if type(expected) is list:
        return len(expected) == len(received) and all(map(_same, expected, received))
    if type(expected) is dict:
        return (all(type(k) is str for k in received) and expected.keys() == received.keys()
                and all(_same(v, received[k]) for k, v in expected.items()))
    return expected == received


_FROM_REVIEW = object()


class _Drafts:
    """One local inspection per authorized destination. A match conveys no signature."""

    __slots__ = ("_frozen", "_issued", "_gate")

    def __init__(self, frozen, *, _origin=None):
        check(not hasattr(self, "_gate") and _origin is _FROM_REVIEW, "LOCAL_FISCAL_DRAFT")
        object.__setattr__(self, "_gate", Lock())
        object.__setattr__(self, "_frozen", tuple(frozen))
        object.__setattr__(self, "_issued", {})

    def __setattr__(self, key, value):
        raise AttributeError("LOCAL_FISCAL_DRAFT")

    def __delattr__(self, key):
        raise AttributeError("LOCAL_FISCAL_DRAFT")

    def __getstate__(self):
        raise TypeError("LOCAL_FISCAL_DRAFT")

    def draft(self, i):
        """Supply an editable snapshot only to the independently identified reviewer."""
        check(self._gate.acquire(False), "DRAFT_BUSY")
        try:
            check(type(i) is int and 0 <= i < len(self._frozen) and i not in self._issued,
                  "DRAFT_DESTINATION")
            row = json.loads(self._frozen[i])
            self._issued[i] = row
            return row
        finally:
            self._gate.release()

    def compare(self, i, draft):
        """Check the complete issued copy once, even when a mismatch is found."""
        check(self._gate.acquire(False), "DRAFT_BUSY")
        try:
            check(type(i) is int and self._issued.get(i) is not None, "DRAFT_DESTINATION")
            issued, self._issued[i] = self._issued[i], None
            return issued is draft and _same(json.loads(self._frozen[i]), draft)
        finally:
            self._gate.release()


def _last(docs, refs, attr):
    times = (getattr(docs[ref], attr) for ref in refs)
    return max(times, key=instant, default=None)


def _period(period, inputs, locations, check_time):
    """No inferred primary, financial quantities, calculations, or synthetic missing reasons."""
    check_time()
    primary = period.primary
    main = inputs.get(primary.index) if primary is not None else None
    record = main["record_ref"] if main is not None else None
    fields, gaps, records = {}, {}, {}
    if record is not None:
        records[record] = None
    row = dict(currency=period.currency, period_end=period.period_end)
    for field in period.fields:
        check_time()
        missing = [j for j, use in enumerate(field.uses) if use.index not in inputs]
        if missing:
            # Only dependency slots inside this field. No receipt, position or partial recipe.
            gaps[field.name] = missing
            continue
        entry = dict(method=field.method, unit=field.unit, calculation_ref=field.calculation_ref,
                     inputs=[inputs[use.index] for use in field.uses])
        _field(field.name, entry, locations, row, period.period_start)
        fields[field.name] = entry
        for item in entry["inputs"]:
            records[item["record_ref"]] = None
    locations.used.update(records)
    return dict(period_start=period.period_start, currency=period.currency,
                record_ref=record, fields=fields, gaps=gaps,
                latest_disclosed_at=_last(locations.docs, records, "disclosed_at"),
                latest_available_at=_last(locations.docs, records, "available_at"))

def _projection(route, manifest, measures, check_time):
    inputs, originals = manifest["inputs"], manifest["originals"]
    records = set()
    for p in route.periods:
        uses = [u for field in p.fields for u in field.uses]
        if p.primary is not None:
            uses.append(p.primary)
        for u in uses:
            if u.index in inputs:
                records.add(inputs[u.index]["record_ref"])
    docs = (_documents({r: originals[r] for r in records}, route.issuer_ref,
                       instant(route.research_as_of)) if records else {})
    # Missing dependencies suppress a field's output, not contradictory
    # attributions of its already observed inputs. Keep the ledgers separate.
    observed = _Locations(docs, dict(route.aliases))
    for period in route.periods:
        for field in period.fields:
            for use in field.uses:
                check_time()
                if use.index in inputs:
                    key, cell = observed.cell(inputs[use.index], period.period_end, period.currency)
                    observed.input_metric(key, cell)
                    pair = cell, observed.direct.get(key)
                    check(measures.setdefault(key, pair) == pair, "FISCAL_DIRECT_REUSE")
    locations = _Locations(docs, dict(route.aliases))
    quarters = {p.period_end: _period(p, inputs, locations, check_time) for p in route.periods}
    scope = dict(company_id=route.company_id, instrument_id=route.instrument_id,
                 list_version=route.list_version, research_as_of=route.research_as_of)
    return dict(batch_ref=route.batch_ref, scope=scope, issuer_ref=route.issuer_ref,
                quarters=quarters, originals={r: originals[r] for r in locations.used},
                metric_map={m: locations.metric_map[m] for m in locations.aliases})


def _prepare(routes, manifest, check_time):
    """Only called under the coordinator lock before the original batch deadline."""
    frozen, measures = [], {}
    released = set()
    complete = gaps = 0
    for route in routes:
        check_time()
        draft = _projection(route, manifest, measures, check_time)
        frozen.append(canonical(draft))
        for p in route.periods:
            quarter = draft["quarters"][p.period_end]
            if quarter["record_ref"] is not None:
                released.add(p.primary.index)
            complete += len(quarter["fields"])
            gaps += len(quarter["gaps"])
            for field in p.fields:
                if field.name in quarter["fields"]:
                    released.update(u.index for u in field.uses)
        check_time()
    counts = dict(released=len(released), subjects=len(routes), fields=complete,
                  missing_fields=gaps, approved=False)
    return _Drafts(frozen, _origin=_FROM_REVIEW), counts
