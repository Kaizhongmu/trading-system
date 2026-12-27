"""Point-in-time input and parameter boundary shared by the three daily stages."""
from __future__ import annotations

from datetime import date
from math import fsum, isclose, log, sqrt

from ..baseline import _levels, _number
from .integrity import missing_adjustment_version, raw_action, scope_ok
from .inputs import latest_pre
from ..core import ET, canonical, check, decode, digest, instant
from ..desk_inputs import settings as run_settings
from ..observations import log_bps, range_position, volume_ratio
from ..run_policy import overlay
from ..trading_clock import calendar_rows, check_batch_clock

# These are development priors, not fitted values or production permissions.
# R01, R04, D129 and the T/S settings are read from their existing pinned files.
# The table of candidates, ranges and sensitivity is in docs/runtime-daily.md.
DEFAULTS = dict(
    cohort_days=21,
    prior_days=30,
    har_weights=[0.25, 0.35, 0.40],
    pre_loading=0.10,
    iv_weight=0.20,
    negative_loading=0.05,
    volume_loading=0.05,
    profile_curvature=1.0,
    weak_cap=0.10,
    weak_precision_ratio=0.05,
    pead_threshold=2.0,
)
POLICY = "part1-research-1"


def pin(value):
    return digest(canonical(value))


def parameters(settings):
    base, rules = run_settings(), overlay()
    options = settings.get("daily", {})
    check(type(options) is dict and options.keys() <= DEFAULTS.keys(), "DAILY_OPTIONS")
    p = dict(DEFAULTS, **options)
    check(
        type(p["cohort_days"]) is int and 21 <= p["cohort_days"] <= 63 and p["cohort_days"] % 3 == 0,
        "COHORT_DAYS",
    )
    check(type(p["prior_days"]) is int and 20 <= p["prior_days"] <= 120, "PRIOR_DAYS")
    w = p["har_weights"]
    check(
        type(w) is list
        and len(w) == 3
        and all(0 < _number(x) < 1 for x in w)
        and abs(fsum(w) - 1) < 1e-12,
        "HAR_WEIGHTS",
    )
    for key, limit in (
        ("pre_loading", 0.5),
        ("iv_weight", 0.5),
        ("negative_loading", 0.5),
        ("volume_loading", 0.2),
        ("profile_curvature", 4),
        ("weak_cap", 0.2),
        ("weak_precision_ratio", 0.2),
    ):
        check(0 <= _number(p[key]) <= limit, "DAILY_OPTION_RANGE")
    check(1.5 <= _number(p["pead_threshold"]) <= 2.5, "PEAD_THRESHOLD")
    return dict(
        policy=POLICY,
        status="pending_confirmation",
        defaults=p,
        reference=base["version"],
        R01=base["R01"],
        R04=base["R04"],
        overlay=rules,
    )


def versioned(row):
    """A content reference, never a claim of authenticated release."""
    row["gaps"] = sorted(set(row["gaps"]))
    row.update(diagnostic=True, published=False)
    # Normalize tuples, detach borrowed mutable lists, and guarantee that the
    # caller gets exactly the object that will be read after a journal restart.
    return decode(canonical(dict(row, version=pin(row))))


def verify(row, settings, target, cutoff):
    check(
        type(row) is dict and row.get("version") == pin({k: v for k, v in row.items() if k != "version"}),
        "BASELINE_VERSION",
    )
    check(
        row["selection"] == pin(settings)
        and row["target"] <= target
        and instant(row["at"]) <= cutoff
        and row["published"] is False,
        "BASELINE_SCOPE",
    )


def sessions(calendar, target, at):
    """Use calendar positions, never the intersection of days with available quotes."""
    cutoff = instant(at)
    rows = [r for r in calendar if r["session_date"] <= target and r["open_at"]]
    check(len(rows) >= 2 and rows[-1]["session_date"] == target, "TARGET_SESSION")
    first = rows[0]
    expected = calendar_rows(
        date.fromisoformat(first["session_date"]),
        date.fromisoformat(target),
        available_at=first["available_at"],
        exchange=first["exchange"],
    )
    check(
        rows == [r for r in expected if r["open_at"]] and instant(first["available_at"]) <= cutoff,
        "SESSION_SEQUENCE",
    )
    check(instant(rows[-2]["close_at"]) <= cutoff < instant(rows[-1]["open_at"]), "PREOPEN_REQUIRED")
    return {r["session_date"]: r for r in rows}


