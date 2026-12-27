"""Paired walk-forward checks. Controls use only the same frozen prefix."""
from __future__ import annotations

from fractions import Fraction
from math import fsum

from .. import fills, training
from ..calibration import log_score
from ..core import check, instant
from ..live_policy import live_settings
from ..observations import log_bps
from ..slots import HORIZON
from .clock import et
from .signal_factors import number, pin
from .signal_kernel import estimate, verified
from .signal_plan import planned
from .signal_training import (
    OOS,
    complete_flow_batches,
    eligible,
    fit_model,
    folds,
    ofi_fit,
    verified_flow,
)

CONTROLS = ("zero", "market", "ofi", "without")
GAINS = CONTROLS + ("net_increment", "net", "stress", "unit_gate")
NIGHT = live_settings()["R05"]["night_et"]


def review_cutoff(day, now):
    """Never use evidence first available after that day's scheduled review."""
    return min(now, et(day, NIGHT))


def _execution(p, issued, close, as_of):
    """Q31 executable-price tape. A close-to-close label is never a fill."""
    evidence = p["row"].get("execution")
    if not evidence or p["cost"] is None:
        return None
    f = p["row"]["features"]
    try:
        from .review_io import reviewed_fill

        accepted = f["quality"].get("approved_execution")
        if accepted is not None or reviewed_fill(evidence):
            check(
                accepted == pin(evidence)
                and instant(evidence["issued_at"]) == issued
                and instant(f["available_at"]) == issued
                and all(evidence[k] for k in ("forecast_id", "opening_pin", "minute_ref", "venue_scope")),
                "SHADOW_EXECUTION_SCOPE",
            )
        symbol = f["scope"][0]
        check(
            evidence["verified_ref"].strip()
            and evidence["instrument_id"] == symbol
            and evidence["day"] == p["day"]
            and evidence["slot"] == p["slot"]
            and evidence["adjustment"] == "adjusted"
            and evidence["interruptions"] == [],
            "EXECUTION_SCOPE",
        )
        available = instant(evidence["available_at"])
        through = instant(evidence["complete_through"])
        check(issued < through <= available <= as_of, "EXECUTION_CLOCK")
        samples = evidence["samples"]
        bucket = str(p["slot"])
        costs = fills._cost_pair(evidence["costs"], symbol, bucket, f["available_at"], samples, "linear")
        check(
            costs
            and costs[0] == p["cost"]
            and f["quality"]["cost_receipt"]["digest"] == pin([evidence["costs"], samples]),
            "MISSING_COSTS",
        )
        points = evidence["points"]
        times = [instant(x["at"]) for x in points]
        check(
            all(
                points[i]["session"] == "regular" and t <= min(through, close)
                for i, t in enumerate(times)
            )
            and all(a <= b for a, b in zip(times, times[1:])),
            "EXECUTION_TAPE",
        )
        indexes, _ = fills._first_pair(times, issued, close)
        check(indexes, "NO_EXIT_PAIR")
        i, j = indexes
        return log_bps(points[i]["adjusted_price"], points[j]["adjusted_price"]), costs[1]
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError):
        return None


def _net(mean, gross, cost):
    if abs(mean) <= cost:
        return 0.0
    return (gross if mean > 0 else -gross) - cost


def observations(p, mean, without, ofi, issued, close, as_of, unit=None):
    y, sigma = p["y"], p["win"].sigma_bps
    score = log_score(y, mean, sigma)
    values = {"zero": 0.0, "market": p["market"], "ofi": ofi, "without": without, "unit_gate": unit}
    result = {
        key: None if control is None else score - log_score(y, control, sigma)
        for key, control in values.items()
    }
    # A last complete return target can have no same-session execution after
    # a positive issue delay. Exclude that slot from both net series ex ante.
    if issued + HORIZON >= close:
        return result
    trade = _execution(p, issued, close, as_of)
    if trade is None:
        return dict(result, net=None, net_increment=None, stress=None)
    gross, stress = trade
    net = _net(mean, gross, p["cost"])
    pressure = (gross if mean > 0 else -gross) - stress if abs(mean) > p["cost"] else 0.0
    return dict(result, net=net, net_increment=net - _net(without, gross, p["cost"]), stress=pressure)


