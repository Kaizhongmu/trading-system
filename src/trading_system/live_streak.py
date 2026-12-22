"""LIVE-01 read-only forward-day accounting. No authorization, issuance or journal writes."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from math import fsum
import re

from .baseline import _number, _references
from .calibration import log_score
from .core import ET, canonical, check, digest, instant
from .run_policy import decision_ref
from .shadow import _FIRST, _controls, _safe, assess
from .shadow_journal import _GENESIS, _hash, _inspect
from .slots import HORIZON, slot_schedule
from .trading_clock import calendar_rows

_TARGETS = {"PART1": ("overnight", "close_to_close"), "PART2": ("return_6min_bps",)}
_INVALID = (ValueError, KeyError, TypeError, ArithmeticError, AttributeError, IndexError)


def _pin(value):
    return digest(canonical(value))


def registry_pin(plans):
    """For comparison to the independently locked object set. Never a signature."""
    return _pin(["LIVE-01", plans])


def registration(*, object_id, part, target, candidate_version, instrument_ids, baseline_versions,
                 first_day, locked_at, registration_ref, reviewer, producer, object_kind="MODEL",
                 aggregation="mean"):
    """Prepare a plan for external preregistration. Does not lock or verify it."""
    check(part in _TARGETS and target in _TARGETS[part] and object_kind in
          ("MODEL", "COLUMN", "RULE", "FACTOR") and aggregation in ("mean", "sum"), "LIVE_OBJECT")
    check(type(instrument_ids) is list and instrument_ids and len(set(instrument_ids)) == len(instrument_ids)
          and type(baseline_versions) is dict and set(baseline_versions) == set(_FIRST[part]), "LIVE_MASK")
    _references(object_id, reviewer, producer, registration_ref, candidate_version,
                *instrument_ids, *baseline_versions.values())
    check(len({producer.strip().casefold(), reviewer.strip().casefold(), "coordinator"}) == 3
          and all(v == v.strip() for v in (*instrument_ids, candidate_version, *baseline_versions.values()))
          and candidate_version not in baseline_versions.values(), "LIVE_ROLES")
    day = date.fromisoformat(first_day)
    session, = calendar_rows(day, day, available_at=locked_at)
    check(first_day == day.isoformat() and session["open_at"]
          and instant(locked_at) < instant(session["open_at"]), "LIVE_LOCK")
    return dict(object_id=object_id, part=part, target=target, candidate_version=candidate_version,
                instrument_ids=list(instrument_ids), baseline_versions=dict(baseline_versions),
                first_day=first_day, locked_at=locked_at, registration_ref=registration_ref,
                reviewer=reviewer, producer=producer, object_kind=object_kind, aggregation=aggregation,
                method_ref=decision_ref("R02" if part == "PART2" else "D129"))


def _plan(reg, days):
    key = _pin(reg)
    fields = ("part", "target", "aggregation", "locked_at", "registration_ref", "object_kind",
              "candidate_version")
    comparisons = {k: dict(version=v, audit_ref=_pin([key, k, "audit"]),
                          shadow_run_id=_pin([key, k, "run"]))
                   for k, v in reg["baseline_versions"].items()}
    result = dict({k: reg[k] for k in fields}, window_start=days[0], window_end=days[-1],
                  input_snapshot_ref=key, comparisons=comparisons,
                  control=dict(mode="FIRST_RELEASE", safe_mode="NO_PREDICTION",
                               baseline_set_ref=_pin(reg["baseline_versions"])))
    _controls(reg["part"], reg["candidate_version"], result["control"], comparisons)
    return result


def _series(days, present):
    current = longest = 0
    for day in days:
        current = current + 1 if day in present else 0
        longest = max(longest, current)
    return dict(total=len(present), current=current, longest=longest,
                dates=[d for d in days if d in present], missing=[d for d in days if d not in present])


def _grid(reg, session):
    if reg["part"] == "PART2":
        ends = slot_schedule(session, slot_minutes=2, as_of=session["close_at"])
    else:
        ends = [session["open_at" if reg["target"] == "overnight" else "close_at"]]
    return [(symbol, end) for end in ends for symbol in reg["instrument_ids"]]


def _receipt(record, reg, session, cutoff, pins):
    """Replay one exported Journal row against an externally authenticated chain anchor."""
    proof = record["journal"]
    seq, previous = proof["sequence"], proof["previous"]
    env, review = proof["envelope"], proof["payload"]
    check(set(proof) == {"sequence", "previous", "envelope", "payload"} and
          type(seq) is int and seq > 0 and re.fullmatch("[a-f0-9]{64}", previous)
          and (seq == 1) == (previous == _GENESIS), "JOURNAL_POSITION")
    body = canonical(dict(envelope=env, payload=review))
    head = _hash(seq, previous, body)
    check(head in pins and env["message_type"] == "communicate.review", "UNVERIFIED_RECEIPT")
    _inspect(env, review)
    _references(env["message_id"], env["run_id"], review["review_id"])
    check(env["producer"] == reg["reviewer"] == review["reviewer"]
          and env["consumer"] == "coordinator" and env["status"] == "READY"
          and env["calendar_version"] == session["calendar_version"]
          and env["versions"]["model"] == reg["candidate_version"]
          and env["versions"]["rules"] == env["versions"]["parameter"] == "LIVE-01"
          and env["parent_run_id"] is None and env["depends_on"] == []
          and not env["is_backfill"] and not env["missing_fields"] and not env["reason_codes"]
          and env["payload_ref"] == "local:" + env["snapshot_hash"]
          and review["subject"] == "research" and review["verdict"] == "accepted"
          and not review["missing_fields"] and not review["rework_scope"], "LIVE_REVIEW")
    released = _pin({k: v for k, v in record.items() if k != "journal"})
    check(review["released_ref"] == released and review["input_refs"] == env["input_snapshot_refs"]
          == [reg["registration_ref"], record["plan_digest"], record["input_snapshot_ref"],
              record["sample_set_ref"]] and released in review["evidence_refs"], "LIVE_BINDING")
    checked = instant(review["reviewed_at"])
    check(instant(session["close_at"]) <= instant(env["as_of"]) <= checked
          <= instant(env["generated_at"]) <= instant(env["ingested_at"])
          <= instant(env["available_at"]) <= instant(env["effective_from"]) <= cutoff
          and (env["valid_until"] is None or cutoff < instant(env["valid_until"])), "LIVE_CLOCK")
    return env, review, head


def _leg(reg, record, samples, name, version, session, pins):
    scores, issued = [], []
    first_cutoff = datetime.combine(date.fromisoformat(session["session_date"]) - timedelta(days=1),
                                    time(23, 59), ET)
    for sample in samples:
        leg = sample["candidate"] if name == "candidate" else sample["controls"][name]
        if leg is None:
            return None
        check(set(leg) == {"version", "mean_bps", "sigma_bps", "issued_at", "issue_ref",
                           "available_at", "ofi_mode"} and leg["version"] == version, "LEG_SCOPE")
        key = [record["plan_digest"], record["session_date"], record["sample_set_ref"],
               sample["instrument_id"], sample["end"], sample["input_ref"], name, leg]
        check(_pin(key) in pins, "ISSUE_PIN")
        stamp = instant(leg["issued_at"])
        check(instant(reg["locked_at"]) < stamp and instant(leg["available_at"]) <= stamp,
              "ISSUE_TIME")
        if reg["part"] == "PART1":
            check(first_cutoff <= stamp < instant(session["open_at"])
                  and leg["ofi_mode"] is None, "ISSUE_TIME")
        else:
            check(instant(sample["end"]) <= instant(leg["available_at"]) <= stamp
                  <= instant(sample["end"]) + timedelta(seconds=10)
                  and leg["ofi_mode"] in ("MISSING", "TRUE_OFI", "SIGNED_VOLUME_PROXY"), "ISSUE_GRID")
            if name == "ofi_only" and leg["ofi_mode"] != "TRUE_OFI":
                return None
        check(name not in ("zero_return", "zero_prediction", "previous_volatility")
              or leg["mean_bps"] == 0, "ZERO_CONTROL")
        scores.append(log_score(sample["actual_bps"], leg["mean_bps"], leg["sigma_bps"]))
        issued.append(stamp)
    score = fsum(scores) / (len(scores) if reg["aggregation"] == "mean" else 1)
    return dict(version=version, input_snapshot_ref=record["input_snapshot_ref"],
                sample_set_ref=record["sample_set_ref"], first_issued_at=min(issued).isoformat(),
                last_issued_at=max(issued).isoformat(), log_score_nats_day=_number(score))


def _day(record, reg, plan, session, cutoff, pins, used, issues, labels):
    check(set(record) == {"session_date", "plan_digest", "mode", "input_snapshot_ref",
                          "sample_set_ref", "samples", "journal", "safe_mode"}
          and record["mode"] == "prospective" and record["plan_digest"] == _pin(reg), "DAY_SCOPE")
    env, review, head = _receipt(record, reg, session, cutoff, pins)
    samples, day = record["samples"], record["session_date"]
    grid = _grid(reg, session)
    check(type(samples) is list and [(s["instrument_id"], s["end"]) for s in samples] == grid
          and record["sample_set_ref"] == _pin([reg["target"], grid])
          and record["input_snapshot_ref"] == _pin([day, [s["input_ref"] for s in samples]]),
          "SAMPLE_MASK")
    names = _FIRST[reg["part"]]
    outcomes, maturities = [], []
    day_issues, day_labels = {}, {}
    for sample in samples:
        check(set(sample) == {"instrument_id", "end", "input_ref", "actual_bps", "matured_at",
                              "outcome_ref", "candidate", "controls", "adjustment_version", "price_basis"}
              and sample["price_basis"] == "adjusted"
              and set(sample["controls"]) == set(names), "SAMPLE_SCOPE")
        _references(sample["input_ref"], sample["outcome_ref"], sample["adjustment_version"])
        symbol, end, source = sample["instrument_id"], sample["end"], sample["outcome_ref"]
        label = (symbol, end, reg["target"], sample["adjustment_version"],
                 sample["actual_bps"], instant(sample["matured_at"]))
        check(source not in day_labels and labels.get(source, label) == label, "REUSED_OUTCOME")
        day_labels[source] = label
        for name, leg in dict(sample["controls"], candidate=sample["candidate"]).items():
            if leg is not None:
                ref = leg["issue_ref"]
                _references(ref)
                binding = (day, symbol, end, reg["target"], name, sample["input_ref"], _pin(leg))
                check(ref not in day_issues and issues.get(ref, binding) == binding, "REUSED_ISSUE")
                day_issues[ref] = binding
        _number(sample["actual_bps"])
        outcome = instant(sample["end"])
        if reg["part"] == "PART2":
            outcome += HORIZON
        mature = instant(sample["matured_at"])
        check(outcome <= mature <= instant(env["as_of"]), "LABEL_CLOCK")
        outcomes.append(outcome)
        maturities.append(mature)
    unique = {head, env["message_id"], review["review_id"]}
    check(len(unique) == 3 and not used.intersection(unique), "DUPLICATE_REVIEW")
    legs, reasons = {}, []
    for name, version in dict(reg["baseline_versions"], candidate=reg["candidate_version"]).items():
        try:
            legs[name] = _leg(reg, record, samples, name, version, session, pins)
        except _INVALID:
            legs[name] = None
        if legs[name] is None:
            reasons.append("TRUE_OFI_UNAVAILABLE" if name == "ofi_only" else "UNAVAILABLE_" + name)
    candidate = legs.pop("candidate")
    mature = {k for k in names if legs[k] is not None}
    # Commit bindings only after checking the complete anchored day.
    issues.update(day_issues)
    labels.update(day_labels)
    used.update(unique)
    safety = record["safe_mode"]
    if safety is None:
        return None, mature, reasons + ["NO_SAFETY_RECEIPT"]
    try:
        _safe(safety, record["input_snapshot_ref"])
        check(_pin([record["plan_digest"], day, safety]) in pins
              and safety["receipt_ref"] not in used, "SAFETY_PIN")
    except _INVALID:
        return None, mature, reasons + ["INVALID_SAFETY_RECEIPT"]
    used.add(safety["receipt_ref"])
    if not candidate:
        return None, mature, reasons
    row = dict(session_date=day, plan_digest=_pin(plan), input_snapshot_ref=record["input_snapshot_ref"],
               sample_set_ref=record["sample_set_ref"], evaluation_ref=head,
               last_outcome_at=max(outcomes).isoformat(), matured_at=max(maturities).isoformat(),
               available_at=env["effective_from"], candidate=candidate, controls=legs, safe_mode=safety)
    if reg["part"] == "PART2":
        row["ofi_mode"] = "TRUE_OFI" if "ofi_only" in mature else "MISSING"
    return row, mature, reasons


def _object(reg, records, sessions, days, as_of, pins, used, verified, labels, issues):
    plan = _plan(reg, days) if days else None
    indexed, gaps, ledger = {}, {}, []
    for row in records:
        day = row.get("session_date")
        check(day in days and day not in indexed, "UNEXPECTED_OR_DUPLICATE_DAY")
        indexed[day] = row
    mature = {name: set() for name in _FIRST[reg["part"]]}
    paired = {name: set() for name in mature}
    calendar = {s["session_date"]: s for s in sessions}
    for day in days:
        if not verified or day not in indexed:
            gaps[day] = ["UNVERIFIED_REGISTRY" if not verified else "NO_REVIEWED_RECORD"]
            continue
        try:
            item, measured, reasons = _day(indexed[day], reg, plan, calendar[day],
                                           instant(as_of), pins, used, issues, labels)
        except _INVALID:
            gaps[day] = ["INVALID_DAY_EVIDENCE"]
            continue
        for name in measured:
            mature[name].add(day)
        if item:
            ledger.append(item)
            for name in measured:
                paired[name].add(day)
        if reasons:
            gaps[day] = reasons
    common = set(days).intersection(*paired.values())
    alert = False
    if days:
        args = [plan, ledger, sessions, as_of]
        result = assess(plan=plan, ledger=ledger, sessions=sessions, as_of=as_of,
                        verified_digest=_pin(args))
        check(common == set(days) - set(result["missing_sessions"]), "LIVE_RECONCILIATION")
        alert = result["shadow_alert"]
    return dict(part=reg["part"], target=reg["target"], candidate_version=reg["candidate_version"],
                expected_samples={d: len(_grid(reg, calendar[d])) for d in days},
                benchmarks={k: dict(version=reg["baseline_versions"][k], matured=_series(days, mature[k]),
                                    paired=_series(days, paired[k])) for k in mature},
                common=_series(days, common), reasons=gaps, shadow_alert=alert)


def summarize(*, plans, records, first_day, through, as_of, calendar_available_at,
              verified_pins=frozenset()):
    """Read externally verified evidence only. An unsealed registry receives zero credit."""
    now = instant(as_of)
    start, end = date.fromisoformat(first_day), date.fromisoformat(through)
    today = now.astimezone(ET).date()
    check(end <= today and (start <= end or end == today < start)
          and now <= datetime.now(timezone.utc)
          and instant(calendar_available_at) <= now, "LIVE_RANGE")
    check(type(plans) is dict and plans and type(records) is dict and set(records) <= set(plans)
          and isinstance(verified_pins, (set, frozenset)), "LIVE_REGISTRY")
    calendar = calendar_rows(start, end, available_at=calendar_available_at) if start <= end else []
    opened = [s for s in calendar if s["open_at"]]
    check(not calendar or opened and opened[0]["session_date"] == first_day, "FIRST_SESSION")
    days = [s["session_date"] for s in opened if instant(s["close_at"]) <= now]
    pending = [s["session_date"] for s in opened if instant(s["close_at"]) > now]
    sessions = [s for s in calendar if days and s["session_date"] <= days[-1]]
    verified = registry_pin(plans) in verified_pins
    used, objects, labels, issues = set(), {}, {}, {}
    for key, reg in sorted(plans.items()):
        inputs = {k: v for k, v in reg.items() if k != "method_ref"}
        check(reg == registration(**inputs) and reg["object_id"] == key and reg["first_day"] == first_day
              and instant(calendar_available_at) <= instant(reg["locked_at"]) <= now, "REGISTRATION")
        objects[key] = _object(reg, records.get(key, []), sessions, days, as_of,
                               verified_pins, used, verified, labels, issues)
    covered = {r["target"] for r in objects.values()}
    missing = [t for targets in _TARGETS.values() for t in targets if t not in covered]
    scope = "UNVERIFIED_REGISTRY" if not verified else "INCOMPLETE_REGISTRY" if missing else "COMPLETE"
    joint = set()
    if scope == "COMPLETE":
        joint = set(days).intersection(*(r["common"]["dates"] for r in objects.values()))
    reasons = {d: {k: r["reasons"][d] for k, r in objects.items() if d in r["reasons"]}
               for d in days if d not in joint}
    status = "NOT_STARTED" if start > end else "OPEN_SESSION" if pending else "CLOSED"
    return dict(first_day=first_day, through=through, as_of=as_of, closed=days, pending=pending,
                status=status,
                registry_digest=registry_pin(plans), registry_verified=verified, objects=objects,
                system=dict(_series(days, joint), reasons=reasons, status=scope, missing_targets=missing),
                production_changed=False, released=False)