def checkpoint(at, dates):
    try:
        return check_batch_clock(at, dates[-2], dates[-1], at).version
    except ValueError as exc:
        if str(exc) != "BATCH_CLOCK":
            raise
        # Deployment before opening may initialize a research model. It cannot
        # become a backdated v1 or a v2 with a silently extended cutoff.
        return "initialization"


def eligible_member(company, cutoff, *, target=False):
    """Eligibility follows the last known listing, even between cohort refits."""
    role = "INACTIVE_TARGET" if target else "INACTIVE_MEMBER"
    check(not company.get("start"), role if target else "START_IN_COHORT")
    check(company.get("status") in ("active", "unverified"), role)
    for field in ("as_of", "status_at"):
        if company.get(field):
            check(instant(company[field]) <= cutoff, "FUTURE_COMPANY")
    expiry = company.get("valid_until", company.get("detail", {}).get("valid_until"))
    if company["status"] == "active" and "valid_until" in company:
        check(isinstance(expiry, str) and expiry.strip(), role)
    if expiry is not None:
        check(cutoff < instant(expiry), role)


def analysis(research, settings, target, cutoff):
    check(type(research) is dict, "AGENT3_MISSING")
    check(
        research.get("target", target) == target
        and research.get("symbol", settings["symbol"]) == settings["symbol"],
        "AGENT3_SCOPE",
    )
    if "at" in research:
        check(instant(research["at"]) <= cutoff, "AGENT3_FUTURE")
    review = research.get("review", {})
    if "selection_ref" in research:
        check(research["selection_ref"] == pin(settings), "AGENT3_SELECTION")
        check(
            research.get("version") == pin({k: v for k, v in research.items() if k != "version"}),
            "AGENT3_VERSION",
        )
        check(
            review.get("release_ref")
            == pin([research[k] for k in ("events", "observations", "companies", "quality")]),
            "AGENT3_RELEASE",
        )
        check(instant(review["reviewed_at"]) <= cutoff, "AGENT3_REVIEW_TIME")
    check(
        review.get("status", "degraded") in ("ready", "degraded")
        and review.get("allow_prior", True) is True,
        "AGENT3_BLOCKED",
    )
    check(research.get("start", False) is False, "START_EXCLUDED")
    gaps = [] if review.get("status") == "ready" else ["AGENT3_INCOMPLETE"]
    members = {settings["symbol"], *settings["peers"]}
    seen = set()
    for item in research.get("companies", []):
        symbol = item["symbol"]
        if symbol not in members:
            continue
        check(symbol not in seen, "DUPLICATE_MEMBER")
        seen.add(symbol)
        eligible_member(item, cutoff, target=symbol == settings["symbol"])
        if item["status"] == "unverified":
            gaps.append("UNVERIFIED_LISTING")
    if seen != members:
        gaps.append("UNVERIFIED_LISTING")
    return gaps


def _row(panel, day, name, close, cutoff):
    row = panel.get(day, {}).get(name)
    if row is None or instant(row["available_at"]) > cutoff:
        return None
    check(close <= instant(row["available_at"]), "SESSION_NOT_CLOSED")
    check(type(row["source"]) is str and row["source"].strip(), "MISSING_SOURCE")
    check(
        not row.get("halted")
        and not row.get("is_gap")
        and not row.get("missing_fields")
        and row.get("halt_status", "trading") == "trading",
        "DAILY_HALT_OR_GAP",
    )
    check(scope_ok(row, name, day), "DAILY_SCOPE")
    check(not missing_adjustment_version(row), "ADJUSTMENT_VERSION_MISSING")
    for k in ("open", "close"):
        range_position(row[k], row["low"], row["high"])
    check(_number(row["volume"]) > 0, "NO_DAILY_VOLUME")
    # A latest-known daily bar can have a separate, later ancillary receipt.
    # Strip that entire field family before hashing or touching any values.
    return safe_fields(row, cutoff)


