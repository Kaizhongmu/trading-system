"""Anonymous controls from actual SearchBatch steps to per-request field results.

Run PYTHONPATH=src python3 -B -S tests/m1/editorial_probe.py. No source access,
model, substantive approval, registration, or measurement of operator time.
"""
from collections import Counter
from dataclasses import replace
import json

from trading_system.core import canonical, check, digest
from trading_system.editorial import EditorialRequest, Material
from trading_system.editorial_review import Answer, Approval, Body
from trading_system.search_batch import SearchBatch

if __package__:
    from .test_editorial_reads import WEB, SECOND, receipt
    from .test_statements import RAW
else:
    from test_editorial_reads import WEB, SECOND, receipt
    from test_statements import RAW


T, D, B = "translated_title", "domains", "body"
ALL = (T, D, B)
START, FINISH, TITLE, DOMAINS, BODY, END, LATE = (
    f"2000-01-01T12:00:0{i}Z" for i in range(7))
REVIEWED = {T: TITLE, D: DOMAINS, B: BODY}
FIRST, OTHER = "private-first", "private-other"
# Equal bytes across two distinct receipts. Two originals within the first.
ORIGINALS = {(FIRST, "x"): RAW, (FIRST, "y"): RAW + b"2", (OTHER, "x"): RAW}
TARGETS = (WEB, SECOND, *(replace(WEB, origin=o) for o in "cdef"))

# Reading position, article, method, permission, requested fields, full-result status.
# The editorial order intentionally differs from the original reading order.
SHEET = (
    (2, "x", "m", "p", (T, D), "partial_scope"),
    (1, "x", "m", "p", ALL, "checked_fields"),
    (0, "x", "m", "p", ALL, "checked_fields"),
    (0, "y", "m", "p", ALL, "pending_time"),
    (3, "x", "m", "p", (T, B), "partial_scope"),
    (4, "x", "other", "p", ALL, "checked_fields"),
    (5, "x", "m", "other", ALL, "checked_fields"),
    (2, "y", "m", "p", (T, D), "pending_time"),
)
# Hand-listed physical tasks. Method, permission, article and receipt each
# independently prevent sharing. No call to the planner produces this list.
PLAN = (
    (T, (0, 2, 4)), (D, (0, 2)),
    (T, (1,)), (D, (1,)), (B, (1,)), (B, (2, 4)),
    (T, (3, 7)), (D, (3, 7)), (B, (3,)),
    (T, (5,)), (D, (5,)), (B, (5,)),
    (T, (6,)), (D, (6,)), (B, (6,)),
)
FAULTS = {
    "missing": ((3, 7), ALL, "NO_ORIGINAL"),
    "changed": ((0, 2, 4, 5, 6), ALL, "ORIGINAL_MISMATCH"),
    "partial": ((0, 2, 4), (T,), "NO_ANSWER"),
    "blank": ((3, 7), (D,), "INVALID_FIELD"),
    "unsigned": ((5,), (T,), "AWAITING_REVIEW"),
    "blank_review": ((6,), (T,), "INVALID_REVIEW"),
    "stale": ((2, 4), (B,), "REVIEW_MISMATCH"),
    "late": ((0, 2), (D,), "REVIEW_CLOCK"),
}


def _read():
    batch = SearchBatch.from_sheet(
        TARGETS, approved=tuple(map(replace, TARGETS)), batch_ref="batch", source_started={"p": 10},
        batch_started=0, source_seconds=300, batch_seconds=3600, retries=1,
        ax_window_ref=None, ax_tab_ref=None, clock=lambda: 11)
    observed = []

    def read(ref):
        observed.append(ref)
        return receipt(ref)

    for positions, ref in (((0, 2, 3, 4, 5), FIRST), ((1,), OTHER)):
        step = batch.take(ax=False)
        check(step.positions == positions and step.stage == "read", "PROBE_READ_ORDER")
        batch.advance(step, observe=lambda: read(ref))
    findings, report = batch.checkpoint()
    check(observed == [FIRST, OTHER] and report["read_groups"] == len(observed)
          and report["by_request"] == {"awaiting_registration": len(TARGETS)}
          and not report["delivered"] and not report["coverage_verified"], "PROBE_READ_COUNT")
    check(tuple(f.record_ref for f in findings) == (FIRST, OTHER, FIRST, FIRST, FIRST, FIRST),
          "PROBE_RECEIPT")
    return batch, len(observed)


