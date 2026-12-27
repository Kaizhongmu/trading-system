"""Frozen Part 2 mixture. Training and serving call exactly the same kernel."""
from __future__ import annotations

from copy import deepcopy
from datetime import date
from functools import lru_cache
from math import erfc, expm1, fsum, isclose, sqrt

from .. import conditional_gate, kernel
from ..core import check, instant
from ..costs import cost_display
from ..slots import HORIZON, MINUTE, Window
from .candle_signal import component
from .signal_factors import REGIMES, _volume, normalize, number, pin, scope, shares, slot_clock
from .signal_plan import check_warmup, first_slot, frozen_plan, slot_fields


@lru_cache(maxsize=16)
def _plan(profile, width, sigma):
    """Freeze all D161-171 window lookups together, including early closes."""
    horizon = 6 // width
    result = []
    for slot in range(len(profile) - horizon):
        future = fsum(profile[slot + 1 : slot + 1 + horizon])
        remaining = fsum(profile[slot + 1 :])
        if not future or not remaining:
            result.append(None)
            continue
        risk = sigma * sqrt(future / fsum(profile))
        result.append((future / remaining, risk))
    return tuple(result)


def window(card, slot, end, duration, width):
    sigma = card["sigma_day"]
    check(number(sigma) and sigma > 0 and number(card["mu_id"]), "INVALID_PRIOR")
    plan = _plan(tuple(shares(card, duration, width)), width, sigma)
    check(type(slot) is int and 0 <= slot < len(plan) and plan[slot], "NO_VARIANCE_WINDOW")
    fraction, risk = plan[slot]
    return Window(end.isoformat(), (end + HORIZON).isoformat(), fraction, risk, risk * 0.5)


def probabilities(card):
    probs = card["regime"]
    check(
        type(probs) is dict
        and set(probs) == set(REGIMES)
        and all(number(p) and 0 <= p <= 1 for p in probs.values())
        and abs(fsum(probs.values()) - 1) < 1e-12,
        "REGIME_PROBABILITY",
    )
    # Accept only floating rounding error. Make the shared exact-sum check stable.
    out = dict(trend=probs["trend"], range_bound=probs["range"], event=probs["event"])
    highest = max(out, key=out.get)
    out[highest] = 1 - fsum(p for key, p in out.items() if key != highest)
    return out


def major_event(event, end):
    if not event:
        return False
    known = instant(event["available_at"])
    check(
        known < end
        and number(event["intensity"])
        and 0 <= event["intensity"] <= 1
        and type(event["major"]) is bool,
        "EVENT_CLOCK_OR_SCOPE",
    )
    assessed = instant(event["assessed_at"]) if event.get("assessed_at") else known
    check(assessed <= known, "EVENT_CLOCK_OR_SCOPE")
    return event["major"] and event["intensity"] >= 0.8 and end - assessed < 10 * MINUTE


def branch(card, probs, major):
    q = card.get("q_sigma")
    if q is None:
        return "no_quantile"
    return conditional_gate.branch(
        probs, major_news=major, q_sigma=q, mu_id_bps=card["mu_id"], sigma_day_bps=card["sigma_day"]
    )


def drift(win, mu, realized):
    return max(-win.cap_bps, min(win.cap_bps, (mu - realized) * win.fraction))


def factor_mix(probs, regimes):
    if not regimes:
        return kernel.FrozenWeights(())
    return kernel.mix(
        probs, dict(trend=regimes["trend"], range_bound=regimes["range"], event=regimes["event"])
    )


def estimate(win, card, realized, z, fit, *, major=False, candle=None):
    probs = probabilities(card)
    key = branch(card, probs, major)
    weights = factor_mix(probs, fit.get("regimes"))
    check(all(name in z and number(z[name]) for name, _ in weights.entries), "FACTOR_NOT_READY")
    use_gate = fit.get("gate", {})
    if key in ("no_quantile", "unclassified", "extreme_unclassified") or not use_gate:
        g = 1.0
    else:
        g = kernel.lookup(use_gate, key, validated=True, beats_unit=True)[1]
    baseline, terms, mean = kernel.kernel(win, card["mu_id"], realized, weights, g, z)
    check(number(mean) and number(realized), "MODEL_OVERFLOW")
    unit = kernel.kernel(win, card["mu_id"], realized, weights, 1.0, z)[2] if g != 1 else mean
    adjustment = {}
    if candle is not None:
        check(number(candle), "CANDLE_SCORE")
        mean += g * candle
        unit += candle
        adjustment["candle_bps"] = g * candle
    return dict(
        **adjustment,
        mean_bps=mean,
        drift=baseline,
        gate=g,
        gate_branch=key,
        g_equal_one=unit,
        contributions=dict(terms),
        sigma_bps=win.sigma_bps,
        p_up=0.5 * erfc(-mean / win.sigma_bps / sqrt(2)),
        percent=100 * expm1(mean / 10000),
    )


