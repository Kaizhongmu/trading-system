"""Nightly review and append-only shadow accounting within the research book."""
from __future__ import annotations

from copy import deepcopy
from math import fsum

from .. import training
from ..core import check, instant
from ..slots import MINUTE, latency_status
from . import retirement
from .signal_checks import (
    CONTROLS,
    GAINS,
    daily_deltas,
    issued_under_rule,
    observations,
    planned,
    review_cutoff,
    validate_trials,
)
from .signal_factors import number, pin
from .signal_kernel import eligible_shadow, incumbent, paired_issue, verified
from .signal_plan import complete_day, comparison_plan
from .signal_training import EMBARGO, OOS, SHADOW, TRAIN, complete_flow_batches, eligible, fit_model


def _shadow_day(slot_rows, shadow, close, now):
    if not complete_day(slot_rows) or any(p["ready"] > now for p in slot_rows):
        return None
    pairs, refs, full_day = [], [], []
    expected = set(shadow["fit"].get("factors", [])) | set((shadow["incumbent"] or {}).get("factors", []))
    plan = shadow.get("comparison_plan")
    if plan is not None and pin(plan) != pin(
        comparison_plan(expected, slot_rows[0]["row"]["features"]["scope"][3])
    ):
        return None
    frozen = (slot_rows[0]["row"].get("prediction") or {}).get("transform_at")
    for p in slot_rows:
        pred = p["row"].get("prediction")
        if plan:
            if not verified(pred) or pred.get("comparison_plan") != plan:
                return None
            feature = p["row"]["features"]
            opening = p["end"] - (p["slot"] + 1) * feature["scope"][3] * MINUTE
            if (
                pred.get("transform_at") != frozen
                or feature.get("transform_at", frozen) != frozen
                or not eligible_shadow(shadow, frozen, p["day"], opening)
                or pred["features_digest"] != p["row"]["features"]["digest"]
                or pred["card_version"] != p["card"]["version"]
                or pred["day"] != p["day"]
                or pred["slot"] != p["slot"]
                or instant(shadow["started_at"]) >= instant(pred["issued_at"])
                or latency_status(instant(pred["issued_at"]) - p["end"]) != "READY"
            ):
                return None
            full_day.append(
                [
                    p["slot"],
                    pred["digest"],
                    p["y"],
                    p["ready"].isoformat(),
                    p.get("comparison_ref"),
                    pin(p["row"]["execution"]) if p["row"].get("execution") else None,
                ]
            )
            if p["slot"] < plan["first_slot"]:
                if pred.get("pair_applicable") is not False or pred.get("shadow") is not None:
                    return None
                continue
            if p.get("comparison_mode") != "TRUE_OFI" or not p.get("comparison_ref"):
                return None
            if not number(pred.get("standardized", {}).get("ofi")) or not paired_issue(
                pred, shadow, card=p["card"], features=feature
            ):
                return None
        if not planned(p, expected):
            continue
        if (
            not verified(pred)
            or pred.get("model_used") == "WARMUP_DRIFT"
            or not pred.get("pair_applicable", True)
        ):
            return None
        contender = pred.get("shadow")
        issued = instant(pred["issued_at"])
        if "plan_digest" in pred and (
            not contender
            or set(pred["forecast_factors"]) != set((shadow["incumbent"] or {}).get("factors", []))
            or set(pred["shadow_factors"]) != set(shadow["fit"].get("factors", []))
            or set(contender.get("contributions", {})) != set(pred["shadow_factors"])
        ):
            return None
        if shadow["candidate_id"].startswith(retirement.PREFIX) and (
            not contender
            or not issued_under_rule(p, shadow["control_versions"], shadow["incumbent"]["factors"])
            or set(contender.get("contributions", {})) != set(shadow["fit"]["factors"])
        ):
            return None
        if (
            not contender
            or contender["version"] != shadow["version"]
            or pred["features_digest"] != p["row"]["features"]["digest"]
            or pred["ofi_mode"] != "TRUE_OFI"
            or pred["controls"]["ofi"] is None
            or pred["card_version"] != p["card"]["version"]
            or pred["day"] != p["day"]
            or pred["slot"] != p["slot"]
            or pred["cost_bps"] != p["cost"]
            or pred["sigma_bps"] != p["win"].sigma_bps
            or contender["sigma_bps"] != pred["sigma_bps"]
            or instant(shadow["started_at"]) >= issued
            or issued >= p["ready"]
            or latency_status(issued - p["end"]) != "READY"
        ):
            return None
        pairs.append(
            observations(
                p,
                contender["mean_bps"],
                pred["mean_bps"],
                pred["controls"]["ofi"],
                issued,
                close,
                now,
                contender["g_equal_one"],
            )
        )
        refs.append([pred["digest"], p["y"], p["ready"].isoformat()])
    daily = daily_deltas(pairs)
    if not all(number(x) for x in daily.values()):
        return None
    if plan:
        return dict(
            deltas=daily,
            samples=pin([shadow["version"], plan, full_day]),
            observations=len(refs),
            primary=len(full_day),
            first_slot=plan["first_slot"],
        )
    return dict(deltas=daily, samples=pin(refs), observations=len(refs))


