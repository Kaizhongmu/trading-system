"""Communicate ports for Part 2. All returned state survives a JSON round trip."""
from __future__ import annotations

from copy import deepcopy

from ..core import check, instant
from ..slots import MINUTE
from .lifecycle import activity
from .learn import propose, review_candidates
from .signal_factors import RULE, bounds, features, pin, scope
from .signal_kernel import incumbent, predict, verify_model
from .signal_plan import frozen_plan
from .signal_training import (
    EMBARGO,
    OOS,
    RETEST,
    SEED,
    TRAIN,
    collect,
    eligible,
    fit_model,
    match_observations,
    observed_history,
    ofi_fit,
    parameters,
    standardize,
)

__all__ = ("features", "propose", "train", "predict")


def _pool(factors, proposals, shadow):
    names = list(factors) + ["ofi"]
    names.extend(p["candidate_id"] for p in proposals if p["candidate_id"] != "gate_lookup")
    if shadow:
        names.extend(shadow["fit"].get("factors", []))
    return list(dict.fromkeys(names))


def _seasonal_streak(days, history, target, calendar):
    """Keep gaps in their actual place and early-close histories separate."""
    lengths = {}
    for day, session in days.items():
        opening, close = bounds(session)
        duration = (close - opening) // MINUTE
        lengths[duration] = lengths.get(duration, 0) + 1 if history[day] else 0
    size = 390
    for session in calendar or ():
        if session["session_date"] == target and session.get("open_at"):
            opening, close = bounds(session)
            size = (close - opening) // MINUTE
            break
    return size, lengths.get(size, 0)