def drift_comparison(mode, prediction, card, *, at):
    """A frozen research comparator. It never enters the incumbent, training or live journal."""
    if (
        mode not in ("fixture", "replay")
        or not card
        or not card.get("day_slot")
        or prediction.get("mean_bps") is None
        or prediction.get("model_used") == "WARMUP_DRIFT"
    ):
        return None
    risk = prediction["sigma_bps"]
    prior = card["mu_id"] * (risk / card["sigma_day"]) ** 2
    delta = min(0.5 * risk, max(-0.5 * risk, prior))
    mu = delta + (prediction["mean_bps"] - prediction["drift"])
    return dict(
        version="SV120-D1",
        issued_at=at,
        primary=prediction["digest"],
        card=card["version"],
        sigma_bps=risk,
        drift=delta,
        mean_bps=mu,
        p_up=0.5 * erfc(-mu / risk / sqrt(2)),
    )


def stopped(*gaps):
    return dict(
        status="NO_PREDICTION",
        mean_bps=None,
        sigma_bps=None,
        p_up=None,
        drift=None,
        gate=None,
        contributions={},
        cost_bps=None,
        direction="NONE",
        controls=dict(zero=None, market=None, ofi=None),
        shadow=None,
        gaps=list(dict.fromkeys(gaps)),
        published=False,
        production=False,
        orders=False,
    )


def verified(record):
    return type(record) is dict and record.get("digest") == pin(
        {k: v for k, v in record.items() if k != "digest"}
    )


def verify_model(model, settings, before):
    check(
        verified(model)
        and model["scope"] == scope(settings)
        and instant(model["fit_at"]) < before
        and model["production"] is False
        and model["orders"] is False,
        "UNFROZEN_OR_MISMATCHED_MODEL",
    )


def incumbent(model):
    comparison = model["shadow"]["incumbent"] if model.get("shadow") else model.get("study")
    return model.get("active") or comparison or {}


def eligible_shadow(trial, frozen, day, opening):
    """A comparison can use only a choice already frozen before the open."""
    try:
        return (
            date.fromisoformat(trial["effective_from"]).isoformat() == trial["effective_from"] <= day
            and instant(trial["started_at"]) <= instant(frozen) < opening
        )
    except (KeyError, ValueError, TypeError, OverflowError):
        return False


def paired_issue(prediction, trial, *, card=None, features=None):
    """The trial must be sealed with this issue, never added after a label."""
    paired = prediction.get("shadow")
    if not (
        prediction.get("pair_applicable") is True
        and verified(paired)
        and paired.get("version") == trial["version"]
        and paired.get("issued_at") == prediction["issued_at"]
        and number(paired.get("drift"))
        and paired["drift"] == prediction.get("drift")
        and number(paired.get("sigma_bps"))
        and paired["sigma_bps"] == prediction.get("sigma_bps")
        and number(paired.get("mean_bps"))
        and number(paired.get("g_equal_one"))
        and number(paired.get("gate"))
        and type(paired.get("contributions")) is dict
        and set(paired["contributions"]) == set(trial["fit"].get("factors", []))
        and all(number(x) for x in paired["contributions"].values())
        and 0.5 <= paired["gate"] <= 2
    ):
        return False
    # The kernel adds terms in sorted factor order, with the gate already applied.
    terms = [paired["contributions"][k] for k in sorted(paired["contributions"])]
    if not number(paired.get("candle_bps", 0)) or paired["mean_bps"] != paired["drift"] + sum(
        terms
    ) + paired.get("candle_bps", 0):
        return False
    if card is not None and features is not None and "duration" in features:
        try:
            end = instant(prediction["slot_end"])
            win = window(card, prediction["slot"], end, features["duration"], features["scope"][3])
            expected = estimate(
                win,
                card,
                features["r_sofar_bps"],
                prediction["standardized"],
                trial["fit"],
                major=major_event(prediction.get("event"), end),
                candle=component(features, win.sigma_bps),
            )
            return all(paired.get(k) == v for k, v in expected.items())
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError, ZeroDivisionError):
            return False
    return isclose(
        paired["g_equal_one"],
        paired["drift"] + (sum(terms) + paired.get("candle_bps", 0)) / paired["gate"],
        abs_tol=1e-10,
        rel_tol=1e-12,
    )


