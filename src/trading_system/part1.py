"""Offline replay of the reviewed weekly-to-daily communicate handoff.

Only trusted caller maps select roles, versions and already authorized bytes.
This module cannot sign, transmit, train, release or import the label store.
"""
from __future__ import annotations

from dataclasses import dataclass

from .baseline import inspect_baseline
from .cohort import verify_prior
from .core import canonical, check, decode, digest, instant, validate
from .prior import daily_update


@dataclass(frozen=True)
class Packet:
    envelope: bytes
    raw: bytes


def _clock(env, cutoff, consume):
    as_of = instant(env["as_of"])
    ingested, generated, available, effective = (
        instant(env[name]) for name in
        ("ingested_at", "generated_at", "available_at", "effective_from"))
    check(as_of <= cutoff and as_of <= generated and
          ingested <= generated <= available <= effective <= consume, "HANDOFF_CLOCK")
    if env["valid_until"] is not None:
        check(consume < instant(env["valid_until"]), "EXPIRED_HANDOFF")


def _resolve(packet, kind, route, *, cutoff, consume, pins, calendar, seen, shadow=False):
    """pins: message ID -> (envelope hash, expected payload ref, payload hash)."""
    env = decode(packet.envelope)
    validate("communicate.envelope", env)
    key = env["message_id"]
    check(key.strip() and key not in seen and pins.get(key) ==
          (digest(packet.envelope), env["payload_ref"], digest(packet.raw))
          and env["snapshot_hash"] == pins[key][2], "HANDOFF_BINDING")
    seen.add(key)
    check(env["message_type"] == "predictions." + kind and
          (env["producer"], env["consumer"]) == route, "HANDOFF_ROUTE")
    check(env["calendar_version"] == calendar and env["review_ref"]
          and env["status"] == "READY" and not env["missing_fields"]
          and env["is_shadow"] is shadow and not env["is_backfill"], "HANDOFF_NOT_READY")
    if shadow:
        from .run_policy import overlay
        rule = overlay()
        check(env["versions"]["rules"] == rule["base"]
              and env["versions"]["parameter"] == rule["version"], "WEEKLY_METHOD")
    _clock(env, cutoff, consume)
    payload = decode(packet.raw)
    validate(env["message_type"], payload)
    return env, payload


def _dependency(parent, child):
    used = instant(child["generated_at"])
    check(parent["payload_ref"] in child["input_snapshot_refs"]
          and instant(parent["as_of"]) <= instant(child["as_of"])
          and instant(parent["effective_from"]) <= used
          and (parent["valid_until"] is None or used < instant(parent["valid_until"])),
          "PRIOR_DEPENDENCY")


def _weekly_dependency(parent, child, reviewed_at):
    check((parent["run_id"] == child["run_id"] or child["parent_run_id"] == parent["run_id"])
          and all(parent["versions"][k] == child["versions"][k]
                  for k in ("data", "parameter", "rules")), "WEEKLY_LINEAGE")
    check(instant(child["effective_from"]) <= reviewed_at, "DAILY_SIGNED_TOO_EARLY")


def _responses(records, resolved):
    expected = {}
    for r in records:
        if r.get("response") is None:
            continue
        curve = r["response"]
        key = curve["response_id"]
        check(expected.setdefault(key, canonical(curve)) == canonical(curve),
              "CONFLICTING_CURVES")
    check(expected == resolved, "CURVE_SET")


def weekly_digest(group, baseline, responses, *, panel_as_of, input_digest, cohort_digest):
    """Comparison only. Review authority comes from the separate weekly verifier."""
    from .run_policy import decision_ref
    import re
    check(all(type(pin) is str and re.fullmatch(r"[a-f0-9]{64}", pin)
              for pin in (input_digest, cohort_digest)),
          "WEEKLY_SOURCE")
    check(baseline["r04_decision_ref"] == decision_ref("R04"), "WEEKLY_R04")
    for key, row in responses.items():
        check(key == row["response_id"] and row["r01_decision_ref"] == decision_ref("R01")
              and row["history_weight_version"] == decision_ref("T07")
              and instant(row["as_of"]) == instant(panel_as_of), "WEEKLY_R01")
    return digest(canonical([group, baseline, responses, panel_as_of, input_digest, cohort_digest]))


