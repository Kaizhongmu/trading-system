"""Agent 3 technical source reconciliation. Never authorizes release."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .core import canonical, check, decode, digest, instant
from .intake import EvidenceIndex
from .triage import Finding, _planned


@dataclass(frozen=True)
class Result:
    run_id: str
    as_of: str
    target_session: str
    list_version: str
    windows_hash: str
    delivery: tuple[dict, ...]
    quality: tuple[dict, ...]
    article_refs: frozenset[str]
    preview_refs: frozenset[str]
    evidence_refs: frozenset[str]
    frozen_at: str
    blockers: tuple[str, ...]
    _pin: str = field(repr=False)

    def intact(self):
        return self._pin == _seal(self.run_id, self.as_of, self.target_session, self.list_version,
                                  self.windows_hash, self.delivery, self.quality,
                                  self.article_refs, self.preview_refs, self.evidence_refs,
                                  self.frozen_at, self.blockers)

    @property
    def fingerprint(self):
        check(self.intact(), "COVERAGE_CHANGED")
        return self._pin

    @property
    def complete(self):
        return (self.intact() and bool(self.delivery) and not self.blockers
                and all(row["status"] == "complete" for row in self.delivery))


def _seal(run, cutoff, session, version, windows, delivery, quality, refs, preview,
          evidence_refs, frozen_at, blockers):
    return digest(canonical([run, cutoff, session, version, windows, delivery, quality,
                             sorted(refs), sorted(preview), sorted(evidence_refs), frozen_at, blockers]))


def _scan(receipt, scope):
    """Raw scan receipt and independent SHA-256 pin, supplied by the verifier."""
    if receipt is None:
        return False
    raw, pin = receipt
    check(digest(raw) == pin, "SCAN_HASH")
    check(canonical(decode(raw)) == canonical(dict(scope, complete=True)), "SCAN_SCOPE")
    return True


def _account(rows, registrations, evidence, run_id, as_of, used):
    refs, records, gaps = set(), set(), set()
    owners, receipts = {}, {}
    leaders = {f.target.origin for f in rows if f.target.origin == f.leader}
    for f in rows:
        record = f.record_ref
        if f.state != "awaiting_registration":
            check(record is None, "QUARANTINE")
            reason = f.reason if f.reason in (
                "AX_HALTED", "AX_MISMATCH", "SOURCE_TIMEOUT", "BATCH_TIMEOUT",
                "QUERY_ECHO", "NOT_FOUND", "PARTIAL", "UNAVAILABLE", "CHANGED",
                "TRANSIENT", "LOADING", "INTERRUPTED"
            ) else f.state.upper()
            gaps.add(reason)
            continue
        check(f.attempt > 0 and record and not f.reason, "UNCONFIRMED_READ")
        check(f.leader and f.leader in leaders and owners.setdefault(record, f.leader) == f.leader
              and receipts.setdefault(f.leader, record) == record, "RECEIPT_GROUP")
        if record not in registrations:
            gaps.add("REGISTRATION_UNVERIFIED")
            continue
        if record in records:
            continue
        check(record not in used, "CHANNEL_REUSE")
        used.add(record)
        records.add(record)
        for ref, env_hash, body_hash in registrations[record]:
            row = evidence.registration(ref, as_of)
            check((row["article_ref"], row["envelope_hash"], row["snapshot_hash"],
                   row["source_record_ref"], row["publisher"], row["channel"], row["run_id"])
                  == (ref, env_hash, body_hash, record, f.target.publisher, f.target.channel, run_id),
                  "REGISTRATION_SCOPE")
            refs.add(ref)
            if row["coverage"] != "complete":
                gaps.add("PARTIAL_ARTICLE")
    return refs, records, gaps


def reconcile_sources(findings, *, plan, approved, run_id, as_of, target_session,
                      list_version, coverage_windows, evidence, registrations, scans):
    """Project independent plan and final triage into quality and delivery rows.

    registrations maps each verified source record to (article_ref, envelope hash,
    payload hash) triples. A verified scan with no new items has an explicit empty
    tuple. scans maps (publisher, channel) to (original bytes, independent pin).
    Only reviewed receipts may be supplied. There is no implicit success path.
    """
    expected, allowed = _planned(plan), frozenset(approved)
    check(type(evidence) is EvidenceIndex, "EVIDENCE_INDEX")
    check(run_id.strip() and list_version.strip()
          and date.fromisoformat(target_session).isoformat() == target_session, "BATCH_SCOPE")
    windows = list(coverage_windows)
    check(windows and all(instant(w["start_at"]) <= instant(w["end_at"]) <= instant(as_of)
                          and w["scope"].strip() for w in windows), "COVERAGE_WINDOW")
    window_hash = digest(canonical(windows))
    groups, seen = {}, set()
    for f in findings:
        check(type(f) is Finding and f.target == expected.get(f.target.origin)
              and f.target.origin not in seen, "FINDING_SCOPE")
        t = f.target
        seen.add(t.origin)
        check(f.state in {"queued", "active", "retry", "gap", "missing", "ambiguous",
                          "not_dispatched", "not_approved", "awaiting_registration"}
              and type(f.attempt) is int and f.attempt in (0, 1, 2), "INVALID_OUTCOME")
        check((t in allowed) == (f.state != "not_approved") and
              (t in allowed or (not f.attempt and f.record_ref is None)), "UNAPPROVED_READ")
        groups.setdefault((t.publisher, t.channel), []).append(f)
    check(seen == set(expected), "MISSING_PLAN_ROWS")

    delivery, quality, blockers = [], [], set()
    used, all_refs, attempted = set(), set(), set()
    for key, rows in groups.items():
        source, channel = key
        roles = {r.target.fallback_for is not None for r in rows}
        check(len(roles) == 1, "AMBIGUOUS_CHANNEL")
        fallback = roles.pop()
        tried = any(r.attempt > 0 for r in rows)
        if fallback and not tried:
            check(all(r.record_ref is None and r.state != "awaiting_registration"
                      for r in rows), "FALLBACK_NOT_ATTEMPTED")
            continue
        if fallback:
            rows = [r for r in rows if r.attempt > 0]
        refs, records, gaps = _account(rows, registrations, evidence, run_id, as_of, used)
        check(not (all_refs & refs), "ARTICLE_RECOUNT")
        all_refs.update(refs)
        if tried:
            attempted.add(key)
            scope = dict(run_id=run_id, as_of=as_of, target_session=target_session,
                         list_version=list_version, windows_hash=window_hash,
                         publisher=source, channel=channel, fallback=fallback,
                         origins=sorted(r.target.origin for r in rows),
                         record_refs=sorted(records), article_refs=sorted(refs))
            if not _scan(scans.get(key), scope):
                gaps.add("SCAN_UNVERIFIED")
        else:
            gaps.add("NOT_ATTEMPTED")
        reasons = sorted(gaps)
        blockers.update(gaps)
        status = "complete" if not gaps else ("partial" if records else "unavailable")
        state = "covered" if status == "complete" else status
        if all(r.state == "not_approved" for r in rows):
            state = "not_approved"
        delivery.append(dict(requested_source=source, actual_channel=channel if tried else None,
                             status=status, article_count=len(refs), missing_reasons=reasons,
                             fallback=fallback))
        quality.append(dict(source_id=source, channel=channel, state=state,
                            count=len(refs), gap=",".join(reasons) or None))
    check(set(registrations) == used and set(scans) <= attempted, "EXTRANEOUS_RECEIPT")
    check(len({(r["requested_source"], r["actual_channel"]) for r in delivery})
          == len(delivery), "AMBIGUOUS_PROJECTION")
    latest, eligible = set(), set()
    for ref in all_refs:
        # Previous revisions and pending items may count, never supply event direction.
        try:
            evidence.preview(ref, as_of)
            latest.add(ref)
            evidence.require(ref, as_of)
        except ValueError as exc:
            if str(exc) not in ("NO_BOUND_EVIDENCE", "LEAD_ONLY"):
                raise
        else:
            eligible.add(ref)
    args = (run_id, as_of, target_session, list_version, window_hash, tuple(delivery),
            tuple(quality), frozenset(all_refs), frozenset(latest), frozenset(eligible),
            evidence.freeze(as_of), tuple(sorted(blockers)))
    return Result(*args, _seal(*args))
