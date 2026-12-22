"""M6 read-only shadow accounting. No scheduler, deployment or release authority."""
from __future__ import annotations

from datetime import timedelta
from fractions import Fraction

from .baseline import _number, _references
from .core import canonical, check, digest, instant, validate
from .sessions import trading_days
from .slots import HORIZON, MINUTE
from .training import shadow_deterioration

_FIRST = {
    "PART1": ("zero_return", "previous_volatility", "market_beta"),
    "PART2": ("zero_prediction", "market_beta", "ofi_only"),
}


def _controls(part, candidate, control, comparisons):
    check(part in _FIRST and type(comparisons) is dict, "SHADOW_PART")
    _references(candidate)
    if control["mode"] == "STABLE":
        names = ("stable",)
        check(set(comparisons) == set(names)
              and comparisons["stable"]["version"] == control["version"], "STABLE_VERSION")
    else:
        names = _FIRST[part]
        check(control["mode"] == "FIRST_RELEASE" and control["safe_mode"] == "NO_PREDICTION"
              and set(comparisons) == set(names), "FIRST_CONTROLS")
        _references(control["baseline_set_ref"])
    for field in ("version", "shadow_run_id", "audit_ref"):
        values = [comparisons[name][field] for name in names]
        _references(*values)
        if field == "version":
            check(candidate not in values, "SHADOW_SELF_COMPARISON")
        else:
            check(len(set(values)) == len(values), "SHADOW_REPORT_ID")
    return names


def _index(days, ledger, plan_digest):
    entries, inputs, samples, evaluations = {}, set(), set(), set()
    for item in ledger:
        day = item["session_date"]
        check(day in days and day not in entries, "SHADOW_DAY")
        check(item["plan_digest"] == plan_digest, "SHADOW_PLAN")
        ref, sample = item["input_snapshot_ref"], item["sample_set_ref"]
        _references(ref, sample, item["evaluation_ref"])
        check(ref not in inputs and sample not in samples, "REUSED_SESSION")
        check(item["evaluation_ref"] not in evaluations, "REUSED_EVALUATION")
        evaluations.add(item["evaluation_ref"])
        inputs.add(ref)
        samples.add(sample)
        entries[day] = item
    return entries


def _timeline(locked, first, last, opening, close, outcome, mature, available, cutoff, part):
    check(locked < first <= last < outcome <= mature <= available <= cutoff
          and opening <= outcome <= close <= cutoff, "SHADOW_CLOCK")
    check(last < opening if part == "PART1" else first > opening, "SHADOW_ISSUE")
    if part == "PART2":
        # The independent verifier checks each exact slot width. All permitted
        # widths are whole minutes and share the six-minute horizon.
        final_end = outcome - HORIZON
        check(first >= opening + MINUTE and not (final_end - opening) % MINUTE
              and final_end <= last <= final_end + timedelta(seconds=10)
              and (first - opening) % MINUTE <= timedelta(seconds=10), "SHADOW_GRID")


def _leg(leg, version, item, part, locked, opening, close, cutoff):
    check(leg["version"] == version and leg["input_snapshot_ref"] == item["input_snapshot_ref"]
          and leg["sample_set_ref"] == item["sample_set_ref"], "SHADOW_PAIR")
    _timeline(locked, instant(leg["first_issued_at"]), instant(leg["last_issued_at"]),
              opening, close, instant(item["last_outcome_at"]), instant(item["matured_at"]),
              instant(item["available_at"]), cutoff, part)
    return _number(leg["log_score_nats_day"])


def _safe(receipt, snapshot):
    check(type(receipt) is dict and set(receipt) == {"kind", "input_snapshot_ref", "receipt_ref"}
          and receipt["kind"] == "NO_PREDICTION" and receipt["input_snapshot_ref"] == snapshot,
          "SHADOW_SAFE_MODE")
    _references(receipt["receipt_ref"])


def _true_ofi(mode, present):
    check(mode in ("TRUE_OFI", "MISSING", "SIGNED_VOLUME_PROXY"), "SHADOW_FLOW_MODE")
    check(mode == "TRUE_OFI" or not present, "PROXY_AS_OFI")
    return mode == "TRUE_OFI"


def _difference(candidate, control):
    return Fraction(str(_number(candidate))) - Fraction(str(_number(control)))


def _paired(observations, *, no_ofi):
    result = shadow_deterioration(observations)
    test, alarm = result["test"], result["shadow_alert"]
    if test["status"] == "MEASURED":
        scores = dict(paired_sessions=test["paired_sessions"],
                      mean_log_score_delta_nats_day=test["mean"], t=test["t"], rollback_alarm=alarm)
    else:
        reason = ("TRUE_OFI_UNAVAILABLE" if no_ofi and not result["window"]
                  else test["reason"])
        scores = dict(status="UNAVAILABLE", reason=reason)
    return scores, alarm, result["window"], list(result["missing"])


