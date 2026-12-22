"""Meter low-frequency subscription work. No provider client, prompts or trading path."""
from __future__ import annotations

import re

from .core import canonical, check, digest, instant
from .live_book import append, read
from .shadow_exchange import timestamp


ROLES = ("agent1", "agent2", "agent3", "learning_agent")
SCHEDULES = ("nightly", "periodic")
_REASONS = ("SOURCE_REVIEW", "REVISION_CONFLICT", "RETRY_AFTER_PARTIAL_READ",
            "EVIDENCE_EXPANSION", "CONTEXT_GROWTH", "EXTRACTION_FAILURE")
_COUNTS = {"input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens"}
_MISSING = ("HOST_NOT_EXPOSED", "TURN_AGGREGATE_ONLY", "INTERRUPTED")
_FIELDS = {
    "call_start": {"role", "schedule", "call", "baseline", "provider", "remaining_week_pct"},
    "call_gap": {"call", "role", "schedule", "observed_at", "unit", "calls", "usage", "baseline", "reason"},
    "call_finish": {"call", "usage", "total", "over", "missing_reason"},
    "meter_note": {"call", "reason", "evidence_digest"},
}


def _identifier(x):
    check(type(x) is str and re.fullmatch(r"[a-f0-9]{64}", x), "CALL_DIGEST")
    return x


def _scope(role, schedule):
    check(role in ROLES and schedule in SCHEDULES, "JUDGMENT_ONLY")


def _count(n):
    check(type(n) is int and n >= 0, "TOKEN_COUNT")
    return n


def _meter(usage):
    check(type(usage) is dict and {"input_tokens", "output_tokens"} <= set(usage)
          <= _COUNTS, "TOKEN_FIELDS")
    for value in usage.values():
        _count(value)
    check(usage.get("cached_input_tokens", 0) <= usage["input_tokens"]
          and usage.get("reasoning_output_tokens", 0) <= usage["output_tokens"],
          "TOKEN_SUBTOTAL")
    return usage["input_tokens"] + usage["output_tokens"]


def register(root, *, anchor, role, schedule, work_digest, estimated_tokens,
             remaining_week_pct, subscription=True):
    """Log before an intended low-frequency invocation. Each attempt needs a distinct ID."""
    _scope(role, schedule)
    check(subscription is True and type(remaining_week_pct) in (int, float)
          and 5 < remaining_week_pct <= 100, "DISPATCH_STOP")
    check(_count(estimated_tokens) > 0, "TOKEN_BASELINE")
    ref = _identifier(work_digest)
    check(ref not in _calls(root, anchor), "CALL_REPEAT")
    data = dict(role=role, schedule=schedule, call=ref, baseline=estimated_tokens,
                provider="subscription", remaining_week_pct=remaining_week_pct)
    return append(root, anchor=anchor, kind="call_start", identity=ref, data=data)


