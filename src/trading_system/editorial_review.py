"""Reconcile independently reviewed fields. No external service, message or publication."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import NamedTuple

from .core import canonical, check, digest, instant
from .editorial import FieldTask, _text


class Body(NamedTuple):
    """A summary with separately grounded facts and attributed opinions."""
    summary: str
    facts: tuple[str, ...]
    attributed_opinions: tuple[tuple[str, str], ...]

    @property
    def claim_type(self):
        if self.facts:
            return "mixed" if self.attributed_opinions else "fact"
        return "opinion"

    def __repr__(self):
        return "<local body fields>"


@dataclass(frozen=True, repr=False)
class Answer:
    task: FieldTask
    value: object
    completed_at: str


@dataclass(frozen=True, repr=False)
class Approval:
    """Supplied separately by the reviewer after checking original, meaning and scope."""
    task: FieldTask
    answer_sha256: str
    review_ref: str
    reviewed_at: str


class _Verified(NamedTuple):
    """Internal snapshot. The caller keeps its own editable input records."""
    task: FieldTask
    answer_sha256: str
    review_ref: str
    reviewed_at: str

    def __repr__(self):
        return "<local verified field>"


def _valid(field, value):
    if field == "translated_title":
        return _text(value)
    if field == "domains":
        return (type(value) is tuple and bool(value) and all(map(_text, value))
                and len(set(value)) == len(value))
    return (field == "body" and type(value) is Body and _text(value.summary)
            and type(value.facts) is tuple and all(map(_text, value.facts))
            and type(value.attributed_opinions) is tuple
            and bool(value.facts or value.attributed_opinions)
            and all(type(pair) is tuple and len(pair) == 2 and all(map(_text, pair))
                    for pair in value.attributed_opinions))


def answer_digest(answer):
    """Content pin for comparison. The pin itself does not establish independent approval."""
    check(type(answer) is Answer and type(answer.task) is FieldTask
          and _text(answer.completed_at) and _valid(answer.task.field, answer.value),
          "EDITORIAL_ANSWER")
    return digest(canonical([answer.task, answer.completed_at, answer.value]))


def _index(items, kind, live):
    check(type(items) in (tuple, list), "EDITORIAL_OUTPUT")
    result = {}
    for item in items:
        check(type(item) is kind and type(item.task) is FieldTask and id(item.task) in live
              and item.task not in result, "EDITORIAL_TASK")
        result[item.task] = item
    return result


def _problem(task, answer, approval, start, end):
    if answer is None:
        return "NO_ANSWER"
    if not _valid(task.field, answer.value):
        return "INVALID_FIELD"
    # A missing signature is actionable only for a timely answer. Inspect
    # even unsigned results, without weakening source or field precedence.
    try:
        if not _text(answer.completed_at) or not start <= instant(answer.completed_at) <= end:
            return "REVIEW_CLOCK"
    except ValueError:
        return "REVIEW_CLOCK"
    if approval is None:
        return "AWAITING_REVIEW"
    if (not _text(approval.review_ref) or not _text(approval.answer_sha256)
            or not _text(approval.reviewed_at)):
        return "INVALID_REVIEW"
    if approval.answer_sha256 != answer_digest(answer):
        return "REVIEW_MISMATCH"
    try:
        if start <= instant(answer.completed_at) <= instant(approval.reviewed_at) <= end:
            return None
    except ValueError:
        pass
    return "REVIEW_CLOCK"


class _Results:
    """Trusted operator projects one application at a time, never a whole sibling group."""

    def __init__(self, rows, tasks, outputs, proofs, end):
        self._rows, self._tasks = rows, tasks
        self._outputs = tuple(outputs)
        self._proofs = tuple(tuple(p) for p in proofs)
        self._end = end

    def open_items(self):
        """Only the local coordinator may see affected sheet positions. No retry permission."""
        from .editorial_gaps import _open_items
        return _open_items(self._rows, self._tasks, self._outputs)

    def check_drafts(self, drafts, *, approvals, originals, history, content_cutoff,
                     registration_cutoff, frozen_at):
        """Compare locally to pinned, independently checked proposals. No transfer."""
        from .draft_checks import _check
        return _check(self, drafts, approvals, originals, history,
                      content_cutoff, registration_cutoff, frozen_at)

    def __getstate__(self):
        raise TypeError("LOCAL_EDITORIAL_RESULTS")

    def for_request(self, position):
        check(type(position) is int and 0 <= position < len(self._outputs), "EDITORIAL_POSITION")
        row = self._outputs[position]
        return {k: v.copy() if type(v) is dict else v for k, v in row.items()}

    def summary(self):
        return dict(requests=len(self._outputs),
                    by_status=dict(Counter(r["status"] for r in self._outputs)),
                    checked_fields=sum(len(r["values"]) for r in self._outputs),
                    gaps=dict(Counter(v for r in self._outputs for v in r["gaps"].values())),
                    registered=False, delivered=False)


def _review(rows, tasks, gaps, answers, approvals, as_of):
    start, end = instant(rows[0].as_of), instant(as_of)
    check(start <= end, "EDITORIAL_REVIEW_CLOCK")
    live = {id(t) for t in tasks}
    supplied = _index(answers, Answer, live)
    verified = _index(approvals, Approval, live)
    check(verified.keys() <= supplied.keys(), "ORPHAN_EDITORIAL_REVIEW")
    results = [dict(values={}, gaps={}, reviews={}, ready_at=None, registered=False, delivered=False)
               for _ in rows]
    proofs = [[] for _ in rows]
    for i, row in enumerate(rows):
        if row.source.key in gaps:
            results[i]["gaps"].update(dict.fromkeys(row.fields, gaps[row.source.key]))
    for task in tasks:
        answer, approval = supplied.get(task), verified.get(task)
        # The task handle is immutable and unique to this plan. Copy all
        # caller-owned fields before checking them and retain only that copy.
        proof = None if approval is None else _Verified(
            task, approval.answer_sha256, approval.review_ref, approval.reviewed_at)
        issue = _problem(task, answer, proof, start, end)
        for i in task.positions:
            out = results[i]
            if task.field in out["gaps"]:
                continue
            if issue:
                out["gaps"][task.field] = issue
            else:
                proofs[i].append(proof)
                out["values"][task.field] = answer.value
                out["reviews"][task.field] = (proof.review_ref, proof.reviewed_at)
    for row, out in zip(rows, results):
        check(out["values"].keys() | out["gaps"].keys() == set(row.fields), "EDITORIAL_PARTITION")
        if out["gaps"]:
            out["status"] = "incomplete"
            continue
        # This is availability for further local checks only, never an event timestamp.
        out["ready_at"] = max((time for _, time in out["reviews"].values()), key=instant)
        if row.source.time_precision != "exact":
            out["status"] = "pending_time"
        elif row.source.level != "body":
            out["status"] = "lead"
        elif not {"domains", "body"} <= out["values"].keys():
            out["status"] = "partial_scope"
        else:
            out["status"] = "checked_fields"
    return _Results(rows, tasks, results, proofs, end)