def finish_issue(features, prediction, at):
    """Use the completion time for the signed forecast and any cost decision."""
    if not prediction or prediction.get("mean_bps") is None:
        return features, prediction
    check(instant(prediction["issued_at"]) <= instant(at), "BACKWARDS_ISSUE")
    result = dict(prediction, input_cutoff=prediction["issued_at"], issued_at=at)
    receipt = features["quality"].get("cost_receipt")
    if result["cost_bps"] is not None and (not receipt or instant(at) >= instant(receipt["valid_until"])):
        features = dict(features, cost_bps=None, quality=dict(features["quality"], cost_expired=True))
        features["digest"] = pin({k: v for k, v in features.items() if k != "digest"})
        display = cost_display(result["mean_bps"], None, "")
        result.update(
            cost_bps=None,
            cost=display,
            direction=display["direction"],
            features_digest=features["digest"],
            limitations=list(dict.fromkeys([*result["limitations"], "UNVERIFIED_COST"])),
        )
    if result.get("shadow"):
        trial = dict(result["shadow"], issued_at=at)
        trial["digest"] = pin({k: v for k, v in trial.items() if k != "digest"})
        result["shadow"] = trial
    result["digest"] = pin({k: v for k, v in result.items() if k != "digest"})
    return features, result


def transformed(features, model):
    """Use the exact frozen slot transform for issue, comparison and review."""
    width, slot = features["scope"][3], features["slot"]
    restart = features["quality"]["restart_minute"]
    profile = model["seasonal"].get(str(features["duration"]), {})
    raw = features["raw"].copy()
    raw["volume_ratio"] = _volume(profile, slot, raw["volume"])
    z = normalize(
        profile, slot, raw, [k for k in model["factor_pool"] if slot >= first_slot(k, width, restart)]
    )
    return raw, z


def check_transform(pred, features, model, *, isolate_trial=False):
    check(
        model
        and pred["state_digest"] == model["digest"]
        and pred["model_version"] == model["version"]
        and pred["seasonal_version"] == model["seasonal_version"]
        and features["scope"] == model["scope"]
        and features["transform_at"] == pred["transform_at"] == model["fit_at"],
        "TRANSFORM_VERSION",
    )
    _, expected = transformed(features, model)
    if expected == pred.get("standardized"):
        return True
    # An erroneous trial-only input must never hide a valid issued primary.
    if isolate_trial and type(pred.get("standardized")) is dict:
        actual = pred["standardized"]
        used = set(incumbent(model).get("factors", ()))
        if model.get("ofi_beta") is not None and features["ofi_mode"] == "TRUE_OFI":
            used.add("ofi")
        if all(actual.get(k) == expected.get(k) for k in used):
            return False
    raise ValueError("FROZEN_FACTOR_MISMATCH")