def _weekly_review(group, stock, curves, *, panel_as_of, baseline_as_of, weekly_review,
                   cohort_digest):
    check(instant(panel_as_of) == instant(baseline_as_of), "WEEKLY_EPOCH")
    expected = weekly_digest(group, stock, {k: decode(v) for k, v in curves.items()},
                             panel_as_of=panel_as_of, input_digest=weekly_review["input_digest"],
                             cohort_digest=cohort_digest)
    check(expected == weekly_review["reviewed_digest"], "WEEKLY_BINDING")
    return expected


def replay_weekly_to_daily(*, cohort, baseline, responses, roles, pins, panel, cohort_audit,
                           baseline_audit, daily_args, weekly_review=None):
    """Recheck dependencies before calling the independent stage-three calculation.

    roles are the externally checked, distinct cohort, baseline and daily role
    IDs. The supplied audit kwargs come from the independent stage-one and
    stage-two reviewers. Weekly packets may predate the daily news cutoff.
    """
    one, two, three = roles
    check(len(set(roles)) == 3 and all(r.strip() for r in roles), "SEPARATE_ROLES")
    delivery = daily_args["delivery_inputs"]
    cutoff = instant(delivery["batch"].as_of)
    run = instant(daily_args["run_at"])
    calendar = decode(delivery["calendar"].raw)["calendar_version"]
    seen = set()
    scope = dict(cutoff=cutoff, pins=pins, calendar=calendar, seen=seen,
                 shadow=weekly_review is not None)
    second, stock = _resolve(baseline, "baseline", (two, three), consume=run, **scope)
    first, group = _resolve(cohort, "cohort", (one, two),
                            consume=instant(second["generated_at"]), **scope)
    _dependency(first, second)
    if weekly_review is not None:
        sign = decode(daily_args["review"].raw)
        check(sign["reviewer"].strip() and sign["reviewer"] not in roles, "DAILY_REVIEW_ROLE")
        reviewed_at = instant(sign["reviewed_at"])
        _weekly_dependency(first, second, reviewed_at)
    check(instant(panel.as_of) == instant(first["as_of"]) and
          group["review_ref"] == first["review_ref"], "COHORT_SOURCE")
    verify_prior(group, panel=panel, **cohort_audit)
    budget = inspect_baseline(stock, panel=panel, cohort_id=group["cohort_id"],
                              as_of=second["as_of"], **baseline_audit)
    inputs = decode(daily_args["inputs"].raw)
    check(canonical(stock) == canonical(inputs["baseline"]), "BASELINE_VERSION")
    curves = {}
    for packet in responses:
        env, curve = _resolve(packet, "response", (two, three), consume=run, **scope)
        _dependency(first, env)
        if weekly_review is not None:
            _weekly_dependency(first, env, reviewed_at)
        key = curve["response_id"]
        check(key not in curves and instant(curve["as_of"]) == instant(env["as_of"])
              and env["run_id"] == second["run_id"]
              and curve["instrument_id"] == stock["instrument_id"]
              and curve["category_id"] == group["category_id"], "CURVE_VERSION")
        curves[key] = canonical(curve)
    check(seen == set(pins), "HANDOFF_SET")
    _responses(inputs["records"], curves)
    receipt = None
    if weekly_review is not None:
        receipt = _weekly_review(group, stock, curves, panel_as_of=panel.as_of,
                                 baseline_as_of=second["as_of"], weekly_review=weekly_review,
                                 cohort_digest=cohort_audit["reviewed_digest"])
    report = daily_update(**daily_args)
    if receipt is not None:
        key = stock["instrument_id"]
        current = decode(delivery["company_snapshots"][key].raw)
        check(any(c == current["company_id"] and i == key for c, i, _ in panel.company_pins),
              "DAILY_COMPANY_CHANGED")
    check(set(report["response_refs"]) <= curves.keys(), "UNKNOWN_CURVE")
    blocked = tuple(dict.fromkeys((*budget["blockers"], *report["blockers"])))
    if receipt is not None:
        resolved = {"R01_UNRESOLVED", "R04_UNRESOLVED"}
        blocked = tuple(k for k in blocked if k not in resolved)
        report = dict(report, blockers=tuple(k for k in report["blockers"] if k not in resolved))
    return dict(observed_sessions=budget["observed_sessions"], packets=len(seen),
                weekly_receipt=receipt, blockers=blocked, daily=report, published=False)