def safe_fields(row, cutoff):
    """Mask ancillary values, receipts and timestamps as a unit before computing any digest."""
    if "pre_versions" in row:
        versions = [v for v in row["pre_versions"] if instant(v["pre_at"]) <= cutoff]
        row = {k: v for k, v in row.items() if not k.startswith("pre_")}
        if versions:
            row.update(latest_pre(versions) or {})
            row["pre_versions"] = versions
    hidden = tuple(
        name + "_"
        for name in ("pre", "post", "iv", "rv")
        if name + "_at" in row and (not row[name + "_at"] or instant(row[name + "_at"]) > cutoff)
    )
    return {key: value for key, value in row.items() if not key.startswith(hidden)}


def history(panel, names, calendar, at, count):
    """Allow a single missing tail session, but never bridge an internal gap."""
    days = list(calendar)[:-1]
    cutoff = instant(at)
    selected, lag = {}, 0
    for d in reversed(days):
        close = instant(calendar[d]["close_at"])
        records = {s: _row(panel, d, s, close, cutoff) for s in names}
        if None in records.values():
            if d == days[-1]:
                lag = 1
                continue
            raise ValueError("MISSING_DAILY_SESSION:" + d)
        selected[d] = records
        if len(selected) == count:
            break
    check(len(selected) == count, "SHORT_DAILY_WINDOW")
    for s in names:
        check(not any(raw_action(x[s]) for x in selected.values()), "RAW_CORPORATE_ACTION")
        for key in (
            "source",
            "currency",
            "venue_scope",
            "adjustment_version",
            "price_basis",
            "adjustment",
            "instrument_kind",
        ):
            check(len({x[s].get(key) for x in selected.values()}) == 1, "MIXED_PRICE_BASIS")
    for key in ("price_basis", "adjustment", "currency"):
        check(len({selected[days[-1 - lag]][s].get(key) for s in names}) == 1, "MIXED_PANEL_BASIS")
    return dict(reversed(selected.items())), lag


def har(panel, symbol, p):
    """All 22 day levels use the same source definition, even when only one RV is absent."""
    dates = list(panel)[-22:]
    rows = [panel[d][symbol] for d in dates]
    real = all(x.get("rv_bps2") is not None for x in rows)
    basis = "RV_5MIN" if real else "RANGE_PROXY"
    values = (
        [_number(r["rv_bps2"]) for r in rows]
        if real
        else [log_bps(r["low"], r["high"]) ** 2 / (4 * log(2)) for r in rows]
    )
    levels = _levels(values, basis)
    combined = sqrt(fsum(a * b for a, b in zip(p["har_weights"], levels.values())))
    check(combined > 0, "ZERO_HAR")
    return (
        dict(
            rv_basis=basis,
            levels=levels,
            sigma_bps=combined,
            first=dates[0],
            last=dates[-1],
            last_bps2=values[-1],
        ),
        values,
    )


def variance_profiles(panel, symbol, calendar, p):
    """Keep regular and short days separate. Only full five-minute RV can refine the U."""
    output = {}
    for minutes in (210, 390):
        n = minutes // 30
        masses = [1 + p["profile_curvature"] * ((2 * i + 1) / n - 1) ** 2 for i in range(n)]
        total = fsum(masses)
        sessions_used = []
        shares = [p["prior_days"] * v / total for v in masses]
        for d in list(panel)[1:]:
            session, row = calendar[d], panel[d][symbol]
            if (instant(session["close_at"]) - instant(session["open_at"])).seconds != minutes * 60:
                continue
            values = row.get("rv_buckets_bps2")
            if values is None:
                continue
            rv = _number(row["rv_bps2"])
            check(
                rv > 0
                and type(values) is list
                and len(values) == n
                and all(_number(v) >= 0 for v in values)
                and isclose(fsum(values), rv, rel_tol=1e-8),
                "RV_BUCKETS",
            )
            for j, v in enumerate(values):
                shares[j] += v / rv
            sessions_used.append(d)
        output[str(minutes)] = dict(
            method="rv_shrinkage" if sessions_used else "u_prior",
            sessions=sessions_used,
            masses=[v / (len(sessions_used) + p["prior_days"]) for v in shares],
        )
    return output


