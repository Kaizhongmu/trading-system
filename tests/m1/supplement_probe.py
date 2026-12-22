"""Count submitted records in two anonymous second passes over the same work.

Run PYTHONPATH=src python3 -B -S tests/m1/supplement_probe.py. No actual
reviewer effort, source access, original hashing time or registration measured.
"""
import json

from trading_system.core import check
from trading_system.editorial_review import Answer, Approval, answer_digest

if __package__:
    from . import editorial_probe as probe
else:
    import editorial_probe as probe


SIGNED, RECEIVED = "2000-01-01T12:00:07Z", "2000-01-01T12:00:08Z"


def _case(case, planning=None):
    check(case in ("partial", "unsigned"), "PROBE_CASE")
    batch, _ = probe._read()
    originals = probe.ORIGINALS.copy() if planning is None else planning
    work = batch.editorial_work(probe._sheet(False), approved=probe._sheet(False),
                                originals=originals, as_of=probe.START)
    # Only the separate receipt at sheet row 1 is omitted by the planning-gap control.
    plan = tuple(t for t in probe.PLAN if planning is None or t[1] != (1,))
    check(tuple((t.field, t.positions) for t in work.tasks) == plan, "PROBE_PLAN")
    answers, checks = probe._answers(work.tasks, case)
    affected = probe.FAULTS[case][0]
    task, = (t for t in work.tasks if t.field == probe.T and t.positions == affected)
    if case == "partial":
        value, _ = probe._controls(probe.T, affected[0])
        answer = Answer(task, value, probe.LATE)
        extra = [answer]
    else:
        answer, = (a for a in answers if a.task is task)
        extra = []
    proof = Approval(task, answer_digest(answer), "private-supplement", SIGNED)
    return work, answers, checks, extra, [proof]


def _session(work, answers, checks, originals=None):
    return work.review_session(
        answers, approvals=checks, as_of=probe.END,
        originals=probe.ORIGINALS.copy() if originals is None else originals,
        content_cutoff=probe.START, registration_cutoff="2000-01-01T12:01:00Z",
        frozen_at="2000-01-01T12:02:00Z")


def _rows(result):
    return [result.for_request(i) for i in range(len(probe.SHEET))]


def _snapshot(work, answers, checks):
    return work.review(answers, approvals=checks, originals=probe.ORIGINALS.copy(),
                       as_of=RECEIVED)


def _delta_only(work, extra, approvals, case):
    # The original entry point always interprets its arguments as a full snapshot.
    try:
        result = _snapshot(work, extra, approvals)
    except ValueError as exc:
        check(case == "unsigned" and str(exc) == "ORPHAN_EDITORIAL_REVIEW", "PROBE_ORPHAN")
        return {"rejected": True}
    check(case == "partial" and result.summary()["gaps"] == {"NO_ANSWER": 18},
          "PROBE_SNAPSHOT_GAPS")
    for i, row in enumerate(_rows(result)):
        fields = {probe.T} if i in (0, 2, 4) else set()
        check(set(row["values"]) == set(row["reviews"]) == fields
              and set(row["gaps"]) == set(probe.SHEET[i][-2]) - fields
              and row["ready_at"] is None, "PROBE_SNAPSHOT_LOSS")
    return {"rejected": False, "checked_fields": result.summary()["checked_fields"]}


def compare(case):
    work, answers, checks, extra, approvals = _case(case)
    first = work.review(answers, approvals=checks, originals=probe.ORIGINALS.copy(),
                        as_of=probe.END)
    session = _session(work, answers, checks)
    previous = session.result
    expected = [probe._expected(i, probe.PLAN, case) for i in range(len(probe.SHEET))]
    check(_rows(first) == _rows(previous) == expected, "PROBE_INITIAL")
    item, = previous.open_items()
    check(item.positions == probe.FAULTS[case][0] and item.fields == (probe.T,)
          and item.reason == probe.FAULTS[case][2], "PROBE_SCOPE")

    delta_only = _delta_only(work, extra, approvals, case)
    all_answers, all_checks = answers + extra, checks + approvals
    full = _snapshot(work, all_answers, all_checks)
    current = session.supplement(extra, approvals=approvals, originals=probe.ORIGINALS.copy(),
                                 as_of=RECEIVED)
    check(current is session.result and current is not previous and not current.open_items()
          and _rows(previous) == expected and previous.open_items() == (item,), "PROBE_HISTORY")
    for i in range(len(expected)):
        row = probe._expected(i, probe.PLAN, "shared")
        if i in item.positions:
            row["reviews"][probe.T] = ("private-supplement", SIGNED)
            row["ready_at"] = SIGNED
        check(full.for_request(i) == row, "PROBE_FULL")
        if i in item.positions:
            row["ready_at"] = RECEIVED
        check(current.for_request(i) == row, "PROBE_SUPPLEMENT")
    check(current.summary() == full.summary(), "PROBE_TOTAL")
    return dict(initial_checked=first.summary()["checked_fields"], delta_only=delta_only,
                snapshot_answers=len(all_answers), snapshot_reviews=len(all_checks),
                supplement_answers=len(extra), supplement_reviews=len(approvals),
                originals_per_pass=len(probe.ORIGINALS), affected_rows=len(item.positions),
                **current.summary())


if __name__ == "__main__":
    print(json.dumps({case: compare(case) for case in ("partial", "unsigned")}, sort_keys=True))
