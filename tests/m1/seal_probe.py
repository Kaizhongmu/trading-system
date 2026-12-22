"""Offline comparison of local locator release. Opaque bytes, no filings, amounts or I/O."""
from collections import Counter
from dataclasses import asdict, replace
import json

from trading_system.core import check, digest
from trading_system.search_batch import SearchBatch

if __package__:
    from .test_document_pin import OTHER
    from .test_statements import DOC, KEY, RAW, REQUEST, SECOND, TARGET
else:
    from test_document_pin import OTHER
    from test_statements import DOC, KEY, RAW, REQUEST, SECOND, TARGET


_Q = replace(SECOND, target=replace(SECOND.target, publisher="q"),
             document=replace(DOC, publisher="q", sha256=digest(OTHER)))
_ALIAS = replace(SECOND, target=replace(SECOND.target, origin="alias"))
_PURPOSE = replace(REQUEST, target=replace(TARGET, origin="next", state_ref="next"),
                   document=replace(DOC, state_ref="next"))
_MIRROR = replace(SECOND, target=replace(SECOND.target, publisher="q", state_ref="next"),
                  document=replace(DOC, publisher="q", state_ref="next"))
_A, _B = (replace(KEY, column_ref=c) for c in ("unused-a", "unused-b"))
_ROWS = (KEY, SECOND.cell, _A, _B)
_STREAMS = {"same": _ROWS, "swapped": (KEY, SECOND.cell, _B, _A),
            "repeated": (KEY, SECOND.cell, _A, _A)}
_CROSS = {"cross_same": _ROWS, "cross_swap": _STREAMS["swapped"],
          "cross_late": _STREAMS["repeated"]}
CASES = ("short", "staggered", "p_edge", "q_edge", "batch_edge", "rollback", *_STREAMS, *_CROSS)


def _sheet(case):
    records = (REQUEST, _ALIAS, _PURPOSE, _Q) if case in _STREAMS else (REQUEST, _Q)
    if case in _CROSS:
        records = (REQUEST, _MIRROR)
    return tuple(replace(r, target=replace(r.target), document=replace(r.document),
                         cell=replace(r.cell)) for r in records)


def _inputs(batch):
    try:
        return "complete", batch.field_inputs(as_of=REQUEST.as_of)
    except ValueError as exc:
        return str(exc), None