def same_session_volumes(days, volumes, day, dates):
    """S12 uses the preceding sessions in place, never a longer substitution window."""
    check(len(days) == len(volumes) <= 20 and all(d < day for d in days), "VOLUME_WINDOW")
    session = dates[day]["session_type"]
    return [v if dates[d]["session_type"] == session else None for d, v in zip(days, volumes)]


def volume_window(days, values, day, volume, *, dates=None):
    """A missing comparator is distinct from an observed ratio at or below one."""
    if dates is not None:
        values = same_session_volumes(days, values, day, dates)
    n = sum(x is not None for x in values)
    avg = fsum(values) / 20 if n == 20 else None
    return dict(
        rule="S12/1",
        day=day,
        first=days[0] if days else None,
        last=days[-1] if days else None,
        samples=n,
        volume=volume,
        mean=avg,
        ratio=volume_ratio(volume, values),
        missing=[d for d, v in zip(days, values) if v is None],
    )


def _pre_clock(day, when, ready):
    if not when:
        return None
    try:
        stamp = instant(when).astimezone(ET)
        if (
            stamp.date().isoformat() == day
            and 4 <= stamp.hour
            and (stamp.hour, stamp.minute) < (9, 30)
            and stamp <= instant(ready)
        ):
            return stamp.time().isoformat()
    except (TypeError, ValueError, AttributeError):
        pass
    return None


def pre_volume_window(history, symbol, pre, pre_day, calendar):
    """Use only matching premarket observations. An early regular close is immaterial."""
    if not pre or pre.get("pre_volume") is None:
        return None
    current = _number(pre["pre_volume"])
    check(current >= 0, "PRE_VOLUME")
    clock = _pre_clock(pre_day, pre.get("observed_at"), pre["available_at"])
    prior = [k for k in calendar if k < pre_day and calendar[k]["open_at"]][-20:]
    values, observations = [], []
    for day in prior:
        bar = history.get(day, {}).get(symbol, {})
        candidates = (
            item
            for item in bar.get("pre_versions", [bar])
            if clock
            and item.get("pre_source", item.get("source")) == pre["source"]
            and _pre_clock(day, item.get("pre_observed_at"), item.get("pre_at")) == clock
        )
        latest = latest_pre(candidates) or {}
        quantity = latest.get("pre_volume")
        if not (type(quantity) in (int, float) and 0 <= quantity <= 2**63 - 1):
            quantity = None
        values.append(quantity)
        observations.append(
            dict(
                day=day,
                volume=quantity,
                observed_at=latest.get("pre_observed_at"),
                available_at=latest.get("pre_at"),
            )
        )
    return dict(
        volume_window(prior, values, pre_day, current),
        clock=clock,
        source=pre["source"],
        observations=observations,
    )


def premarket(panel, day, name, cutoff, *, same_day):
    row = panel.get(day, {}).get(name)
    if not row or instant(row["available_at"]) > cutoff:
        return None
    row = safe_fields(row, cutoff)
    if row.get("pre_bps") is None:
        return None
    ready = row["pre_at"] if "pre_at" in row else row["available_at"]
    if instant(ready) > cutoff:
        return None
    source = row["pre_source"] if "pre_source" in row else row["source"]
    check(type(source) is str and source.strip(), "PREMARKET_SOURCE")
    if same_day:
        check(row.get("symbol", name) == name and row.get("day", day) == day, "PREMARKET_SCOPE")
        observed = instant(row.get("observed_at", ready)).astimezone(ET)
        check(observed.date().isoformat() == day and observed.hour >= 4, "PREMARKET_TIME")
        check(observed <= instant(ready), "PREMARKET_ORDER")
    elif row.get("pre_observed_at"):
        if not _pre_clock(day, row["pre_observed_at"], ready):
            return None
    volume = row.get("pre_volume")
    check(volume is None or _number(volume) >= 0, "PRE_VOLUME")
    return dict(
        pre_bps=_number(row["pre_bps"]),
        observed_at=row.get("observed_at") if same_day else row.get("pre_observed_at"),
        pre_volume=row.get("pre_volume"),
        iv_bps=row.get("iv_bps"),
        source=source,
        available_at=ready,
    )