def _receipt_ok(item, day, row, shadow, now, session):
    """Only the independent live ledger can supply a verified day receipt."""
    return bool(
        item
        and item.get("mode") == "local"
        and item.get("verified") is True
        and item.get("day") == day
        and item.get("candidate") == shadow["version"]
        and item.get("samples") == row["samples"]
        and item.get("review_ref")
        and item.get("available_at")
        and item.get("reviewed_at")
        and item.get("seen")
        and instant(session["close_at"])
        <= instant(item["available_at"])
        <= instant(item["reviewed_at"])
        <= instant(item["seen"])
        <= now
    )


def assess_shadow(state, days, panel, at, receipts):
    current = state["shadow"]
    info = state["training"]
    name = current["candidate_id"]
    if name.startswith(retirement.PREFIX) and not retirement.valid_shadow(state, current):
        # Older experiments may have started an unqualified removal. They
        # cannot inherit receipts or alter the incumbent after an upgrade.
        status = "UNVERIFIED_RETIREMENT"
        retirement.close_shadow(state, current, status, at)
        state["candidate_decisions"].append(
            dict(candidate_id=name, status=status, version=current["version"], reasons=["T15_REQUIRED"])
        )
        state["completed_shadow"], state["shadow"] = current, None
        info.update(shadow_days=0, live_day_credit=0)
        return
    now = instant(at)
    reviewed = {r["day"]: r for r in receipts}
    check(len(reviewed) == len(receipts), "DUPLICATE_SHADOW_RECEIPTS")
    seen_refs = {r["ref"] for r in current["ledger"].values() if r.get("ref")}
    for day, session in days.items():
        if day < current["effective_from"] or day in current["ledger"]:
            continue
        try:
            cutoff = review_cutoff(day, now)
            row = _shadow_day(panel[day], current, instant(session["close_at"]), cutoff)
            receipt = reviewed.get(day)
            verified_day = bool(
                row
                and state["mode"] == "local"
                and _receipt_ok(receipt, day, row, current, cutoff, session)
                and all(p["ready"] <= instant(receipt["available_at"]) for p in panel[day])
            )
            if verified_day:
                check(receipt["review_ref"] not in seen_refs, "REUSED_SHADOW_RECEIPT")
                seen_refs.add(receipt["review_ref"])
        except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
            row, verified_day = None, False
        current["ledger"][day] = dict(
            day=day, valid=verified_day, paired=row, ref=receipt["review_ref"] if verified_day else None
        )
    ledger = current["ledger"]
    run = []
    for entry in ledger.values():
        if not entry["valid"]:
            run.clear()
        else:
            run.append(entry)
    current["live_streak"] = info["live_day_credit"] = len(run)
    info["shadow_days"] = sum(bool(entry["paired"]) for entry in ledger.values())
    if len(run) < SHADOW:
        return
    recent = run[-SHADOW:]

    def series(key):
        return [(item["day"], item["paired"]["deltas"][key]) for item in recent]

    trend = training.shadow_deterioration(series("without"))
    means = {key: fsum(x for _, x in series(key)) / SHADOW for key in GAINS}
    info["shadow_review"] = dict(averages=means, rollback_alert=trend["shadow_alert"])
    if (
        not trend["shadow_alert"]
        and all(means[k] > 0 for k in CONTROLS)
        and means["net_increment"] > 0
        and means["net"] >= 0
        and (not current["fit"].get("gate") or means["unit_gate"] > 0)
    ):
        # A reviewed research version can become the next book's comparator.
        # No authority to publish, alter an external model or place an order.
        from .lifecycle import activity

        with activity("adjust", part="research"):
            state["active"] = dict(
                current["fit"], evidence=current["version"], effective_from=state["effective_from"]
            )
            status = "VALIDATED_RESEARCH"
    else:
        status = "ROLLBACK_ALERT" if trend["shadow_alert"] else "SHADOW_LOSS"
        pending = state.get("candidate_pool", {}).get(name)
        if pending:
            card = pending["card"]
            state["rejections"].append(
                dict(
                    identity=name,
                    rule_key=card["rule_key"],
                    rejected_at=at,
                    session=info["through"],
                    evidence_keys=[card["source"]["evidence_key"]],
                )
            )
    if name.startswith(retirement.PREFIX):
        retirement.close_shadow(state, current, status, at)
    state["candidate_decisions"].append(
        dict(candidate_id=current["candidate_id"], status=status, version=current["version"], reasons=[])
    )
    state["completed_shadow"] = current
    state["shadow"] = None