def train(
    *,
    settings,
    at,
    samples,
    previous,
    weekly,
    candidates,
    calendar=None,
    mode="replay",
    receipts=(),
    observed=None,
):
    """Offline only. Nightly failures preserve the last accepted coefficients."""
    from . import retirement

    check(type(weekly) is bool and mode in ("fixture", "local", "replay"), "TRAINING_MODE")
    stamp, options = instant(at), parameters(settings)
    if previous is not None:
        verify_model(previous, settings, stamp)
        check(mode == previous["mode"], "CROSS_ENVIRONMENT_MODEL")
    old = previous or {}
    days, target, rows, failures = collect(samples, calendar, settings, at)
    dates = list(days)
    latest = dates[-1] if dates else None
    proposals, decisions = review_candidates(candidates, dates, at, old, settings=settings)
    pending = deepcopy(old.get("candidate_pool", {}))
    for card in proposals:
        pending[card["candidate_id"]] = dict(card=deepcopy(card), status="PENDING", reasons=[])
    waiting = [entry["card"] for entry in pending.values() if entry["status"] in ("PENDING", "QUEUED")]
    state = dict(
        scope=scope(settings),
        fit_at=at,
        effective_from=target,
        candidate_pool=pending,
        mode=mode,
        production=False,
        orders=False,
        published=False,
        parameters=options,
        active=deepcopy(old.get("active")),
        study=deepcopy(old.get("study")),
        shadow=deepcopy(old.get("shadow")),
        retirement=deepcopy(old.get("retirement")),
        rejections=deepcopy(old.get("rejections", [])),
        last_review=old.get("last_review"),
        last_fit=old.get("last_fit"),
        proposal_counts=deepcopy(old.get("proposal_counts", {})),
        last_tests=deepcopy(old.get("last_tests", {})),
        candidate_decisions=decisions,
        ofi_beta=old.get("ofi_beta"),
        gaps=[],
        factor_reviews=[],
        learning_count=len(proposals),
    )
    if latest and proposals:
        counts = state["proposal_counts"]
        counts[latest] = counts.get(latest, 0) + len(proposals)
    gaps = state["gaps"]
    if not calendar:
        gaps.append("NO_TRAINING_CALENDAR")
    running = incumbent(state)
    names = running.get("factors", list(SEED))
    pool = _pool(names, waiting, state["shadow"])
    history, observation_errors = rows, {}
    if observed is not None:
        history, observation_errors = observed_history(observed, days, settings, at, pool)
        match_observations(rows, history, failures)
        if observation_errors:
            gaps.append("EXCLUDED_RAW_OBSERVATIONS")
    if failures:
        gaps.append("EXCLUDED_TRAINING_INPUTS")
    complete = sum(bool(group) for group in rows.values())
    duration, streak = _seasonal_streak(days, history, target, calendar)
    if streak < RULE["sessions"]:
        gaps.append("R02_WARMUP")
    if streak < RULE["winsor_sessions"]:
        gaps.append("S28_WARMUP")
    if complete < TRAIN + EMBARGO + OOS:
        gaps.append("NO_COMPLETE_OUT_OF_SAMPLE")
    due = (
        latest is not None
        and sum(state["last_review"] is None or d > state["last_review"] for d in dates) >= RETEST
    )
    refit = bool(weekly and latest and state["last_fit"] != latest)
    needs_fit = refit or (due and bool(running)) or (bool(waiting) and complete >= TRAIN + EMBARGO + OOS)
    panel, seasonal = standardize(days, rows, settings["minutes"], pool, fit=needs_fit, history=history)
    state["seasonal"] = seasonal
    state["factor_pool"] = pool
    info = dict(
        closed_sessions=len(dates),
        complete_sessions=complete,
        exclusions=failures,
        observations=sum(len(g) for g in rows.values()),
        warmup_observations=sum(
            p["row"]["prediction"].get("model_used") == "WARMUP_DRIFT"
            for group in rows.values()
            for p in group.values()
        ),
        seasonal_source="RAW_FEATURES" if observed is not None else "LABELED_ONLY",
        seasonal_duration=duration,
        seasonal_streak=streak,
        observed_sessions=sum(bool(g) for g in history.values()),
        observed_slots=sum(len(g) for g in history.values()),
        observation_exclusions=observation_errors,
        weekly=weekly,
        refit=False,
        through=latest,
        embargo_sessions=EMBARGO,
        fit_dates=[],
        review_due=due,
        shadow_days=0,
        live_day_credit=0,
    )
    state["training"] = info
    train_dates = dates[-TRAIN - EMBARGO : -EMBARGO]
    if refit:
        batch = eligible(panel, train_dates, names, as_of=stamp)
        info["fit_dates"] = sorted(set(p["day"] for p in batch))
        if names and len(info["fit_dates"]) >= 2:
            study = fit_model(batch, names, options)
            state["study"] = study
            info["refit"] = True
            state["last_fit"] = latest
        elif names:
            gaps.append("NO_ELIGIBLE_REGIME_WINDOW")
        beta = ofi_fit(eligible(panel, train_dates, ["ofi"], as_of=stamp), options)
        if beta is not None:
            state["ofi_beta"] = beta
    if state["ofi_beta"] is None:
        gaps.append("NO_FITTED_TRUE_OFI")
    if info["refit"] and state["active"] and not state["shadow"] and len(info["fit_dates"]) >= OOS:
        baseline = state["active"]
        updated = deepcopy(state["study"])
        updated["gate"] = deepcopy(baseline.get("gate", {}))
        with activity("adjust", part="refit"):
            state["active"] = dict(updated, evidence=baseline["evidence"], effective_from=target)
            info["validated_rule_refit"] = True
    retirement.sync(state)
    if due and running:
        from .signal_review import factor_watch

        with activity("review", part="factors"):
            state["factor_reviews"] = factor_watch(panel, names, train_dates, stamp)
            retirement.review(state, days, panel, stamp)
            state["last_review"] = latest
    state["failure_warnings"] = [
        dict(
            factor_id=report["factor"],
            review_ref=pin(report),
            reason=report["status"],
            proposal="test removal" if report["status"] == "REVIEW_REMOVAL" else "test downweight",
        )
        for report in state["factor_reviews"]
        if report["status"].startswith("REVIEW_")
    ]
    if state["shadow"] or waiting or ((refit or due) and (state["study"] or state["active"])):
        from .signal_review import advance

        with activity("review", part="candidates") as reviewed:
            advance(state, days, panel, waiting, names, at, receipts)
            decisions_seen = {item.get("status") for item in state["candidate_decisions"]}
            if decisions_seen & {"ROLLBACK_ALERT", "UNVERIFIED_RETIREMENT"}:
                reviewed("paused", "held")
            elif state["shadow"] or decisions_seen & {"SHADOW", "QUEUED"}:
                reviewed("waiting", "approval")
            elif "PENDING" in decisions_seen:
                reviewed("waiting", "samples")
            elif decisions_seen & {"REJECTED", "SHADOW_LOSS"}:
                reviewed("completed", "retained")
            elif not decisions_seen:
                reviewed("completed", "empty")
    for item in state["candidate_decisions"]:
        key = item["candidate_id"]
        if key in pending and "INVALID_CANDIDATE_OR_COOLDOWN" not in item["reasons"]:
            pending[key].update(status=item["status"], reasons=item["reasons"])
    if not state["active"]:
        gaps.append("NO_VALIDATED_MODEL")
    selected = incumbent(state)
    state["regimes"] = selected.get("regimes", {})
    state["factors"] = selected.get("factors", [])
    if selected or state["shadow"]:
        state["warmup_plan"] = frozen_plan(selected, state["shadow"], settings["minutes"])
        info["warmup_plan"] = state["warmup_plan"]
    state["seasonal_version"] = pin(seasonal)
    state["version"] = pin([state["scope"], options, selected, state["ofi_beta"]])
    retirement.seal(state)
    state["digest"] = pin(state)
    return state
