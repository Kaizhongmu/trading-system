"""RT18 predeclared opening branch for a *new*, independently witnessed local model.

The day starts with observed price drift only. Missing or late inputs never select
the branch, and opening observations never enter factor fitting or execution.
"""
from __future__ import annotations

from .core import canonical, check, digest, instant
from .slots import MINUTE

METHOD = "reviewed-opening-drift/1"
DRIFT = "WARMUP_DRIFT"
ACTIVE = "VALIDATED"
WAITING = "RT18_CLOCK_WARMUP"


def historical_restart(traces, opening, end, reset):
    """An interruption cannot be inserted into a prefix already observed as continuous."""
    # A panel can contain many factors, with historical points in any order.
    # At a shared end every series uses the same last interruption. Between
    # observations the new origin either stays put or occurs after the first.
    seen = traces.setdefault(("stock_restarts", opening), {})
    if end in seen:
        check(seen[end] == reset, "R02_RESTART_HISTORY")
        return
    origin = opening + reset * MINUTE
    for when, previous in seen.items():
        if previous != reset:
            check(
                (when < end and when < origin) or (end < when and end < opening + previous * MINUTE),
                "R02_RESTART_HISTORY",
            )
    seen[end] = reset


def plan(keys):
    # The decision clock and nightly eligibility must never use different bounds.
    from .runtime.signal_plan import first_slot

    # Only reviewed tick-rule volume needs a pre-slot trade. The ordinary
    # minute feed may still carry its own signed quantity from the open.
    first = {k: first_slot("ofi" if k == "signed_volume" else k, 2) for k in sorted(keys)}
    return dict(method=METHOD, starts=first, first_factor_slot=max(first.values(), default=0))


def validate(plan_row, keys, session):
    expected = plan(keys)
    first = expected["first_factor_slot"]
    duration = (instant(session["close_at"]) - instant(session["open_at"])) // MINUTE
    check(
        canonical(plan_row) == canonical(expected) and 0 < first < (duration - 6) // 2, "R02_OPENING_PLAN"
    )


def phase(plan_row, index):
    check(type(index) is int and index >= 0, "R02_OPENING_CLOCK")
    missing = sorted(k for k, i in plan_row["starts"].items() if index < i)
    check(bool(missing) == (index < plan_row["first_factor_slot"]), "R02_OPENING_PLAN")
    return dict(
        model_used=DRIFT if missing else ACTIVE,
        waiting=missing,
        first_factor_slot=plan_row["first_factor_slot"],
        plan_digest=digest(canonical(plan_row)),
    )


def application(plan_row, prior, end):
    opening = instant(prior["variance_shares"][0]["bucket_start"])
    count, tail = divmod(end - opening, 2 * MINUTE)
    check(not tail and count > 0, "R02_OPENING_CLOCK")
    state = phase(plan_row, count - 1)
    reference = digest(canonical([METHOD, prior["prior_card_id"], end.isoformat(), state]))
    return dict(state, reference=reference)


def marker(key, end):
    # This clock refers to the observed prefix. No nonexistent candle value,
    # zero score or raw reading is asserted for the pending horizon.
    return dict(
        factor_id=key,
        source_bar_end=end,
        effective_from=end,
        value=dict(transform="MISSING", reason=WAITING),
    )


def warming(record):
    return record.get("application", {}).get("model_used") == DRIFT


def cost(result, reference):
    """Coverage remains measurable. A drift-only observation never recommends a trade."""
    if reference and result["outcome"] == "COVERED":
        return dict(result, direction="NONE", restriction=DRIFT, opening_ref=reference)
    return result


def checked(day, record):
    plan_row = day.get("opening_plan")
    rows = record["features"]["factors"]
    if not plan_row:
        check(
            "application" not in record and all(x["value"].get("reason") != WAITING for x in rows),
            "R02_OPENING_PLAN",
        )
        return None
    f = record["forecast"]
    end = instant(record["end"])
    state = application(plan_row, day["prior"], end)
    waiting = state["waiting"]
    ref = state["reference"]
    check(
        canonical(state) == canonical(record["application"])
        and ref in record["proof"]["approved_refs"]
        and set(plan_row["starts"]) == {r["factor_id"] for r in rows}
        and len(rows) == len(plan_row["starts"]),
        "R02_OPENING_REFERENCE",
    )
    for r in rows:
        if r["factor_id"] in waiting:
            check(r == marker(r["factor_id"], record["features"]["slot_end"]), "R02_OPENING_CLOCK")
        else:
            check(r["value"]["transform"] != "MISSING", "R02_OPENING_REQUIRED")
    if waiting:
        check(f["contributions"] == [] and f["r_hat_bps"] == f["drift_bps"], "R02_OPENING_DRIFT")
    else:
        check(
            len(f["contributions"]) == len(rows)
            and {c["factor_id"] for c in f["contributions"]} == set(plan_row["starts"]),
            "R02_OPENING_REQUIRED",
        )
    return state
