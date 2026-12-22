"""Compare locator selection on opaque, in-memory keys. No amounts, messages or signatures."""
from collections import Counter
from dataclasses import asdict, replace
import json

from trading_system.core import canonical, check, instant
from trading_system.field_review import FieldReview
from trading_system.fiscal_evidence import _FIELDS, _Locations, _documents, _field
from trading_system.fiscal_routes import FieldUse, FiscalMetric, FiscalPeriod, FiscalRoute
from trading_system.statement_stream import TablePin, table_digest

if __package__:
    from .statement_probe import KEY, Q2, Q3, Q4, RAW, _document, _sheet
    from .test_fiscal import SCOPE
else:
    from statement_probe import KEY, Q2, Q3, Q4, RAW, _document, _sheet
    from test_fiscal import SCOPE


_COLUMNS = (KEY, Q2, Q3, Q4)
_AT = _sheet((KEY,))[0].as_of
_SCOPE = dict(SCOPE, research_as_of=_AT)


def _cell(row, column):
    name = _FIELDS[row]
    key = replace(column, metric_ref=name, row_ref=str(row), unit="%" if name.endswith("_pct") else KEY.unit)
    return replace(key, period_start=None, span="point") if name in ("cash", "debt") else key


def _table(counts, stage):
    # The independent pin and the observed provider each traverse a fresh
    # complete row-major table. Neither receives the other one's iterator.
    counts[stage] += 1
    for r in range(8):
        for c in _COLUMNS:
            counts[stage + "_cells"] += 1
            yield _cell(r, c)
    counts[stage + "_ends"] += 1


def _plan(rows):
    # Request order deliberately differs from the physical statement order.
    return _sheet(tuple(_cell(r, c) for c in _COLUMNS for r in rows))


def _route(rows, counts, stage):
    periods = []
    state = _document().state_ref
    for j, c in enumerate(_COLUMNS):
        fields = []
        for k, r in enumerate(rows):
            i = j * len(rows) + k
            use = FieldUse(i, str(i), state)
            fields.append(FiscalMetric(_FIELDS[r], "direct", None, _cell(r, c).unit, (use,)))
        check(fields[0].name == "revenue", "PRIMARY_COLUMN")
        primary = fields[0].uses[0]  # Explicitly designated for this column, no extra cell.
        periods.append(FiscalPeriod(c.period_start, c.period_end, c.currency, primary, tuple(fields)))
        counts[stage + "_metrics"] += len(fields)
        counts[stage + "_primaries"] += 1
    counts[stage] += 1
    return (FiscalRoute(batch_ref="b", issuer_ref=KEY.issuer_ref, periods=tuple(periods), **_SCOPE),)


def _read(rows, counts, *, routed):
    pin = TablePin(_document(), "full-v1", 32, table_digest(_table(counts, "proof")))
    options = {}
    if routed:
        options.update(routes=_route(rows, counts, "plan"),
                       approved_routes=_route(rows, counts, "review"))
    review = FieldReview(_plan(rows), approved=_plan(rows), tables=(pin,), batch_ref="b",
                         as_of=_AT, source_started={"p": 1}, batch_started=0, source_seconds=300,
                         batch_seconds=3600, retries=1, clock=lambda: 200, **options)
    indices = tuple(range(4 * len(rows)))

    def read(positions):
        check(positions == indices, "ORIGINAL_REQUESTS")
        counts["read"] += 1
        return _document(), "r", RAW

    def extract(raw):
        check(raw == RAW, "RAW_BYTES")
        return _table(counts, "extract")

    step = review.take()
    check(step.positions == indices and review.ready(step), "STEP")
    status = review.inspect_fields(step, read=read, extract=extract)
    check(status["status"] == "inspected" and not status["missing"] and not status["ambiguous"]
          and review.take() is None, "INSPECTION")
    check(review.seal_source(indices)["sealed"] == len(indices), "SEALED")
    report, result = review.finish_fiscal() if routed else review.finish()
    check(report["status"] == "complete" and report["released"] == len(indices)
          and not report["coverage_verified"] and not report["delivered"], "RELEASE")
    if routed:
        check(report["subjects"] == 1 and report["fields"] == len(indices)
              and not report["missing_fields"] and not report["approved"], "DRAFT")
    return result


def _manual(rows, manifest):
    """Select every input from the ordinary finish result and check its physical address."""
    original = _document()
    check(manifest["originals"] == {"r": asdict(original)}, "ORIGINAL")
    quarters = {}
    for j, c in enumerate(_COLUMNS):
        fields = {}
        for k, r in enumerate(rows):
            item = manifest["inputs"][j * len(rows) + k]
            cell = _cell(r, c)
            check(item == dict(record_ref="r", position=4 * r + j, cell=asdict(cell)), "LOCATION")
            fields[_FIELDS[r]] = dict(method="direct", unit=cell.unit, calculation_ref=None,
                                      inputs=[item])
        quarters[c.period_end] = dict(period_start=c.period_start, currency=c.currency, fields=fields,
                                      gaps={}, record_ref="r", latest_disclosed_at=original.disclosed_at,
                                      latest_available_at=original.available_at)
    return dict(batch_ref="b", scope=_SCOPE.copy(), issuer_ref=KEY.issuer_ref,
                originals=manifest["originals"], metric_map={}, quarters=quarters)


def _local_checks(draft):
    docs = _documents(draft["originals"], draft["issuer_ref"], instant(_AT))
    locations = _Locations(docs, draft["metric_map"])
    for end, q in draft["quarters"].items():
        for name, entry in q["fields"].items():
            _field(name, entry, locations, dict(q, period_end=end), q["period_start"])
    check(locations.used == docs.keys(), "UNUSED_ORIGINAL")


def compare(size, *, swap=False):
    check(size in (16, 32), "SELECTION")
    rows = range(0, 8, 32 // size)
    ordinary, routed = Counter(), Counter()
    expected = _manual(rows, _read(rows, ordinary, routed=False))
    packet = _read(rows, routed, routed=True)
    actual = packet.draft(0)
    check(canonical(actual) == canonical(expected), "DRAFT_DIFFERENCE")
    check(all(routed[k] == v for k, v in ordinary.items()), "PROVIDER_DRIFT")
    if swap:
        a, b = (actual["quarters"][KEY.period_end]["fields"][_FIELDS[r]]["inputs"][0]
                for r in rows[:2])
        a["position"], b["position"] = b["position"], a["position"]
    # Individually plausible positions can pass the existing local shape
    # checks. Only the new issued copy is compared with the frozen result.
    _local_checks(actual)
    matches = packet.compare(0, actual)
    check(matches is (not swap), "BINDING")
    # A locator has a receipt, the cell's physical position and all CellKey
    # components. This is a data volume, never seconds or measured effort.
    return dict(inputs=size, quarters=len(actual["quarters"]), originals=len(actual["originals"]),
                locator_components=size * (2 + len(asdict(KEY))), matches=matches,
                ordinary=ordinary, routed=routed)


if __name__ == "__main__":
    print(json.dumps([compare(size, swap=swap) for size in (16, 32) for swap in (False, True)],
                     sort_keys=True))
