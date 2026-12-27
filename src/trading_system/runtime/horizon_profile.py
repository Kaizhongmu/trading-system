"""Change only the scale of the last closed residual in an isolated paired study."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
from math import fsum, sqrt, tanh

from ..core import check, instant
from ..slots import MINUTE
from ..trading_clock import calendar_rows
from . import daily_data, daily_factors, horizon_model as model, horizon_scores
from .clock import SCHEDULE_NOTICE
from .inputs import names
from .signal_factors import bounds, number, pin, shares

VERSION = "residual-profile/1"


def _source(feed, baseline, settings, duration):
    """Rebuild the selected curve at the original training cutoff, not at activation."""
    target, at = baseline["target"], baseline["at"]
    p = baseline["config"]["defaults"]
    overrides = settings.get("daily", {})
    check(
        baseline["config"]["policy"] == daily_data.POLICY
        and type(p["cohort_days"]) is int
        and 21 <= p["cohort_days"] <= 63
        and p["cohort_days"] % 3 == 0
        and type(p["prior_days"]) is int
        and 20 <= p["prior_days"] <= 120
        and number(p["profile_curvature"])
        and 0 <= p["profile_curvature"] <= 4
        and all(
            k not in overrides or overrides[k] == p[k]
            for k in ("cohort_days", "prior_days", "profile_curvature")
        ),
        "PROFILE_CONFIG",
    )
    end = date.fromisoformat(target)
    # Include the target, one permitted lag day and the cohort's leading close.
    rows = calendar_rows(date(2025, 1, 1), end, available_at=SCHEDULE_NOTICE)
    sessions = [row for row in rows if row["open_at"]][-(p["cohort_days"] + 3) :]
    cal = daily_data.sessions(sessions, target, at)
    panel = feed.panel(settings, at, target, since=sessions[0]["session_date"])
    frozen, lag = daily_data.history(panel, names(settings), cal, at, p["cohort_days"] + 1)
    check(
        pin(frozen) == baseline["panel_version"]
        and next(reversed(frozen)) == baseline["window_end"]
        and lag == baseline["lag"],
        "PROFILE_HISTORY",
    )
    source = daily_data.variance_profiles(frozen, settings["symbol"], cal, p)[str(duration)]
    check(pin(source) == pin(baseline["profiles"][str(duration)]), "PROFILE_SOURCE")
    return source


def _curve(feed, daily, session, receipt):
    check(
        feed.book.mode in ("fixture", "replay") and feed.db.execute("PRAGMA query_only").fetchone()[0],
        "HORIZON_READ_ONLY",
    )
    card, cp, settings = daily["card"], daily["checkpoint"], daily["settings"]
    day = session["session_date"]
    opening, close = bounds(session)
    duration, width = (close - opening) // MINUTE, settings["minutes"]
    check(
        cp["target"] == card["target"] == daily["day"] == day
        and cp["settings"] == settings
        and cp["at"] == card["at"]
        and cp["card"] == pin(card)
        and card["status"] == "research"
        and card["version"] == pin({k: v for k, v in card.items() if k != "version"})
        and card["selection_ref"] == pin(settings)
        and instant(card["at"]) <= instant(daily["at"]) < opening
        and pin(receipt(feed.book, "prior", cp["card"])) == cp["card"],
        "PROFILE_CARD",
    )
    check(cp.get("baseline"), "PROFILE_BASELINE_MISSING")
    base = receipt(feed.book, "baseline", cp["baseline"])
    check(base, "PROFILE_BASELINE_MISSING")
    daily_data.verify(base, settings, day, instant(card["at"]))
    check(
        pin(base) == cp["baseline"]
        and base["version"] == card["baseline_version"]
        and base["symbol"] == settings["symbol"] == card["symbol"]
        and base["beta_market"] == card["beta_market"]
        and base["beta_sector"] == card["beta_sector"]
        and base["status"] in ("estimated", "prior_only")
        and base["diagnostic"] is True,
        "PROFILE_BASELINE",
    )
    check(card.get("shares") and card.get("sigma_slots") and card.get("profile_method"), "PROFILE_MISSING")
    source = _source(feed, base, settings, duration)
    expected, method = daily_factors.profile(session, width, base["profiles"])
    weights = shares(card, duration, width)
    check(
        card["profile_method"] == method
        and pin(weights) == pin(expected)
        and pin(card["sigma_slots"]) == pin([card["sigma_day"] * sqrt(w) for w in expected]),
        "PROFILE_MISMATCH",
    )
    provenance = dict(
        method=method,
        rv_days=len(source["sessions"]),
        duration=duration,
        slots=len(weights),
        source_ref=pin(source),
        baseline_version=base["version"],
        card_version=card["version"],
        baseline_at=base["at"],
        card_at=card["at"],
    )
    return provenance, weights


def interval_mass(weights, width, start, stop):
    """Integrate only the overlapped minutes of [start, stop), indexed from the open."""
    check(0 <= start < stop <= len(weights) * width, "PROFILE_RANGE")
    return fsum(
        weights[i] * ((min(stop, (i + 1) * width) - max(start, i * width)) / width)
        for i in range(start // width, (stop - 1) // width + 1)
    )


def transform(f, row, card, weights, source):
    """The input is raw bps. Do not rescale the stock factor or the forecast horizon."""
    width = row["features"]["scope"][3]
    slot = row["slot"]
    duration = source["duration"]
    check(
        f["card_version"] == card["version"] == source["card_version"]
        and row["features"]["duration"] == duration == len(weights) * width
        and width == 2
        and f["horizon"] == 6
        and f["primary"] == row["prediction"]["digest"]
        and slot == row["prediction"]["slot"]
        and f["end"] == row["end"]
        and (slot + 1) * width + f["horizon"] <= duration,
        "PROFILE_CLOCK",
    )
    start, stop = slot * width, (slot + 1) * width
    mass = interval_mass(weights, width, start, stop)
    check(number(mass) and mass > 0, "PROFILE_ZERO_MASS")
    # Preserve exact identity for a uniform curve despite bucket division rounding.
    if min(weights) == max(weights):
        mass = width / duration
    scale = card["sigma_day"] * sqrt(mass)
    check(number(scale) and scale > 0, "PROFILE_SCALE")
    new = dict(f)
    new.pop("digest")
    new.update(
        scale_rule=VERSION,
        source_ref=source["source_ref"],
        variance_mass=mass,
        scale_bps=scale,
        values=dict(f["values"], residual=[tanh(f["residual_bps"] / scale)]),
    )
    return model._seal(new)


def fit(training, day, symbol, cutoff):
    """Fit the two scales on identical rows. Retain the unrestricted control for coverage."""
    common = [s for s in training if s["scaled"] is not None]
    params = dict(horizon=6, day=day, symbol=symbol, cutoff=cutoff)
    uniform = model.fit(common, **params)
    scaled = model.fit([dict(s, features=s["scaled"]) for s in common], **params)
    check(
        all(uniform[k] == scaled[k] for k in ("n", "dates", "positives", "prior_p_up", "reason")),
        "PROFILE_PAIR",
    )
    full = uniform if len(common) == len(training) else model.fit(training, **params)
    return scaled, uniform, full


def _reason(exc):
    code = str(exc) if type(exc) is ValueError else ""
    if code.startswith(("PROFILE_", "BASELINE_")) or code in ("RV_BUCKETS", "VARIANCE_SHARES"):
        return code
    return "PROFILE_UNVERIFIED"


def apply(feed, daily, session, issued, receipt, fits, gaps):
    """Consume validated original issues. Missing evidence abstains only on the trial arm."""
    source, weights, unknown = None, None, None
    if not daily or not daily.get("issued"):
        unknown = "NO_ACTIVE_CARD"
    else:
        try:
            source, weights = _curve(feed, daily, session, receipt)
        except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError) as exc:
            unknown = _reason(exc)
    by_ref, missing, changed = {}, Counter(), 0
    for cell, f, row, _ in issued:
        if not f:
            continue
        scaled, reason = None, unknown
        if not reason:
            try:
                scaled = transform(f, row, daily["card"], weights, source)
                by_ref[f["digest"]] = scaled
                changed += scaled["values"]["residual"] != f["values"]["residual"]
            except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
                reason = _reason(exc)
        if reason:
            missing[reason] += 1
            gaps[reason] += 1
        if fits:
            trial, uniform, full = fits
            cell.update(
                original_p_up=row["prediction"].get("p_up"),
                uniform_p_up=model.predict(uniform, f),
                uniform_all_p_up=model.predict(full, f),
                prior_p_up=trial["prior_p_up"],
                scaled_ref=scaled and scaled["digest"],
                p_up=model.predict(trial, scaled) if scaled else None,
            )
            if scaled and cell["p_up"] is None:
                gaps[trial["reason"] or "MISSING_GROUPS"] += 1
    return by_ref, dict(
        source=source, reason=unknown, available=len(by_ref), changed_residual=changed, missing=missing
    )


def compare(scores, predictions):
    """Use the original overlap-aware Brier and direction counts, with equal day weights."""

    def paired(report, rows):
        report["paired"]["uniform"] = horizon_scores.factor_pairs(
            rows, horizons=(6,), baseline="uniform_p_up"
        )["6"]
        report["paired"].pop("w6", None)
        report["common"]["paired"] = dict(report["paired"])
        report["uniform_all_issued"] = sum(r.get("uniform_all_p_up") is not None for r in rows)

    paired(scores, predictions)
    days = defaultdict(list)
    for row in predictions:
        days[row["day"]].append(row)
    for item in scores["daily"]:
        paired(item, days[item["day"]])