def daily_deltas(rows):
    result = {}
    for name in GAINS:
        items = [row[name] for row in rows if name in row]
        result[name] = None if not items or None in items else fsum(items) / len(items)
    return result


def _issued(p, model):
    return estimate(
        p["win"],
        p["card"],
        p["realized"],
        p["z"],
        model,
        major=p.get("major", False),
        candle=p.get("candle"),
    )


def issued_under_rule(p, allowed, factors):
    pred = p["row"].get("prediction")
    if not verified(pred):
        return False
    version, terms = pred.get("model_version"), pred.get("contributions")
    return (
        type(version) is str
        and version in allowed
        and pred.get("features_digest") == p["row"]["features"]["digest"]
        and pred.get("day") == p["day"]
        and pred.get("slot") == p["slot"]
        and type(terms) is dict
        and set(terms) == set(factors)
        and all(number(x) for x in terms.values())
    )


def run_trial(spec, days, panel, partitions, params, at, *, ablation_only=False, used=None):
    """Fit each side on one common row set, then issue before scoring."""
    names = list(dict.fromkeys([*spec["before"], *spec["after"]]))
    allowed = set(spec["allowed_models"]) if "allowed_models" in spec else None
    plan = spec.get("comparison_plan")
    start = plan["first_slot"] if plan else 0
    daily, trace = {}, []
    for part in partitions:
        if spec.get("after_day") and part["test_dates"][0] <= spec["after_day"]:
            continue
        batch = [
            p
            for p in eligible(panel, part["train_dates"], names, as_of=part["fit_at"])
            if (p["day"], p["slot"]) in part["train_keys"] and p["slot"] >= start
        ]
        if plan:
            flow_days = complete_flow_batches(
                panel, part["train_dates"], start, part["fit_at"], names=names, keys=part["train_keys"]
            )
            # Partial coverage can describe available controls, never a pass.
            # A paired fold uses one identical population for both fits and OFI.
            if len(flow_days) >= OOS:
                batch = [p for group in flow_days for p in group]
        dates = part["test_dates"]
        n = len({p["day"] for p in batch})
        trace.append(
            dict(
                start=dates[0],
                end=dates[-1],
                train_days=n,
                observations=len(batch),
                test_observations=0,
                fit_at=part["fit_at"].isoformat(),
                embargoed=part["embargoed"],
                purged=part["purged"],
                deferred=part["deferred"],
            )
        )
        if plan:
            trace[-1].update(
                plan=plan, ofi_train_days=len(flow_days), ofi_observations=sum(map(len, flow_days))
            )
        if n < OOS:
            continue
        baseline = fit_model(batch, spec["before"], params, gated=spec["base_gate"])
        model = fit_model(batch, spec["after"], params, gated=spec["gate"] and not spec["base_gate"])
        if spec["base_gate"] and spec["gate"] and model:
            model["gate"] = baseline["gate"]
        trace[-1].update(before_model=pin(baseline), after_model=pin(model))
        beta = None if ablation_only or plan and len(flow_days) < OOS else ofi_fit(batch, params)
        recorded = False
        for day in dates:
            cutoff = review_cutoff(day, at)
            test = [
                p
                for p in eligible(panel, [day], names, as_of=cutoff)
                if p["slot"] >= start and planned(p, names)
            ]
            if not test or len(test) != sum(p["slot"] >= start and planned(p, names) for p in panel[day]):
                continue
            if allowed is not None and not all(
                issued_under_rule(p, allowed, spec["before"]) for p in test
            ):
                continue
            trace[-1]["test_observations"] += len(test)
            # No future availability, end-of-day completeness or realized
            # direction is used in the fit, gate selection or baseline.
            pairs = [
                (
                    _issued(p, model),
                    _issued(p, baseline),
                    beta * p["z"]["ofi"]
                    if beta is not None and "ofi" in p["z"] and (not plan or verified_flow(p))
                    else None,
                )
                for p in test
            ]
            if ablation_only:
                # Use the same positive-improvement tail as the registered BY
                # family. T15 reports the opposite (included minus removed).
                daily[day] = [
                    Fraction(str(log_score(p["y"], reduced["mean_bps"], p["win"].sigma_bps)))
                    - Fraction(str(log_score(p["y"], full["mean_bps"], p["win"].sigma_bps)))
                    for p, (reduced, full, _) in zip(test, pairs)
                ]
                continue
            close = instant(days[day]["close_at"])
            deltas = [
                observations(
                    p,
                    mean["mean_bps"],
                    control["mean_bps"],
                    ofi,
                    p.get("issued", instant(p["row"]["features"]["available_at"])),
                    close,
                    cutoff,
                    mean["g_equal_one"],
                )
                for p, (mean, control, ofi) in zip(test, pairs)
            ]
            daily[day] = daily_deltas(deltas)
            if used is not None and all(number(v) for v in daily[day].values()):
                if not recorded:
                    for p in batch:
                        used.setdefault(p["day"], [])
                    recorded = True
                # Daily net scores use only windows with an executable horizon.
                slots = {p["slot"] for p, r in zip(test, deltas) if "net" in r}
                used[day] = sorted(set(used.get(day, [])) | slots)
    return dict(daily=daily, folds=trace, gated=spec["gate"])


