"""Compare an already reviewed request with an independently pinned draft.

Operates entirely inside the Skill1 process. No registration, message, retry,
or statement about completeness of the source or authenticity of signatures.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import re
from typing import NamedTuple, Optional

from .core import check, instant
from .draft_fields import Metadata, _fields, _material, _metadata, _timing
from .draft_original import check_history, load_original
from .editorial import EditorialRequest, _copy, _data, _source_gaps, _text
from .editorial_review import Approval


@dataclass(frozen=True, repr=False)
class DraftPin:
    """From the independent, current review. One per editorial sheet position."""

    position: int
    request: EditorialRequest
    article_id: str
    revision: int
    sha256: str
    previous: tuple[str, ...]
    metadata: Metadata
    reviews: tuple[Approval, ...]
    basis_ref: str
    authorized_at: str
    checked_at: str
    content_cutoff: str
    registration_cutoff: str
    valid_until: Optional[str] = None


class Comparison(NamedTuple):
    """Only local issue codes and column names, never data or reusable proof."""
    status: str
    differences: tuple[str, ...] = ()


class _Report:
    def __init__(self, comparisons):
        self._items = tuple(comparisons)

    def for_request(self, position):
        check(type(position) is int and 0 <= position < len(self._items), "DRAFT_POSITION")
        return self._items[position]

    def summary(self):
        return dict(requests=len(self._items),
                    by_status=dict(Counter(r.status for r in self._items)),
                    differences=dict(Counter(k for r in self._items for k in r.differences)),
                    registered=False, delivered=False, coverage_verified=False)


def _hash(value):
    return _text(value) and re.fullmatch("[0-9a-f]{64}", value) is not None


def _bound(pin, i, row):
    if (type(pin) is not DraftPin or type(pin.position) is not int or pin.position != i
            or type(pin.request) is not EditorialRequest or not _text(pin.article_id)
            or any(c in pin.article_id for c in "/\\\0") or not _text(pin.basis_ref)
            or type(pin.revision) is not int or pin.revision < 1 or not _hash(pin.sha256)
            or type(pin.previous) is not tuple or len(pin.previous) != pin.revision - 1
            or not all(map(_hash, pin.previous)) or type(pin.metadata) is not Metadata):
        return False
    try:
        return _copy(pin.request) == row
    except (ValueError, TypeError, AttributeError):
        return False


def _reviewed(expected, proposed):
    # Each approval binds the full task, result digest, review and review time.
    # A matching text projection or a fresh task with equal fields is insufficient.
    if type(proposed) is not tuple or len(expected) != len(proposed):
        return False
    by_id = {id(p.task): p for p in expected}
    for current in proposed:
        if type(current) is not Approval:
            return False
        try:
            record = _data(current, Approval)
        except ValueError:
            return False
        task = record["task"]
        prior = by_id.pop(id(task), None)
        if prior is None or task is not prior.task:
            return False
        for key in ("answer_sha256", "review_ref", "reviewed_at"):
            value = record[key]
            if not _text(value) or value != getattr(prior, key):
                return False
    return not by_id


def _permissions(pin, row, content, cutoff, freeze):
    try:
        return (instant(pin.content_cutoff) == content and instant(pin.registration_cutoff) == cutoff
                and instant(pin.authorized_at) <= instant(row.as_of) <= instant(pin.checked_at) <= freeze
                and (pin.valid_until is None or freeze < instant(pin.valid_until)))
    except ValueError:
        return False


def _conflicts(rows, pins, drafts, bound):
    """Group only for contradictions, never for pooling permissions or answers."""
    by_article, by_material, known = {}, {}, {}
    disputed = set()
    for i, (row, pin, raw) in enumerate(zip(rows, pins, drafts)):
        if not bound[i]:
            continue
        key = row.source.key
        name = pin.article_id
        # Only the current proposal at this cutoff. Earlier editions must
        # appear in the independently supplied history, not as new candidates.
        binding = (key, pin.revision, pin.sha256, pin.previous)
        if by_article.setdefault(name, binding) != binding:
            disputed.add(name)
        previous = by_material.setdefault(key, name)
        if previous != name:
            disputed.update((name, previous))
        if type(raw) is bytes and known.setdefault(name, raw) != raw:
            disputed.add(name)
    return disputed


def _original(pin, raw, history):
    prior = history.get(pin.article_id)
    if type(prior) is not tuple or len(prior) != len(pin.previous):
        raise ValueError("DRAFT_HISTORY")
    current = load_original(raw, sha256=pin.sha256, article_id=pin.article_id, revision=pin.revision)
    try:
        previous = tuple(load_original(data, sha256=sha, article_id=pin.article_id, revision=i)
                         for i, (data, sha) in enumerate(zip(prior, pin.previous), 1))
    except ValueError:
        raise ValueError("DRAFT_HISTORY") from None
    check_history(current, previous)
    return current


def _compare(row, request, out, proofs, pin, content, cutoff):
    try:
        different = (_material(row, request.source) + _metadata(row, pin.metadata)
                     + _fields(row, request, out["values"]))
        if different:
            return Comparison("FIELD_CONFLICT", different)
        problem = _timing(row, request.source, proofs, content, cutoff, instant(pin.checked_at),
                          reviewed_ready=out["ready_at"])
    except (TypeError, ValueError):
        return Comparison("DRAFT_BASIS")
    if problem:
        return Comparison(problem)
    return _state(row, out["status"])


def _state(row, status):
    # These states are still subject to the ordinary intake and relationship checks.
    if row["admission"] == "pending" or row["duplicate_of"] is not None:
        return Comparison("PENDING")
    if row["admission"] == "lead":
        return Comparison("LEAD")
    if row["coverage"] != "complete" or row["missing_fields"]:
        return Comparison("PARTIAL")
    if status != "checked_fields":
        return Comparison("INSUFFICIENT_SCOPE")
    return Comparison("FIELDS_MATCH")


def _check(results, drafts, approvals, originals, history, content_cutoff,
           registration_cutoff, frozen_at):
    rows = results._rows
    check(type(history) is dict and type(approvals) in (tuple, list)
          and type(drafts) in (tuple, list) and len(drafts) == len(rows) == len(approvals),
          "DRAFT_SHEET")
    clocks = content_cutoff, registration_cutoff, frozen_at
    check(all(map(_text, clocks)), "DRAFT_CUTOFF")
    content, cutoff, freeze = map(instant, clocks)
    check(content <= cutoff <= freeze and results._end <= freeze, "DRAFT_CUTOFF")
    check(results._deadlines is None or results._deadlines == (content, cutoff, freeze),
          "DRAFT_CUTOFF")
    pins, drafts = tuple(approvals), tuple(drafts)
    gaps = _source_gaps({r.source.key: r.source for r in rows}, originals)
    bound = tuple(_bound(p, i, rows[i]) for i, p in enumerate(pins))
    conflicts = _conflicts(rows, pins, drafts, bound)
    # After the conflict scan, an exact draft with its complete chain can
    # be decoded once. All row-level comparisons and permissions stay separate.
    loaded = {}

    def one(i, request):
        pin, raw, out = pins[i], drafts[i], results._outputs[i]
        if request.source.key in gaps:
            return Comparison(gaps[request.source.key])
        if out["gaps"]:
            return Comparison("INCOMPLETE", tuple(out["gaps"]))
        if not bound[i]:
            return Comparison("NO_BASIS" if pin is None else "DRAFT_BASIS")
        if pin.article_id in conflicts:
            return Comparison("DRAFT_CONFLICT")
        if instant(request.source.available_at) > content:
            return Comparison("LATE_SOURCE")
        if not _permissions(pin, request, content, cutoff, freeze):
            return Comparison("DRAFT_CLOCK")
        proofs = results._proofs[i]
        if not _reviewed(proofs, pin.reviews):
            return Comparison("REVIEW_CONFLICT")
        if raw is None:
            return Comparison("NO_DRAFT")
        if type(raw) is not bytes:
            return Comparison("DRAFT_ORIGINAL")
        if pin.article_id not in loaded:
            try:
                loaded[pin.article_id] = _original(pin, raw, history)
            except ValueError as exc:
                reason = "DRAFT_HISTORY" if str(exc) == "DRAFT_HISTORY" else "DRAFT_ORIGINAL"
                loaded[pin.article_id] = Comparison(reason)
        current = loaded[pin.article_id]
        if type(current) is Comparison:
            return current
        return _compare(current, request, out, proofs, pin, content, cutoff)

    return _Report(one(i, row) for i, row in enumerate(rows))
