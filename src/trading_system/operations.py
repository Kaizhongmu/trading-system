"""Read-only coordination for closing a shadow run. Never schedules or releases."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from fractions import Fraction
from math import isfinite

from .core import ET, check, canonical, digest, instant, validate
from .sessions import validate_session
from .trading_clock import recorded_checkpoint


def _text(value):
    return type(value) is str and bool(value.strip())


def _number(value):
    check(type(value) in (int, float) and isfinite(value) and value >= 0, "BAD_MEASURE")
    return Fraction(str(value))


def _bind(receipt, *items):
    check(receipt == digest(canonical(items)), "EVIDENCE_MISMATCH")


# S46, S48, S50, S52, S59. Each slot includes any permitted retry.
def plan_night(*, now, session, weekly, prior_baseline_verified, agent3_reviewed,
               verified_digest, clock=None):
    """Budget maximum elapsed time only. An estimate never satisfies a dependency.

    Caller independently verifies the exact target calendar and prior receipts.
    Supply the recorded clock for RUN-01. Unversioned estimates are historical only.
    """
    inputs = [now, session, weekly, prior_baseline_verified, agent3_reviewed]
    if clock is not None:
        inputs.append(clock)
    _bind(verified_digest, *inputs)
    validate_session(session, now)
    check(session["session_type"] != "closed" and
          all(type(v) is bool for v in (weekly, prior_baseline_verified, agent3_reviewed)),
          "NIGHT_SCOPE")
    cut = instant(session["open_at"]) - timedelta(minutes=30)
    previous = date.fromisoformat(session["previous_session"])
    target = date.fromisoformat(session["session_date"])
    ordinary = target.weekday() in (1, 2, 3, 4) and previous + timedelta(days=1) == target
    cursor = instant(now)
    point = None
    if clock is not None or (target.year >= 2025 and "calendar_version" in session):
        point = recorded_checkpoint(session, clock, as_of=now, latest=True)
        check(not weekly or point.version == "friday", "WEEKLY_CHECKPOINT")
    elif ordinary and not weekly:
        earliest = datetime.combine(previous, time(23, 59), ET).astimezone(cursor.tzinfo)
        check(not agent3_reviewed or cursor >= earliest, "EARLY_REVIEW")
        cursor = max(cursor, earliest)
    tasks = []

    def add(task, minutes, depends):
        nonlocal cursor
        end = cursor + timedelta(minutes=minutes)
        tasks.append(dict(task=task, depends=depends, start=cursor.astimezone(ET).isoformat(),
                          deadline=end.astimezone(ET).isoformat(), retry_limit=1))
        cursor = end

    if not agent3_reviewed:
        add("agent3", 60, ("source_approval",))
        add("agent3_review", 10, ("two_increments", "quality"))
    if weekly:
        for task, dependency in (("clean", "agent3_review"), ("cohort", "clean"),
                                  ("baseline", "cohort"), ("response", "baseline")):
            add(task, 30, (dependency,))
        add("baseline_review", 10, ("baseline", "response"))
    revision = point is not None and point.version == "v2"
    add("premarket_snapshot", 3, ("agent3_review", "verified_v1") if revision
        else ("agent3_review",))
    add("daily_prior", 3, ("premarket_snapshot", "baseline_review"))
    add("prior_review", 10, ("daily_prior",))
    if point is None or point.version == "v1":
        add("learning", 30, ("prior_review",))
        add("training", 30, ("learning", "prior_review"))
        add("evaluation", 30, ("training",))
        add("shadow", 30, ("evaluation",))
    gaps = []
    if point is None and (weekly or not ordinary):
        gaps.append("R05_UNRESOLVED")
    if not weekly and not prior_baseline_verified:
        gaps.append("NO_REVIEWED_BASELINE")
    for task in tasks:
        deadline = instant(task["deadline"])
        task["fits"] = deadline < instant(session["open_at"]) if revision else deadline <= cut
    if not tasks[-1]["fits"]:
        gaps.append("DEFER_AT_OPEN" if revision else "DEFER_AT_RESERVE")
    return dict(schedule=tasks, checks_only_from=cut.astimezone(ET).isoformat(), gaps=gaps,
                first_deferred=next((r["task"] for r in tasks
                                     if not r["fits"]), None),
                fallback="VERIFIED_VERSION_OR_NO_PREDICTION" if gaps else None,
                notify=bool(gaps), dispatched=False)


def account_usage(receipts, *, verified_digest):
    """Incremental CPU totals only. Never sum shared-account percentage readings.

    A single record per attempt. Replayed identical receipts are idempotent.
    Scope, batch_night, actual incremental units and completeness are verified
    independently. No production budget or renewal is inferred from a reading.
    Only percentages in the same named usage window are comparable. A partial
    CPU count can establish a breach but cannot establish remaining capacity.
    """
    _bind(verified_digest, receipts)
    check(type(receipts) in (tuple, list), "USAGE_INPUT")
    records, first, nights = {}, {}, {}
    for row in receipts:
        validate("communicate.task", row)
        key = row["task_id"], row["attempt"]
        check(type(row["retry_limit"]) is int and type(row["timeout_ms"]) is int
              and _text(row["owner_role"]) and _text(row["budget_ref"])
              and all(map(_text, row["depends_on"] + row["input_versions"])), "USAGE_FIELDS")
        instant(row["deadline"])
        check(_text(key[0]) and type(key[1]) is int and row["action"] in ("complete", "cancel", "defer")
              and key[1] <= row["retry_limit"] + 1 <= 2, "USAGE_ATTEMPT")
        if key in records:
            check(canonical(records[key]) == canonical(row), "CONFLICTING_USAGE")
            continue
        records[key] = row
        identity = tuple(row[k] for k in ("batch_night", "input_versions", "depends_on",
                                          "budget_ref", "deadline", "owner_role", "timeout_ms",
                                          "retry_limit"))
        if key[1] == 1:
            first[key[0]] = identity
        else:
            check(first.get(key[0]) == identity and records[(key[0], 1)]["action"] != "complete",
                  "RETRY_DRIFT")
        nights.setdefault(row["batch_night"], []).append(row)

    def total(rows, cap):
        hours = [_number(r["cpu_core_hours"]) for r in rows if r["cpu_core_hours"] is not None]
        known = sum(hours)
        complete = bool(rows) and len(hours) == len(rows)
        windows, unassigned = {}, 0
        for row in rows:
            key = row["usage_window"]
            if not _text(key):
                unassigned += 1
                continue
            if row["usage_scope"] != "attributable" or row["usage_percent"] is None:
                windows[key] = None
            elif windows.setdefault(key, Fraction()) is not None:
                windows[key] += _number(row["usage_percent"])
        amounts = {k: None if v is None else float(v) for k, v in windows.items()}
        single = len(amounts) == 1 and not unassigned
        return dict(cpu_core_hours=float(known) if complete else None,
                    cpu_known_core_hours=float(known) if hours else None,
                    cpu_limit_reached=True if known >= cap else (False if complete else None),
                    usage_percent=next(iter(amounts.values())) if single else None,
                    usage_by_window=amounts, unwindowed_attempts=unassigned)

    return dict(attempts=len(records), nights={k: total(v, 4) for k, v in nights.items()},
                milestone=total(list(records.values()), 40),
                limits_pending=["S65", "S66"], resumed=False)


def fault_state(*, incidents, clearances, as_of, verified_digest):
    """Validate a complete, externally pinned fault journal in order.

    The reviewer establishes completeness at restart, scope, underlying
    recovery, approval identities and references. This function never
    operates the guard or unblocks an actual production process.
    """
    _bind(verified_digest, incidents, clearances, as_of)
    now = instant(as_of)
    check(type(incidents) in (tuple, list) and type(clearances) is dict, "FAULT_INPUT")
    current, used, owners = {}, set(), {}
    for row in incidents:
        validate("communicate.fault", row)
        key = row["incident_id"]
        prior = current.get(key)
        t = instant(row["detected_at"])
        check(_text(key) and t <= now and (row["notified_at"] is None or
              t <= instant(row["notified_at"]) <= now) and
              (row["last_valid_at"] is None or instant(row["last_valid_at"]) <= t)
              and all(map(_text, row["reason_codes"] + row["affected_refs"])), "FAULT_TIME")
        state = row["state"]
        tripped = row["was_tripped"]
        for field in ("recovery_ref", "mu_approval_ref"):
            ref = row[field]
            if ref is not None:
                check(owners.setdefault(ref.strip(), (key, field)) == (key, field),
                      "REUSED_CLEARANCE")
        if prior is not None:
            check(prior["state"] != "cleared" and
                  all(row[k] == prior[k] for k in ("scope", "detected_at", "affected_refs",
                      "reason_codes", "last_valid_at"))
                  and (prior["notified_at"] is None or row["notified_at"] == prior["notified_at"])
                  and (not prior["was_tripped"] or tripped), "FAULT_REPLACED")
            check(prior["state"] != "paused" or state not in ("gap", "degraded"),
                  "PAUSE_DOWNGRADE")
        check(state == "cleared" or tripped == (state in ("circuit_open", "awaiting_confirmation")),
              "FAULT_STATE")
        if state == "cleared":
            check(prior and prior["was_tripped"] == tripped, "UNKNOWN_CLEARANCE")
            check(prior["state"] != "paused" or row["notified_at"] is not None,
                  "MISSING_PAUSE_NOTICE")
            receipt = clearances.get(key)
            check(type(receipt) is dict and receipt.get("incident_id", key) == key,
                  "MISSING_CLEARANCE")
            recovery = row["recovery_ref"]
            recovered = instant(receipt.get("recovered_at"))
            check(_text(recovery) and recovery == receipt.get("recovery_ref")
                  and t <= recovered <= now, "RECOVERY_UNVERIFIED")
            mu = row["mu_approval_ref"]
            check(mu == receipt.get("mu_approval_ref"), "FAULT_CONFIRMATION")
            if tripped or mu is not None:
                check(_text(mu) and mu != recovery and
                      row["notified_at"] is not None and
                      max(instant(row["notified_at"]), recovered) <= instant(receipt.get("approved_at"))
                      <= now, "FAULT_CONFIRMATION")
            else:
                check(receipt.get("approved_at") is None, "FAULT_CONFIRMATION")
            used.add(key)
        current[key] = row
    check(set(clearances) == used, "UNBOUND_CLEARANCE")
    active = {k:r for k,r in current.items() if r["state"] != "cleared"}
    return dict(active=active, notify=tuple(k for k,r in active.items() if not r["notified_at"]),
                blocking=tuple(k for k,r in active.items() if r["state"] in
                               ("paused", "circuit_open", "awaiting_confirmation")),
                production_changed=False)


def latency_summary(*, session, expected, readings, as_of, verified_digest):
    """Compare observed end-to-end clocks against the independently expected slots.

    Each key is an opaque scheduled slot reference. The verifier fixes exclusions,
    same-session target, slot grid, instrument, lead time and required source set.
    Missing slots remain gaps. A stopped slot is never a successful forecast.
    """
    _bind(verified_digest, session, expected, readings, as_of)
    validate_session(session, as_of)
    check(session["session_type"] != "closed" and type(expected) is dict and
          type(readings) is dict and set(readings) <= set(expected), "LATENCY_SCOPE")
    opening, close = instant(session["open_at"]), instant(session["close_at"])
    now = instant(as_of)
    check(now >= close and all(map(_text, expected)), "LATENCY_DAY")
    alerts = dict(conversion=0, kernel=0, display=0)
    late = cancelled = stopped = forecasts = 0
    elapsed = []
    for key, stamp in expected.items():
        end = instant(stamp)
        check(opening < end and end + timedelta(minutes=6) <= close, "LATENCY_TAIL")
        if key not in readings:
            continue
        row = readings[key]
        check(row["kind"] in ("PREDICTION", "NO_PREDICTION") and
              instant(row["slot_end"]) == end, "LATENCY_GRID")
        at = instant(row["displayed_at"])
        check(end <= at <= now, "LATENCY_DISPLAY")
        duration = at - end
        elapsed.append(duration / timedelta(milliseconds=1))
        late += duration > timedelta(seconds=10)
        cancelled += duration >= timedelta(seconds=20)
        if row["kind"] == "NO_PREDICTION":
            stopped += 1
            continue
        converted, issued = instant(row["converted_at"]), instant(row["issued_at"])
        check(end <= converted <= issued <= at and duration <= timedelta(seconds=10),
              "LATE_PREDICTION")
        forecasts += 1
        alerts["conversion"] += converted - end > timedelta(seconds=7)
        alerts["kernel"] += issued - converted > timedelta(seconds=1)
        alerts["display"] += at - issued > timedelta(seconds=1)
    return dict(expected=len(expected), missing=len(expected) - len(readings),
                forecasts=forecasts, stopped=stopped, over_ten_seconds=late,
                at_least_twenty_seconds=cancelled, stage_warnings=alerts,
                worst_ms=max(elapsed, default=None), production_changed=False)
