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


def _resolve(packet, kind, route, *, cutoff, consume, pins, calendar, seen):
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
          and not env["is_shadow"] and not env["is_backfill"], "HANDOFF_NOT_READY")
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


def replay_weekly_to_daily(*, cohort, baseline, responses, roles, pins, panel, cohort_audit,
                           baseline_audit, daily_args):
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
    scope = dict(cutoff=cutoff, pins=pins, calendar=calendar, seen=seen)
    second, stock = _resolve(baseline, "baseline", (two, three), consume=run, **scope)
    first, group = _resolve(cohort, "cohort", (one, two),
                            consume=instant(second["generated_at"]), **scope)
    _dependency(first, second)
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
        key = curve["response_id"]
        check(key not in curves and instant(curve["as_of"]) == instant(env["as_of"])
              and env["run_id"] == second["run_id"]
              and curve["instrument_id"] == stock["instrument_id"]
              and curve["category_id"] == group["category_id"], "CURVE_VERSION")
        curves[key] = canonical(curve)
    check(seen == set(pins), "HANDOFF_SET")
    _responses(inputs["records"], curves)
    report = daily_update(**daily_args)
    check(set(report["response_refs"]) <= curves.keys(), "UNKNOWN_CURVE")
    blocked = tuple(dict.fromkeys((*budget["blockers"], *report["blockers"])))
    return dict(observed_sessions=budget["observed_sessions"], packets=len(seen),
                blockers=blocked, daily=report, published=False)
