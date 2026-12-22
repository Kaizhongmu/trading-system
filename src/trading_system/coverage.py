"""Agent 3 technical source reconciliation. Never authorizes release."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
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
    inputs_hash: str
    evidence_hash: str
    history_refs: frozenset[str] = field(repr=False)
    delivery: tuple[dict, ...]
    quality: tuple[dict, ...]
    article_refs: frozenset[str]
    preview_refs: frozenset[str]
    evidence_refs: frozenset[str]
    frozen_at: str
    blockers: tuple[str, ...]
    _pin: str = field(repr=False)

    def _seal(self):
        return digest(canonical([
            self.run_id, self.as_of, self.target_session, self.list_version, self.windows_hash,
            self.inputs_hash, self.evidence_hash, sorted(self.history_refs), self.delivery,
            self.quality, sorted(self.article_refs), sorted(self.preview_refs),
            sorted(self.evidence_refs), self.frozen_at, self.blockers,
        ]))

    def intact(self):
        return self._pin == self._seal()

    @property
    def fingerprint(self):
        check(self.intact(), "COVERAGE_CHANGED")
        return self._pin

    @property
    def complete(self):
        return (self.intact() and bool(self.delivery) and not self.blockers
                and all(row["status"] == "complete" for row in self.delivery))


def _inputs_hash(ordered, allowed, scans, registrations):
    """Bind the ordered work and verified receipts without exporting search details."""
    plan, findings = [], []
    for f in ordered:
        outcome = asdict(f)
        plan.append((outcome.pop("target"), f.target in allowed))
        findings.append((f.target.origin, outcome))
    return digest(canonical(dict(
        plan=plan, findings=findings, scans=sorted(scans.items()),
        registrations=sorted((record, sorted(pins)) for record, pins in registrations.items()),
    )))


def _scan(receipt, scope):
    """Raw scan receipt and independent SHA-256 pin, supplied by the verifier."""
    if receipt is None:
        return None
    raw, pin = receipt
    sha = digest(raw)
    check(sha == pin, "SCAN_HASH")
    check(canonical(decode(raw)) == canonical(dict(scope, complete=True)), "SCAN_SCOPE")
    return sha


def _receipt_scope(f, outcomes):
    """The stated owner must be the actual read, including its fallback ancestry."""
    owner = outcomes.get(f.leader)
    check(owner is not None and owner.leader == f.leader
          and owner.state == f.state and owner.attempt == f.attempt
          and owner.record_ref == f.record_ref, "RECEIPT_GROUP")
    request = f.target.request()
    if owner is f:
        return
    check(request.key() == owner.target.request().key(), "RECEIPT_GROUP")
    a, b = f.target.fallback_for, owner.target.fallback_for
    check((a is None) == (b is None), "RECEIPT_GROUP")
    if a is not None and a != b:
        left, right = outcomes[a], outcomes[b]
        leader = outcomes.get(left.leader)
        check(leader is not None and leader.leader == left.leader == right.leader
              and leader.state == left.state == right.state == "gap"
              and leader.attempt == left.attempt == right.attempt
              and leader.reason == left.reason == right.reason
              and leader.target.request().key() == left.target.request().key()
              == right.target.request().key(), "RECEIPT_PARENT")


def _account(rows, registrations, evidence, run_id, as_of, verified):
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
                "TRANSIENT", "LOADING", "INTERRUPTED", "BINDING_REQUIRED", "DISCOVERY_REQUIRED",
                "INVALID_CLOCK", "FIELD_PERMISSION", "DOCUMENT_READ", "ORIGINAL_MISMATCH",
                "DOCUMENT_CONFLICT", "TABLE_INCOMPLETE"
            ) else f.state.upper()
            gaps.add(reason)
            continue
        check(f.attempt > 0 and isinstance(record, str) and record.strip() and not f.reason,
              "UNCONFIRMED_READ")
        check(f.leader and f.leader in leaders and owners.setdefault(record, f.leader) == f.leader
              and receipts.setdefault(f.leader, record) == record, "RECEIPT_GROUP")
        if record not in registrations:
            gaps.add("REGISTRATION_UNVERIFIED")
            continue
        if record in records:
            continue
        check(record not in verified, "CHANNEL_REUSE")
        # An empty, independently checked list is distinct from a missing registration.
        entries = registrations[record]
        check(isinstance(entries, Iterable)
              and not isinstance(entries, (str, bytes, bytearray, memoryview, Mapping)),
              "REGISTRATION_LIST")
        verified[record] = []
        records.add(record)
        for ref, env_hash, body_hash in entries:
            row = evidence.registration(ref, as_of)
            check((row["article_ref"], row["envelope_hash"], row["snapshot_hash"],
                   row["source_record_ref"], row["publisher"], row["channel"], row["run_id"])
                  == (ref, env_hash, body_hash, record, f.target.publisher, f.target.channel, run_id),
                  "REGISTRATION_SCOPE")
            verified[record].append((ref, env_hash, body_hash))
            refs.add(ref)
            if row["coverage"] != "complete" or row.get("complete") is not True:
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
    by_origin = {}
    for f in findings:
        check(type(f) is Finding and f.target == expected.get(f.target.origin)
              and f.target.origin not in by_origin, "FINDING_SCOPE")
        t = f.target
        by_origin[t.origin] = f
        check(f.state in {"queued", "active", "retry", "gap", "missing", "ambiguous",
                          "not_dispatched", "not_approved", "awaiting_registration"}
              and type(f.attempt) is int and f.attempt in (0, 1, 2), "INVALID_OUTCOME")
        check((t in allowed) == (f.state != "not_approved") and
              (t in allowed or (not f.attempt and f.record_ref is None)), "UNAPPROVED_READ")
    check(by_origin.keys() == expected.keys(), "MISSING_PLAN_ROWS")
    # The independent plan controls order even when receipts arrive out of order.
    ordered = tuple(by_origin[origin] for origin in expected)
    groups = {}
    for f in ordered:
        if f.target.fallback_for is not None:
            if f.attempt:
                parent = by_origin[f.target.fallback_for]
                check(parent.attempt and parent.state == "gap", "FALLBACK_PARENT")
            else:
                check(f.record_ref is None and f.state != "awaiting_registration",
                      "FALLBACK_NOT_ATTEMPTED")
        if f.state == "awaiting_registration":
            _receipt_scope(f, by_origin)
        groups.setdefault((f.target.publisher, f.target.channel), []).append(f)

    delivery, quality, blockers = [], [], set()
    verified, all_refs, scan_pins = {}, set(), {}
    for key, rows in groups.items():
        source, channel = key
        roles = {r.target.fallback_for is not None for r in rows}
        check(len(roles) == 1, "AMBIGUOUS_CHANNEL")
        fallback = roles.pop()
        tried = any(r.attempt > 0 for r in rows)
        if fallback and not tried:
            continue
        if fallback:
            rows = [r for r in rows if r.attempt > 0]
        refs, records, gaps = _account(rows, registrations, evidence, run_id, as_of, verified)
        check(not (all_refs & refs), "ARTICLE_RECOUNT")
        all_refs.update(refs)
        if tried:
            scope = dict(run_id=run_id, as_of=as_of, target_session=target_session,
                         list_version=list_version, windows_hash=window_hash,
                         publisher=source, channel=channel, fallback=fallback,
                         origins=sorted(r.target.origin for r in rows),
                         record_refs=sorted(records), article_refs=sorted(refs))
            scan_pins[key] = _scan(scans.get(key), scope)
            if scan_pins[key] is None:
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
    check(set(registrations) == verified.keys() and set(scans) <= scan_pins.keys(),
          "EXTRANEOUS_RECEIPT")
    check(len({(r["requested_source"], r["actual_channel"]) for r in delivery})
          == len(delivery), "AMBIGUOUS_PROJECTION")
    latest, eligible = set(), set()
    for ref in all_refs:
        # Previous revisions and pending items may count, never supply event direction.
        try:
            preview = evidence.preview(ref, as_of)
        except ValueError as exc:
            if str(exc) != "NO_BOUND_EVIDENCE":
                raise
        else:
            latest.add(ref)
            if preview["state"] == "evidence":
                eligible.add(ref)
    result = Result(
        run_id=run_id, as_of=as_of, target_session=target_session, list_version=list_version,
        windows_hash=window_hash, inputs_hash=_inputs_hash(ordered, allowed, scan_pins, verified),
        evidence_hash=evidence.fingerprint(as_of), history_refs=frozenset(evidence.history(as_of)),
        delivery=tuple(delivery), quality=tuple(quality), article_refs=frozenset(all_refs),
        preview_refs=frozenset(latest), evidence_refs=frozenset(eligible),
        frozen_at=evidence.freeze(as_of), blockers=tuple(sorted(blockers)), _pin="",
    )
    return replace(result, _pin=result._seal())