def _classify(name, reports, family, trial, spec):
    # A pure g recheck estimates the same coefficients twice. Both controls
    # must actually agree. A new feature still needs the stricter factor screen.
    gate_only = (
        name == "gate_lookup"
        and trial["gated"] is True
        and spec["gate"] is True
        and spec["base_gate"] is False
        and bool(spec["before"])
        and spec["before"] == spec["after"]
        and reports[name + "/without"] == reports[name + "/unit_gate"]
    )
    reasons, result = [], {}
    for key in GAINS:
        tag = name + "/" + key
        row = reports[tag]
        q = family["q_adjusted"].get(tag)
        n = row["paired_sessions"]
        ok = row["status"] == "MEASURED" and n >= OOS
        if key == "without" and not gate_only:
            ok = ok and training.factor_screen(n, row["t"], q)
        elif key == "net":
            ok = ok and (row["mean"] >= 0 or 1 - row["p_raw"] >= 0.05)
        elif key == "unit_gate" and not trial["gated"]:
            ok = True
        elif key == "stress":
            ok = n >= OOS
        else:
            ok = ok and row["t"] > 2
        result[key] = dict(row, excluded_sessions=list(row["excluded_sessions"]), q_adjusted=q, passed=ok)
        if not ok:
            reasons.append(key.upper() + ("_S34_SHORT" if n < OOS else "_DID_NOT_PASS"))
    paired = trial["daily"]
    common = sum(all(number(v) for v in d.values()) for d in paired.values())
    if common < OOS:
        reasons.append("INSUFFICIENT_COMMON_OOS_DAYS")
    return dict(
        reasons=reasons,
        comparisons=result,
        common_sessions=common,
        observed=trial["observed"],
        folds=trial["folds"],
        first=next(iter(paired), None),
        last=next(reversed(paired), None),
        sessions=len(paired),
    )


def validate_trials(specs, days, panel, params, at, *, used=None):
    """Register every comparison before reading outcomes. BY includes failures."""
    hypotheses = [name + "/" + key for name in specs for key in GAINS]
    partitions = list(folds(panel, days))
    reports, trials = {}, {}
    for name, spec in specs.items():
        trial = run_trial(spec, days, panel, partitions, params, at, used=used)
        trials[name] = trial
        common = {d for d, row in trial["daily"].items() if all(number(v) for v in row.values())}
        trial["observed"] = {
            key: sum(number(row[key]) for row in trial["daily"].values()) for key in GAINS
        }
        for key in GAINS:
            clusters = {day: [row[key] if day in common else None] for day, row in trial["daily"].items()}
            reports[name + "/" + key] = training.day_test(
                clusters, aggregation="mean", alternative="greater"
            )
    family = training.family_tests(hypotheses, reports)
    results = {
        name: _classify(name, reports, family, trial, specs[name]) for name, trial in trials.items()
    }
    return family, results
