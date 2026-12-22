"""Local read provenance for editorial review. Never reconstruct a receipt from a request."""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Optional

from .collection import Attempt, ReadGroup, ReadRequest, Ticket, _number
from .core import check
from .triage import Finding, Target, _planned


@dataclass(frozen=True, repr=False)
class ReadPin:
    position: int
    target: Target
    leader: str
    attempt: int
    record_ref: str
    observed_version: Optional[str]


def _ledger(history):
    attempts, receipts = {}, set()
    for i, entry in enumerate(history):
        check(type(entry) is Attempt and type(entry.ticket) is Ticket, "EDITORIAL_HISTORY")
        group = entry.ticket.group
        check(type(group) is ReadGroup and type(group.requests) is tuple and group.requests
              and all(type(r) is ReadRequest for r in group.requests), "EDITORIAL_HISTORY")
        attempts.setdefault(group.request.origin, []).append((i, entry))
        # A quarantined record also takes its number out of circulation.
        record = entry.record_ref
        if record is not None:
            check(type(record) is str and record.strip() and record not in receipts,
                  "EDITORIAL_RECEIPT")
            receipts.add(record)
    return attempts


def _check_group(rows, attempts, *, success):
    """Tie every alias to the original ordered ticket, including any earlier retry."""
    owner = rows[0]
    check(owner.leader == owner.target.origin and len(attempts) in (1, 2)
          and all(type(f.attempt) is int and f.attempt == len(attempts)
                  and (f.state, f.reason, f.record_ref) == (owner.state, owner.reason, owner.record_ref)
                  for f in rows), "EDITORIAL_GROUP")
    requests = tuple(f.target.request() for f in rows)
    check(len({r.key() for r in requests}) == 1, "EDITORIAL_GROUP")
    last = attempts[-1][1]
    for number, (_, entry) in enumerate(attempts, 1):
        t = entry.ticket
        check(t.group.requests == requests and type(t.attempt) is int and t.attempt == number
              and all(_number(v) for v in (t.started, entry.ended, t.deadline))
              and t.started <= entry.ended < t.deadline, "EDITORIAL_HISTORY")
    if len(attempts) == 2:
        first = attempts[0][1]
        check(first.status == "retry" and first.reason in
              ("LOADING", "INTERRUPTED", "TRANSIENT", "QUERY_ECHO")
              and first.record_ref is None and first.ended <= last.ticket.started
              and first.ticket.deadline == last.ticket.deadline and
              (first.observed_version is None or first.observed_version == last.observed_version),
              "EDITORIAL_RETRY")
    if success:
        version = last.observed_version
        check(last.status == "read" and owner.reason is last.reason is None
              and last.record_ref is not None and last.record_ref == owner.record_ref
              and last.ticket.stage == ("open" if requests[0].ax else "read")
              and (version is None or type(version) is str and version.strip())
              and (requests[0].version_ref is None or requests[0].version_ref == version),
              "EDITORIAL_RECEIPT")
    else:
        check(owner.state == last.status == "gap" and owner.reason == last.reason
              and last.reason and last.reason not in ("DOCUMENT_CONFLICT", "INVALID_CLOCK",
                                                       "SOURCE_TIMEOUT", "BATCH_TIMEOUT")
              and owner.record_ref is None, "EDITORIAL_PARENT")


def _confirmed(findings, history):
    """Only called with this batch's final checkpoint and private attempt history."""
    findings = tuple(findings)
    check(all(type(f) is Finding and type(f.target) is Target for f in findings), "EDITORIAL_ROWS")
    _planned(f.target for f in findings)
    rows = {f.target.origin: f for f in findings}
    groups, successes = {}, set()
    for f in findings:
        check(f.reason != "INVALID_CLOCK", "INVALID_CLOCK")
        check(f.state not in ("queued", "active", "retry"), "EDITORIAL_PENDING")
        if f.leader is not None:
            groups.setdefault(f.leader, []).append(f)
        if f.state == "awaiting_registration":
            check(f.leader in rows, "EDITORIAL_GROUP")
            successes.add(f.leader)
        else:
            check(f.record_ref is None, "EDITORIAL_RECEIPT")

    ledger = _ledger(history)
    checked_parents = set()
    for leader in successes:
        members = groups[leader]
        attempts = ledger.get(leader, ())
        _check_group(members, attempts, success=True)
        # A shared backup can refer to different aliases of one failed primary.
        backups = [f.target.fallback_for for f in members if f.target.fallback_for is not None]
        if backups:
            parents = {rows[o].leader for o in backups}
            check(len(backups) == len(members) and len(parents) == 1, "EDITORIAL_PARENT")
            parent = parents.pop()
            check(parent in groups, "EDITORIAL_PARENT")
            prior = ledger.get(parent, ())
            if parent not in checked_parents:
                _check_group(groups[parent], prior, success=False)
                checked_parents.add(parent)
            i, gap = prior[-1]
            j, start = attempts[0]
            check(i < j and gap.ended <= start.ticket.started
                  and gap.ticket.deadline == start.ticket.deadline, "EDITORIAL_PARENT")

    return {i: ReadPin(i, replace(f.target), f.leader, f.attempt, f.record_ref,
                       ledger[f.leader][-1][1].observed_version)
            for i, f in enumerate(findings) if f.state == "awaiting_registration"}