def _spec(before, after, *, base_gate=False, gate=False):
    return dict(before=list(before), after=list(after), base_gate=base_gate, gate=gate)


def _specs(state, names, proposals):
    specs = {}
    active_gate = bool(incumbent(state).get("gate"))
    if state["training"]["review_due"] and not state["shadow"]:
        specs.update(retirement.proposals(state))
    if names and state["training"]["refit"] and not state["active"]:
        specs["seed"] = _spec([], names)
    if names and state["training"]["refit"] and not active_gate:
        specs["gate_lookup"] = _spec(names, names, gate=True)
    for card in proposals:
        key = card["candidate_id"]
        if key == "gate_lookup":
            if names:
                specs[key] = _spec(names, names, gate=True)
        else:
            after = [
                n
                for n in names
                if not (card["group"] == "threshold_changes" and n == "c2_doji_body_ratio")
            ]
            specs[key] = _spec(names, [*after, key], base_gate=active_gate, gate=active_gate)
    for spec in specs.values():
        spec["comparison_plan"] = comparison_plan([*spec["before"], *spec["after"]], state["scope"][3])
    return specs


def _open(state, name, spec, panel, at, results):
    removal = name.startswith(retirement.PREFIX)
    if removal and not retirement.may_open(state, name, results):
        return False
    dates = [d for d in panel if d <= state["training"]["through"]][-TRAIN - EMBARGO : -EMBARGO]
    common = list(dict.fromkeys([*spec["before"], *spec["after"]]))
    plan = spec["comparison_plan"]
    groups = complete_flow_batches(panel, dates, plan["first_slot"], instant(at), names=common)
    batch = [p for group in groups for p in group]
    if len({p["day"] for p in batch}) < OOS or not state["effective_from"]:
        return False
    fit = fit_model(
        batch, spec["after"], state["parameters"], gated=spec["gate"] and not spec["base_gate"]
    )
    if removal and not spec["after"]:
        fit = dict(factors=[], regimes={}, gate={})
    if spec["base_gate"] and spec["gate"]:
        fit["gate"] = deepcopy(incumbent(state)["gate"])
    version = pin([name, state["scope"], spec, fit, at, results])
    state["shadow"] = dict(
        version=version,
        comparison_plan=deepcopy(plan),
        candidate_id=name,
        fit=fit,
        started_at=at,
        effective_from=state["effective_from"],
        ledger={},
        live_streak=0,
        validation=results,
        incumbent=deepcopy(state["active"] or (state["study"] if name != "seed" else None)),
    )
    if removal:
        key = name[len(retirement.PREFIX) :]
        state["shadow"]["retirement_ref"] = state["retirement"]["factors"][key]["request"]["evidence"]
        state["shadow"]["removal_spec"] = deepcopy(spec)
        state["shadow"]["control_versions"] = []
    return True


