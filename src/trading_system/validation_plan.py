"""Pinned, read-only validation choices. No training, trading or operational defaults."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, time, timedelta
from math import isfinite
from zoneinfo import ZoneInfo

from .core import check, decode, digest


# These are the two public configuration files. The independent approval
# evidence is not a runtime input, and neither file can supply its own pin.
_M0 = ("ecfe1b9e2b036ce6300f3e598f462eed"
       "d5ef10505193103608999a5e288e98ba")
_V1 = ("0d4eae4b63455165265e76958f13c465"
       "79634fa023303eb9588928b518657942")


def _read(path, expected):
    check(not path.is_symlink() and path.is_file(), "PARAMETER_FILE")
    raw = path.read_bytes()
    check(digest(raw) == expected, "PARAMETER_VERSION")
    return decode(raw)


def _counts(rows):
    return dict(validation_start=sum(r["status"] == "validation_start" for r in rows),
                conflicts=[r["id"] for r in rows if r["status"] == "conflict"],
                pending=[r["id"] for r in rows if r["status"] == "pending"])


def read_plan(folder):
    """Return detached validation rows and status. Recheck both files on every call."""
    check(not folder.is_symlink() and not folder.parent.is_symlink(), "PARAMETER_FILE")
    base = _read(folder / "registry.json", _M0)
    plan = _read(folder / "validation-v1.json", _V1)
    rows = base["parameters"]
    reserved = [f"R{i:02d}" for i in range(1, 6)]
    check(base["version"] == plan["base_version"] == "0.1.0"
          and base["mode"] == plan["mode"] == "review_only"
          and base["production_enabled"] is plan["production_enabled"] is False
          and plan["real_shadow_enabled"] is plan["release_allowed"] is False
          and plan["scope"] == "validation_start_only", "NOT_OFFLINE")
    check(base["mu_reserved"] == reserved
          and [r["id"] for r in rows] == [f"S{i:02d}" for i in range(1, 74)]
          and all(r["production_value"] is None for r in rows), "REGISTRY")
    history = dict(version=base["version"], reserved=reserved.copy(), **_counts(rows))
    updates = plan.pop("updates")
    check(list(plan["decisions"]) == reserved + ["S65", "S66"]
          and set(updates) == set(history["conflicts"] + history["pending"]), "VALIDATION_SCOPE")
    for row in rows:
        if row["id"] in updates:
            decision, text = updates[row["id"]]
            check(decision in plan["decisions"] and text.strip(), "VALIDATION_DECISION")
            row.update(status="validation_start", validation_text=text, decision=decision)
        check(row["status"] == "validation_start" and row["validation_text"].strip(),
              "VALIDATION_INCOMPLETE")
    status = dict(plan, **_counts(rows), reserved=reserved, m0=history,
                  updated_parameters=list(updates), production_values=0,
                  shadow_evidence="NOT_SUPPLIED", validation_complete=False)
    return rows, status


def curve_boundary(rule, *, mature_sessions, group_events, instrument_events,
                   pooled_events=None, pool_verified=False, existing_signal=False):
    """Counts must already be independent and mature. No curve or signal is fitted."""
    check(all(type(n) is int and n >= 0 for n in
              (mature_sessions, group_events, instrument_events))
          and type(pool_verified) is bool and type(existing_signal) is bool
          and (pooled_events is None or type(pooled_events) is int and pooled_events >= group_events)
          and instrument_events <= group_events, "CURVE_COUNTS")
    shape = "decay_only" if existing_signal else "no_inference"
    if mature_sessions >= rule["mature_sessions"]:
        if group_events >= rule["group_events"]:
            shape = "group"
        elif pool_verified and pooled_events is not None and pooled_events >= rule["group_events"]:
            shape = "pooled"
    return dict(shape=shape, scale_sample_met=shape == "group"
                and instrument_events >= rule["instrument_events"])


def slot_boundary(rule, *, completed_sessions, same_bucket, includes_today, positive_variance):
    """Check the primary reference sample only. No fallback to the comparison window."""
    check(type(completed_sessions) is int and completed_sessions >= 0
          and all(type(v) is bool for v in (same_bucket, includes_today, positive_variance)),
          "SLOT_SAMPLE")
    return ("primary_sample" if completed_sessions == rule["completed_sessions"]
            and same_bucket and not includes_today and positive_variance else "missing")


def retention_boundary(rule, *, day_number):
    """One-based retention day. No medium, location, upload, archive or purge is selected."""
    check(type(day_number) is int and day_number > 0, "RETENTION_DAY")
    return dict(quick_query=day_number <= rule["searchable_log_days"],
                quick_restore=day_number <= rule["restorable_backup_days"],
                transfer_allowed=False, deletion_allowed=False)


def calendar_anchors(rule, *, previous_session, target_session):
    """Input dates come from a separately checked calendar. Never infer open days."""
    check(type(previous_session) is date and type(target_session) is date
          and previous_session < target_session, "SESSION_ORDER")
    zone = ZoneInfo(rule["timezone"])
    initial = datetime.combine(previous_session, time.fromisoformat(rule["initial_et"]), zone)
    cutoff = datetime.combine(target_session - timedelta(days=1),
                              time.fromisoformat(rule["freeze_previous_calendar_day_et"]), zone)
    return dict(initial=initial.isoformat(), freeze=cutoff.isoformat(),
                premarket_session=previous_session.isoformat())


def usage_boundaries(decisions, usage, *, weekly_basis_verified=False):
    """A named window alone does not establish a weekly denominator."""
    check(type(weekly_basis_verified) is bool, "USAGE_BASIS")

    def state(total, ceiling):
        amount = total["usage_percent"]
        if not weekly_basis_verified or amount is None:
            return "unknown"
        check(type(amount) in (int, float) and isfinite(amount) and amount >= 0, "USAGE_PERCENT")
        return "limit_reached" if amount >= ceiling else "below_limit"

    night = decisions["S65"]["night_percent_of_week"]
    milestone = decisions["S66"]["milestone_percent_of_week"]
    nights = Counter(state(n, night) for n in usage["nights"].values())
    overall = state(usage["milestone"], milestone)
    if nights["limit_reached"] or overall == "limit_reached":
        combined = "limit_reached"
    elif not nights or nights["unknown"] or overall == "unknown":
        combined = "unknown"
    else:
        combined = "below_limit"
    return dict(night_limit_pct=night, milestone_limit_pct=milestone,
                weekly_basis_verified=weekly_basis_verified,
                nights=dict(nights), milestone=overall, combined=combined, resumed=False)