def predict(*, settings, at, session, slot, features, card, model, event=None):
    """Never republish a previous value, even on failure to load a model."""
    try:
        if features.get("gaps"):
            return stopped(*features["gaps"])
        width = settings["minutes"]
        opening, close, index, end = slot_clock(session, width, at)
        check(
            verified(features)
            and type(slot) is int
            and slot == index == features["slot"]
            and instant(features["slot_end"]) == end <= instant(features["available_at"]) <= instant(at)
            and features["scope"] == scope(settings)
            and features["day"] == session["session_date"]
            and features["card_digest"] == pin(card)
            and features["duration"] == (close - opening) // MINUTE,
            "FEATURE_SCOPE",
        )
        check(model is not None, "NO_FROZEN_MODEL")
        verify_model(model, settings, opening)
        check(features.get("transform_at", model["fit_at"]) == model["fit_at"], "TRANSFORM_CLOCK")
        check(
            model.get("effective_from") is None or model["effective_from"] <= features["day"],
            "MODEL_NOT_EFFECTIVE",
        )
        active = model.get("active")
        fit = incumbent(model)
        shadow = model.get("shadow")
        plan = frozen_plan(fit, shadow, width)
        check(model.get("warmup_plan", plan) == plan, "MODEL_WARMUP_PLAN")
        restart = features["quality"]["restart_minute"]
        check(type(restart) is int and 0 <= restart <= slot * width, "INTERRUPTION")
        if plan["factors"]:
            check(fit.get("regimes"), "MODEL_FACTOR_SET")
            if restart:
                # A real interruption never qualifies for the opening drift.
                # Resume the same fit only after its full fresh lookback.
                check(
                    all(slot >= first_slot(k, width, restart) for k in plan["factors"]),
                    "INTERRUPTION",
                )
        fields = slot_fields(plan, slot)
        warming = not fields["factor_applicable"]
        duration = features["duration"]
        raw, z = transformed(features, model)
        win = window(card, slot, end, duration, width)
        news = major_event(event, end)
        if warming:
            check_warmup(features, raw, z, plan, slot)
        if "day_slot" in card:
            check(
                features.get("candle", {}).get("ref") == card["day_slot"]["parameters"]["ref"],
                "CANDLE_SCOPE",
            )
        else:
            check("candle" not in features, "CANDLE_SCOPE")
        # Retain the original explicit opening-drift contract of a fitted model.
        candle = None if warming else component(features, win.sigma_bps)
        result = estimate(
            win, card, features["r_sofar_bps"], z, {} if warming else fit, major=news, candle=candle
        )
        cost = features["cost_bps"]
        receipt = features["quality"]["cost_receipt"]
        if cost is not None and (not receipt or instant(at) >= instant(receipt["valid_until"])):
            cost = None
        display = cost_display(result["mean_bps"], cost, receipt["verified_ref"] if receipt else "")
        ofi_beta = model.get("ofi_beta")
        ofi = (
            ofi_beta * z["ofi"]
            if ofi_beta is not None and "ofi" in z and features["ofi_mode"] == "TRUE_OFI"
            else None
        )
        controls = dict(zero=0.0, market=card["beta_market"] * raw["market_bps"], ofi=ofi)
        extra = []
        if ofi is None:
            extra.append("NO_TRUE_OFI_FORECAST")
        if cost is None:
            extra.append("UNVERIFIED_COST")
        if card.get("q_sigma") is None:
            extra.append("NO_QUANTILE_UNIT_GATE")
        if warming:
            extra.append("WARMUP_DRIFT")
        candidate = None
        if (
            shadow
            and shadow.get("comparison_plan")
            and not eligible_shadow(shadow, model["fit_at"], features["day"], opening)
        ):
            extra.append("SHADOW_NOT_FROZEN_OR_EFFECTIVE")
        elif shadow and restart:
            extra.append("SHADOW_INTERRUPTION")
        elif shadow and not fields["pair_applicable"]:
            extra.append("SHADOW_WARMUP")
        elif shadow:
            try:
                check(not plan["shadow"] or shadow["fit"].get("regimes"), "SHADOW_FACTOR_SET")
                candidate = estimate(
                    win, card, features["r_sofar_bps"], z, shadow["fit"], major=news, candle=candle
                )
                candidate["version"] = shadow["version"]
            except ValueError:
                extra.append("SHADOW_FACTOR_NOT_READY")
        if warming:
            used, status = "WARMUP_DRIFT", "RESEARCH_DRIFT"
        elif active:
            used, status = ("VALIDATED" if plan["factors"] else "DRIFT"), "VALIDATED_RESEARCH"
        elif plan["factors"]:
            used, status = "STUDY", "RESEARCH_FIT"
        elif candle is not None and features["candle"]["weight"]:
            used, status = "CANDLE", "RESEARCH_CANDLE"
        else:
            used, status = "DRIFT", "RESEARCH_DRIFT"
        result.update(
            **fields,
            model_used=used,
            status=status,
            day=features["day"],
            slot=slot,
            slot_end=win.end,
            horizon_end=win.horizon_end,
            issued_at=at,
            expires_at=min(end + width * MINUTE, close).isoformat(),
            model_version=model["version"],
            state_digest=model["digest"],
            transform_at=model["fit_at"],
            card_version=card["version"],
            features_digest=features["digest"],
            cost_bps=cost,
            estimated_cost_bps=features.get("estimated_cost_bps"),
            cost=display,
            direction=display["direction"],
            controls=controls,
            ofi_mode=features["ofi_mode"],
            event=deepcopy(event),
            shadow=candidate,
            gaps=[],
            seasonal_version=model["seasonal_version"],
            standardized=z,
            limitations=list(dict.fromkeys([*model["gaps"], *card.get("gaps", []), *extra])),
            published=False,
            production=False,
            orders=False,
        )
        result["digest"] = pin(result)
        return result
    except (KeyError, TypeError, ValueError, OverflowError, AttributeError, ZeroDivisionError) as exc:
        return stopped(str(exc) if type(exc) is ValueError else "INVALID_PREDICTION_INPUT")