def advance(state, days, panel, proposals, names, at, receipts):
    if state["shadow"]:
        assess_shadow(state, days, panel, at, receipts)
        if not state["shadow"]:
            return
    info = state["training"]
    decisions = state["candidate_decisions"]
    ready = info["complete_sessions"] >= TRAIN + EMBARGO + OOS
    specs = _specs(state, names, proposals)
    if not specs:
        return
    info["comparison_plans"] = {name: spec["comparison_plan"] for name, spec in specs.items()}
    if not ready:
        for key in specs:
            decisions.append(dict(candidate_id=key, status="PENDING", reasons=["S31_S34_WARMUP"]))
        return
    # An already used out-of-sample interval must not count a second time.
    registered = {c["candidate_id"]: c["session"] for c in proposals}
    for name in list(specs):
        last = (
            max(
                state["last_tests"].get(name, ""),
                registered.get(name, ""),
                specs[name].get("after_day", ""),
            )
            or None
        )
        specs[name]["after_day"] = last
        if last and sum(day > last for day in days) < OOS:
            decisions.append(dict(candidate_id=name, status="PENDING", reasons=["FRESH_OOS_REQUIRED"]))
            del specs[name]
    if not specs:
        return
    family, reviews = validate_trials(specs, days, panel, state["parameters"], instant(at))
    info["family"] = family
    by_key = {c["candidate_id"]: c for c in proposals}
    for key, spec in specs.items():
        result = reviews[key]
        reasons = result["reasons"]
        if result["sessions"] >= OOS:
            state["last_tests"][key] = result["last"]
        if key.startswith(retirement.PREFIX):
            state["factor_reviews"].append(
                dict(factor=key.split("/", 1)[1], ablation=result["comparisons"]["without"])
            )
        if reasons:
            status = "REJECTED" if result["common_sessions"] >= OOS else "PENDING"
        elif state["shadow"]:
            status = "QUEUED"
        elif _open(state, key, spec, panel, at, result):
            status = "SHADOW"
        else:
            status = "PENDING"
            reasons = ["REFIT_OR_NEXT_SESSION_UNAVAILABLE"]
        decisions.append(dict(candidate_id=key, status=status, reasons=reasons, review=result))
        if key.startswith(retirement.PREFIX):
            retirement.set_status(state, key, status)
        if status == "REJECTED" and key in by_key:
            card = by_key[key]
            state["rejections"].append(
                dict(
                    identity=key,
                    rule_key=card["rule_key"],
                    rejected_at=at,
                    session=info["through"],
                    evidence_keys=[card["source"]["evidence_key"]],
                )
            )


def factor_watch(panel, names, dates, at):
    """S35 surveillance of issued contributions. No refit or promotion here."""
    from ..calibration import log_score

    reports = []
    for key in names:
        daily = []
        for day in dates[-SHADOW:]:
            paired = []
            for p in eligible(panel, [day], [], as_of=review_cutoff(day, at)):
                if not planned(p, names):
                    continue
                pred = p["row"].get("prediction")
                if (
                    not verified(pred)
                    or pred["features_digest"] != p["row"]["features"]["digest"]
                    or type(pred.get("contributions")) is not dict
                    or not number(pred["contributions"].get(key))
                ):
                    paired.clear()
                    break
                mean, sigma = pred["mean_bps"], pred["sigma_bps"]
                other = mean - pred["contributions"][key]
                paired.append(log_score(p["y"], mean, sigma) - log_score(p["y"], other, sigma))
            daily.append((day, fsum(paired) / len(paired) if paired else None))
        observed = [v for _, v in daily if v is not None]
        mean = fsum(observed) / len(observed) if observed else None
        watch = training.shadow_deterioration(daily) if len(observed) == SHADOW else None
        status = (
            "INSUFFICIENT_PAIRS"
            if watch is None
            else "REVIEW_REMOVAL"
            if watch["shadow_alert"]
            else "REVIEW_DOWNWEIGHT"
            if mean < 0
            else "RETAIN"
        )
        reports.append(
            dict(
                factor=key,
                status=status,
                day_count=len(observed),
                gain_nats=mean,
                method="issued_contribution_exclusion",
                dates=list(dates[-SHADOW:]),
                t=watch["test"].get("t") if watch else None,
            )
        )
    return reports