def _run(case, sealed):
    now = 200
    events, statuses, seals, frozen = [], [], [], []
    requests, approved = _sheet(case), _sheet(case)
    q = len(requests) - 1
    groups = ((0, 1), (2,), (3,)) if q == 3 else ((0,), (1,))
    scopes = (tuple(range(q)), (q,))
    tables = tuple(_STREAMS[case] if g == (2,) else _ROWS for g in groups)
    if case in _CROSS:
        tables = (_ROWS, _CROSS[case])
    options = dict(source_started={"p": 1, "q": 150}, batch_started=0, source_seconds=300,
                   batch_seconds=280 if case == "batch_edge" else 3600, retries=1, clock=lambda: now)
    if sealed:
        from trading_system.field_review import FieldReview
        from trading_system.statement_stream import TablePin, table_digest

        pins = tuple(TablePin(approved[g[0]].document, "full-v1", len(cells), table_digest(cells))
                     for g, cells in zip(groups, tables))
        batch = FieldReview(requests, approved=approved, tables=pins, batch_ref="b",
                            as_of=REQUEST.as_of, **options)
        check(batch.sources() == scopes, "SOURCE_SCOPE")
    else:
        batch = SearchBatch.from_sheet(tuple(r.target for r in requests),
                                       approved=tuple(r.target for r in approved),
                                       ax_window_ref=None, ax_tab_ref=None, **options)

    for positions, cells in zip(groups, tables):
        index = positions[0]
        raw = OTHER if index == q and case not in _CROSS else RAW
        if index == q:
            now = 320 if case in ("staggered", "p_edge", "q_edge", "cross_late") else 250
        step = batch.take() if sealed else batch.take(ax=False)
        check(step and step.positions == positions and batch.ready(step), "ORIGINAL_STEP")

        def read(actual):
            check(actual == positions, "ORIGINAL_REQUESTS")
            events.append(("read", actual))
            return replace(requests[index].document), f"receipt-{index}", raw

        def extract(data):
            check(raw == data, "RAW_BYTES")
            events.append(("extract", index))

            def stream():
                for row in cells:
                    events.append(("row", index, row))
                    yield replace(row)
                events.append(("end", index))
            return stream()

        if sealed:
            report = batch.inspect_fields(step, read=read, extract=extract)
            check("receipt-" not in json.dumps(report) and "matches" not in report
                  and not report["coverage_verified"] and not report["delivered"], "EARLY_LOCATOR")
        else:
            report = batch.inspect_fields(step, requests=tuple(requests[i] for i in positions),
                                          approved=tuple(approved[i] for i in positions),
                                          read=read, extract=extract)
        statuses.append(report["status"])
        if positions[-1] not in (q - 1, q):
            continue
        if (index == q and case == "q_edge") or (index != q and case == "p_edge"):
            now = 450 if index == q else 301
        if sealed:
            seal = batch.seal_source(scopes[1] if index == q else scopes[0])
            check("receipt-" not in json.dumps(seal) and "inputs" not in seal, "EARLY_MANIFEST")
            seals.append(seal["status"])
            frozen.append(seal["sealed"])
        elif index != q:
            check(_inputs(batch) == ("FIELD_PENDING", None), "EARLY_RELEASE")

    if case == "rollback":
        now -= 1
    if case == "batch_edge":
        now = 280
    if sealed:
        report, manifest = batch.finish()
        check("receipt-" not in json.dumps(report) and not report["coverage_verified"]
              and not report["delivered"] and report["released"] == (len(manifest["inputs"])
              if manifest else 0) and report["withheld"] + report["released"] == len(requests),
              "FINAL_COUNTS")
        status = report["status"]
    else:
        status, manifest = _inputs(batch)
    counts = Counter(e[0] for e in events)
    check(counts["read"] == counts["extract"] == counts["end"] == len(groups)
          and counts["row"] == sum(map(len, tables)), "STREAM_VISITS")
    result = dict(counts, status=status, inspections=statuses,
                  positions=tuple(manifest["inputs"]) if manifest else (),
                  originals=len(manifest["originals"]) if manifest else 0)
    if sealed:
        result["seals"] = seals
        result["frozen"] = frozen
    else:
        result["early"] = "FIELD_PENDING"
    return result, manifest, events


def _expected(case, positions):
    requests = _sheet(case)
    inputs, originals = {}, {}
    for i in positions:
        # Only the first pair in a multi-use case shares its original read.
        ref = "receipt-0" if case in _STREAMS and i == 1 else f"receipt-{i}"
        r = requests[i]
        inputs[i] = dict(record_ref=ref, position=_ROWS.index(r.cell), cell=asdict(r.cell))
        originals[ref] = asdict(r.document)
    return dict(inputs=inputs, originals=originals)


def compare(case):
    check(case in CASES, "UNKNOWN_CASE")
    old, before, events = _run(case, False)
    new, after, actual = _run(case, True)
    check(events == actual, "PROVIDER_DRIFT")
    for report, manifest in ((old, before), (new, after)):
        if report["status"] == "complete":
            check(manifest == _expected(case, report["positions"]), "MANIFEST")
        else:
            check(manifest is None, "PREFIX")
    if case in ("short", "same", "cross_same"):
        check(before == after, "CHANGED_LOCATOR")
    return dict(original=old, sealed=new)


if __name__ == "__main__":
    print(json.dumps({case: compare(case) for case in CASES}, sort_keys=True))