def _report(plan, name, days, deltas, entries, no_ofi):
    scores, alarm, window, missing = _paired(deltas.items(), no_ofi=no_ofi)
    refs = [entries[d]["evaluation_ref"] for d in days if deltas[d] is not None]
    link = plan["comparisons"][name]
    count = len(days) - len(missing)
    reason = ("S39_SHADOW_DETERIORATION" if alarm else
              scores.get("reason") or ("DURATION_ONLY" if count >= 10 else "SHORT_WINDOW"))
    report = dict(shadow_run_id=link["shadow_run_id"], object_kind=plan["object_kind"],
                  candidate_version=plan["candidate_version"], control=dict(plan["control"]),
                  input_snapshot_ref=plan["input_snapshot_ref"], audit_ref=link["audit_ref"],
                  window_start=days[0], window_end=days[-1], effective_sessions=count,
                  missing_sessions=missing, evaluation_refs=refs,
                  paired_scores=scores, shadow_action="ALERT" if alarm else "CONTINUE",
                  reason=reason, production_changed=False)
    validate("predictions.shadow", report)
    return report, window


def assess(*, plan, ledger, sessions, as_of, verified_digest):
    """Validate one preregistered object, target and daily score aggregation.

    Independent review must authenticate the original locked plan, stable version
    or baseline registry and safety receipts, point-in-time calendar, inputs,
    per-observation issue/label clocks, identical sample masks, exclusions and
    Gaussian daily aggregates. A hash only pins reviewed bytes, not authenticity.
    Bind canonical [plan, ledger, sessions, as_of] and each day to digest(canonical(plan)).

    plan specifies part, target, aggregation (mean/sum), locked_at, registration_ref,
    window_start/end (open dates), object_kind, candidate_version, control and a
    preallocated input_snapshot_ref for the window. comparisons maps each named
    control to version, shadow_run_id and audit_ref. Distinct reports never pool
    benchmarks. First release uses the corresponding three evaluation names.

    ledger is a sequence of completed days. Each has session_date, plan_digest,
    unique input_snapshot_ref, sample_set_ref and daily evaluation_ref, last_outcome_at,
    matured_at, available_at, candidate and controls by name. Each leg records its
    version, identical day and sample refs, first_issued_at, last_issued_at and
    log_score_nats_day. Missing day = omitted entry. A missing control is None.
    First release requires safe_mode (kind, input_snapshot_ref, receipt_ref)
    and for PART2, ofi_mode. No score may be supplied for safe mode or proxy OFI.
    """
    check(digest(canonical([plan, ledger, sessions, as_of])) == verified_digest, "SHADOW_BINDING")
    part, candidate = plan["part"], plan["candidate_version"]
    names = _controls(part, candidate, plan["control"], plan["comparisons"])
    _references(plan["registration_ref"], plan["target"], plan["input_snapshot_ref"])
    check(plan["aggregation"] in ("mean", "sum"), "SHADOW_AGGREGATION")
    locked, cutoff = instant(plan["locked_at"]), instant(as_of)
    calendar = {s["session_date"]: s for s in sessions}
    dates = trading_days(sessions, as_of)
    check((dates[0], dates[-1]) == (plan["window_start"], plan["window_end"])
          and locked < instant(calendar[dates[0]]["open_at"]), "SHADOW_WINDOW")
    days = tuple(d for d in dates if instant(calendar[d]["close_at"]) <= cutoff)
    check(days, "NO_CLOSED_SESSION")
    entries = _index(set(days), ledger, digest(canonical(plan)))
    series = {name: dict.fromkeys(days) for name in names}
    missing_ofi, receipts = [], set()
    for day in days:
        if day not in entries:
            continue
        item = entries[day]
        check(type(item["controls"]) is dict and set(item["controls"]) == set(names),
              "SHADOW_CONTROLS")
        if plan["control"]["mode"] == "FIRST_RELEASE":
            receipt = item["safe_mode"]
            _safe(receipt, item["input_snapshot_ref"])
            check(receipt["receipt_ref"] not in receipts, "REUSED_SAFETY_RECEIPT")
            receipts.add(receipt["receipt_ref"])
        if "ofi_only" in names and not _true_ofi(item["ofi_mode"], item["controls"]["ofi_only"] is not None):
            missing_ofi.append(day)
        args = (item, part, locked, instant(calendar[day]["open_at"]),
                instant(calendar[day]["close_at"]), cutoff)
        score = _leg(item["candidate"], candidate, *args)
        for name in names:
            control = item["controls"][name]
            if control is not None:
                base = _leg(control, plan["comparisons"][name]["version"], *args)
                # Subtract decimal inputs before passing daily values to S39.
                series[name][day] = _difference(score, base)
    reports, windows = {}, {}
    for name in names:
        reports[name], windows[name] = _report(plan, name, days, series[name], entries,
                                              name == "ofi_only" and bool(missing_ofi))
    missing = tuple(d for d in days if any(series[n][d] is None for n in names))
    count = len(days) - len(missing)
    return dict(reports=reports, paired_windows=windows, missing_true_ofi=tuple(missing_ofi),
                effective_sessions=count, missing_sessions=missing, duration_met=count >= 10,
                shadow_alert=any(r["shadow_action"] == "ALERT" for r in reports.values()),
                production_changed=False, released=False)