def _sheet(separate):
    rows = []
    for i, (position, article, method, permission, fields, _) in enumerate(SHEET):
        owner, record = ("b", OTHER) if position == 1 else ("a", FIRST)
        original = ORIGINALS[record, article]
        precision, published = ("exact", START) if article == "x" else ("unknown", None)
        src = Material("batch", owner, 1, record, article, "p", "web", "x", "v", "s", "h",
                       digest(original), "body", precision, published, START, START)
        rows.append(EditorialRequest(position, TARGETS[position], src, START, method,
                                     str(i) if separate else permission, fields))
    return rows


def _controls(field, owner):
    # Changing processing permissions changes the individual review references,
    # but not the expected field at any original position.
    label = (0, 1, 0, 3, 0, 5, 6, 3)[owner]
    marker = f"private-{field}-{label}"
    value = {T: marker, D: (marker,), B: Body(marker, ("f",), (("s", "o"),))}[field]
    return value, (f"ref-{field}-{owner}", REVIEWED[field])


def _answers(tasks, case):
    answers, reviews = [], []
    for task in tasks:
        field, owner = task.field, task.positions[0]
        if case == "partial" and (field, owner) == (T, 0):
            continue
        value, (ref, at) = _controls(field, owner)
        pin = digest(canonical([task, FINISH, value]))
        if case == "blank" and (field, owner) == (D, 3):
            value += ("\u3000",)
        if case == "stale" and (field, owner) == (B, 2):
            value = value._replace(summary="z")
        if case == "late" and (field, owner) == (D, 0):
            at = LATE
        answers.append(Answer(task, value, FINISH))
        if case == "unsigned" and (field, owner) == (T, 5):
            continue
        if case == "blank_review" and (field, owner) == (T, 6):
            ref = "\u3000"
        reviews.append(Approval(task, pin, ref, at))
    return answers[::-1], reviews


def _expected(i, plan, case):
    """Check one request independently, including exactly which reviews it gets."""
    failed, affected, reason = FAULTS.get(case, ((), (), None))
    fields, status = SHEET[i][-2:]
    values, gaps, reviews = {}, {}, {}
    for field in fields:
        if i in failed and field in affected:
            gaps[field] = reason
        else:
            owner, = (positions[0] for f, positions in plan if field == f and i in positions)
            values[field] = _controls(field, i)[0]
            reviews[field] = _controls(field, owner)[1]
    return dict(values=values, gaps=gaps, reviews=reviews, registered=False, delivered=False,
                status="incomplete" if gaps else status,
                ready_at=None if gaps else max(REVIEWED[k] for k in fields))


def compare(case="shared"):
    check(case in ("shared", "separate") or case in FAULTS, "PROBE_CASE")
    batch, receipts = _read()
    start, final = ORIGINALS.copy(), ORIGINALS.copy()
    plan = PLAN
    if case == "separate":
        plan = tuple((field, (i,)) for i, row in enumerate(SHEET) for field in row[-2])
    if case == "missing":
        del start[FIRST, "y"]  # Restore it at review. The initial hold must remain.
        plan = tuple(t for t in PLAN if t[1][0] != 3)
    if case == "changed":
        final[FIRST, "x"] += b" "
    rows = _sheet(case == "separate")
    work = batch.editorial_work(rows, approved=_sheet(case == "separate"), originals=start, as_of=START)
    check(tuple((t.field, t.positions) for t in work.tasks) == plan, "PROBE_FIELD_ROUTES")
    counts = work.summary()
    check(counts == dict(requests=len(SHEET), originals=len(ORIGINALS), requested_fields=21,
                         held_fields=5 if case == "missing" else 0, planned_fields=len(plan),
                         by_field=dict(Counter(f for f, _ in plan)),
                         original_gaps={"NO_ORIGINAL": 1} if case == "missing" else {},
                         registered=False, delivered=False), "PROBE_TASK_COUNT")
    answers, reviews = _answers(work.tasks, case)
    result = work.review(answers, approvals=reviews, originals=final, as_of=END)
    expected = [_expected(i, plan, case) for i in range(len(SHEET))]
    for i, row in enumerate(expected):
        check(result.for_request(i) == row, "PROBE_PER_REQUEST")
    check(result.summary() == dict(
        requests=len(expected), by_status=dict(Counter(r["status"] for r in expected)),
        checked_fields=sum(len(r["values"]) for r in expected),
        gaps=dict(Counter(v for r in expected for v in r["gaps"].values())),
        registered=False, delivered=False), "PROBE_RESULT_COUNT")
    return dict(read_requests=len(TARGETS), receipts=receipts, supplied_originals=len(start),
                **(counts | result.summary()))


if __name__ == "__main__":
    print(json.dumps({case: compare(case) for case in ("shared", "separate", *FAULTS)}, sort_keys=True))
