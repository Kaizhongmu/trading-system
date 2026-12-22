"""Find requested historical cells in a verified local source. No financial values or I/O."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import re

from .core import ET, check, digest, instant
from .statement_index import CellKey, _day, _positions
from .triage import Target


@dataclass(frozen=True, repr=False)
class SourceDocument:
    """Independent document identity and time of availability for this research scope."""

    issuer_ref: str
    publisher: str
    channel: str
    target_ref: str
    version_ref: str
    state_ref: str
    sha256: str
    disclosed_at: str
    available_at: str

    def __post_init__(self):
        check(all(type(s) is str and s.strip() for s in vars(self).values())
              and self.channel != "apple_news" and re.fullmatch("[0-9a-f]{64}", self.sha256),
              "DOCUMENT_ID")
        check(instant(self.disclosed_at) <= instant(self.available_at), "DOCUMENT_CLOCK")


@dataclass(frozen=True, repr=False)
class FieldRequest:
    """One independently approved cell locator per original request."""

    target: Target
    document: SourceDocument
    cell: CellKey
    as_of: str

    def __post_init__(self):
        t, d = self.target, self.document
        check(type(t) is Target and type(d) is SourceDocument and type(self.cell) is CellKey
              and t.fallback_for is None and self.cell.issuer_ref == d.issuer_ref
              and (t.publisher, t.channel, t.target_ref, t.version_ref, t.state_ref) ==
                  (d.publisher, d.channel, d.target_ref, d.version_ref, d.state_ref),
              "DOCUMENT_SCOPE")
        check(_day(self.cell.period_end) <= instant(d.disclosed_at).astimezone(ET).date()
              and instant(d.available_at) <= instant(self.as_of), "FIELD_CLOCK")


def _authorize(targets, requests, approved):
    check(type(requests) in (list, tuple) and len(requests) == len(targets)
          and type(approved) in (list, tuple, frozenset, set) and len(approved) == len(targets)
          and all(type(r) is FieldRequest for r in (*requests, *approved)), "FIELD_PERMISSIONS")
    ordered = tuple(requests)
    doc, as_of = ordered[0].document, ordered[0].as_of
    check(set(ordered) == set(approved)
          and all(r.target == t and r.document == doc and instant(r.as_of) == instant(as_of)
                  for r, t in zip(ordered, targets)), "FIELD_PERMISSIONS")
    # Own the authorized metadata before either provider can change its inputs.
    doc = replace(doc)
    return doc, tuple(replace(r, target=replace(r.target), document=doc, cell=replace(r.cell))
                      for r in ordered)


@dataclass(frozen=True, repr=False)
class _FieldHit:
    request: FieldRequest
    record_ref: str
    position: int
    deadline: float


def _manifest(findings, hits, as_of, check_time):
    """Project only the still-reconciled subset. Never export a raw source or a value."""
    cutoff = instant(as_of)
    selected = {i: hits[i] for i, row in enumerate(findings)
                if i in hits and row.state == "awaiting_registration"
                and row.record_ref == hits[i].record_ref and row.target == hits[i].request.target}
    inputs, originals = {}, {}
    if selected:
        deadline = min(hit.deadline for hit in selected.values())
        check_time(deadline)
        for i, hit in selected.items():
            check(instant(hit.request.as_of) == cutoff, "FIELD_CUTOFF")
            inputs[i] = dict(record_ref=hit.record_ref, position=hit.position,
                             cell=asdict(hit.request.cell))
            if hit.record_ref not in originals:
                originals[hit.record_ref] = asdict(hit.request.document)
        check_time(deadline)
    return dict(inputs=inputs, originals=originals)


class _FieldFailure(Exception):
    """Fixed stage codes only. No provider details enter a receipt."""


def _inspect(positions, targets, requests, approved, read, extract, check_time, used, pin):
    """The two callbacks run under the live ticket. Never use an input as proof of itself."""
    stage = "FIELD_PERMISSION"
    try:
        check_time()
        doc, frozen = _authorize(targets, requests, approved)
        keys = tuple(r.cell for r in frozen)
        check_time()
        stage = "DOCUMENT_READ"
        observed = read(positions)
        check_time()
        check(type(observed) is tuple and len(observed) == 3, stage)
        actual, record, raw = observed
        stage = "ORIGINAL_MISMATCH"
        check(type(actual) is SourceDocument and actual == doc and type(record) is str
              and record.strip() and record not in used and type(raw) is bytes and raw
              and digest(raw) == doc.sha256, stage)
        check_time()
        # The original was independently verified. Consume this receipt even
        # when a later stage fails, just as for a regular receipt.
        used.add(record)
        stage = "DOCUMENT_CONFLICT"
        check(pin(doc.sha256), stage)
        check_time()
        stage = "TABLE_INCOMPLETE"
        cells = extract(raw)
        check_time()
        matches = _positions(keys, cells, check_time=check_time, require_rows=True)
        missing = tuple(i for i, hits in zip(positions, matches) if not hits)
        ambiguous = tuple(i for i, hits in zip(positions, matches) if len(hits) > 1)
        report = dict(status="inspected", positions=positions, matches=matches, missing=missing,
                      ambiguous=ambiguous, delivered=False, coverage_verified=False)
        unique = tuple((i, request, hits[0]) for i, request, hits in zip(positions, frozen, matches)
                       if len(hits) == 1)
        check_time()
        return doc, record, report, unique
    except Exception:
        raise _FieldFailure(stage) from None