def _calls(root, anchor):
    calls = {}
    for row in read(root, anchor=anchor):
        kind, data = row["kind"], row["data"]
        if kind not in _FIELDS:
            continue
        check(set(data) == _FIELDS[kind], "CALL_SHAPE")
        call = _identifier(data["call"])
        check(row["key"] == digest(canonical([kind, call])), "CALL_KEY")
        if kind in ("call_start", "call_gap"):
            check(call not in calls, "CALL_REPEAT")
            _scope(data["role"], data["schedule"])
            if kind == "call_start":
                check(data["provider"] == "subscription" and _count(data["baseline"]) > 0
                      and type(data["remaining_week_pct"]) in (float, int)
                      and 5 < data["remaining_week_pct"] <= 100, "CALL_START")
            else:
                check(data["unit"] == "batch" and data["calls"] is None
                      and data["baseline"] is None and data["usage"] is None
                      and data["reason"] == "HOST_NOT_EXPOSED"
                      and instant(data["observed_at"]) <= instant(row["recorded_at"]),
                      "CALL_GAP")
            calls[call] = dict(start=data, recorded_at=row["recorded_at"],
                               gap=kind == "call_gap", finish=None, note=None)
            continue
        check(call in calls and not calls[call]["gap"], "MISSING_REGISTRATION")
        info = calls[call]
        if kind == "call_finish":
            check(info["finish"] is None, "CALL_REPEAT")
            n = None if data["usage"] is None else _meter(data["usage"])
            check((n is None and data["missing_reason"] in _MISSING) or
                  (n is not None and type(data["total"]) is int and
                   data["missing_reason"] is None), "METER_CONFLICT")
            check(data["total"] == n and data["over"] is
                  (None if n is None else n > 2 * info["start"]["baseline"]), "CALL_TOTAL")
            info["finish"] = data
        else:
            check(info["finish"] and info["finish"]["over"] and info["note"] is None and
                  data["reason"] in _REASONS, "CALL_NOTE")
            _identifier(data["evidence_digest"])
            info["note"] = data
    return calls


def finish(root, *, anchor, work_digest, usage, missing_reason=None):
    """Only usage for exactly one call. Tool requests and turn aggregates are not calls."""
    ref = _identifier(work_digest)
    calls = _calls(root, anchor)
    check(ref in calls and not calls[ref]["gap"] and calls[ref]["finish"] is None,
          "NO_OPEN_CALL")
    if usage is None:
        check(missing_reason in _MISSING, "METER_GAP")
        n = over = None
    else:
        check(missing_reason is None, "METER_CONFLICT")
        n = _meter(usage)
        over = n > 2 * calls[ref]["start"]["baseline"]
    data = dict(call=ref, usage=usage, total=n, over=over, missing_reason=missing_reason)
    return append(root, anchor=anchor, kind="call_finish", identity=ref, data=data)


def explain(root, *, anchor, work_digest, reason, evidence_digest):
    """Keep the explanation separate so no count is lost while investigating an excess."""
    ref = _identifier(work_digest)
    info = _calls(root, anchor).get(ref)
    check(info and info["finish"] and info["finish"]["over"] and info["note"] is None
          and reason in _REASONS, "CALL_NOTE")
    data = dict(call=ref, reason=reason, evidence_digest=_identifier(evidence_digest))
    return append(root, anchor=anchor, kind="meter_note", identity=ref, data=data)


def report_gap(root, *, anchor, role, schedule, run_digest, observed_at):
    """Prior external batch with no individual telemetry. Never fabricate call counts."""
    _scope(role, schedule)
    ref = _identifier(run_digest)
    check(ref not in _calls(root, anchor) and instant(observed_at) <= instant(timestamp()),
          "CALL_GAP")
    data = dict(call=ref, role=role, schedule=schedule, observed_at=observed_at,
                unit="batch", calls=None, usage=None, baseline=None,
                reason="HOST_NOT_EXPOSED")
    return append(root, anchor=anchor, kind="call_gap", identity=ref, data=data)


def audit_usage(root, *, anchor):
    calls = _calls(root, anchor)
    open_items, gaps, missing, excess, counted = [], [], [], [], []
    for k, item in calls.items():
        if item["gap"]:
            gaps.append(k)
        elif not item["finish"]:
            open_items.append(k)
        elif item["finish"]["total"] is None:
            missing.append(k)
        else:
            counted.append(item["finish"]["total"])
            if item["finish"]["over"] and not item["note"]:
                excess.append(k)
    complete = bool(calls) and not (gaps or open_items or missing or excess)
    return dict(registered_calls=len(calls) - len(gaps), measured_calls=len(counted),
                measured_subtotal=sum(counted) if counted else None,
                all_tokens=sum(counted) if complete else None,
                unmetered_batches=gaps, still_open=open_items, unmetered_calls=missing,
                needs_ledger_reason=excess, complete=complete)
