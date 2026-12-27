"""Isolated next-session comparator, conditional on a valid day-residual/1.

Shrink only the historical part of the two expected returns. Observed premarket
inputs, the reviewed event curve, weak reversal and candles keep their weights.
The uncertainty scale is a first-order proxy, not forecast return volatility.
"""
from __future__ import annotations

from math import exp, fsum, sqrt
from statistics import mean, stdev

from ..core import check, instant
from ..observations import log_bps
from . import day_residual, day_slot
from .daily_data import history, pin, sessions, verify, versioned
from .signal_factors import number

VERSION = "day-segments/1"


def _error(parameter):
    v = parameter["posterior_variance"]
    if v is None and parameter.get("fixed") is True:
        return 0.0
    check(number(v) and v >= 0, "MISSING_MEAN_UNCERTAINTY")
    return sqrt(v)


def _exposure(parameter, values, weight):
    beta, m = parameter["estimate"], mean(values)
    # Alpha and market estimates can share dates. Add absolute first-order
    # errors rather than assuming that the component estimates are independent.
    scale = abs(beta) * stdev(values) / sqrt(len(values)) + abs(m) * _error(parameter)
    return weight * beta * m, weight * scale


def _leg(parameters, card, inputs, *, overnight):
    alpha = parameters["alpha_on_bps" if overnight else "alpha_id_bps"]
    components = {"alpha": (alpha["estimate"] / 2, _error(alpha) / 2)}
    for field in ("market", "sector") if overnight else ("market",):
        forecast = card[field + "_forecast"]
        if overnight and forecast["basis"] == "premarket":
            continue
        bars = inputs[field]
        if overnight:
            check(forecast["basis"] == "mean_completed_gaps", "UNKNOWN_GAP_BASIS")
            values = [log_bps(a["close"], b["open"]) for a, b in zip(bars, bars[1:])]
        else:
            values = [log_bps(b["open"], b["close"]) for b in bars[1:]]
        check(mean(values) == forecast["on" if overnight else "id"], "SEGMENT_PANEL")
        # The overnight market term is in both sides of the original blend.
        weight = 1.0 if field == "market" and overnight else 0.5
        components[field] = _exposure(parameters["beta_" + field], values, weight)
    drift = fsum(x for x, _ in components.values())
    scale = fsum(u for _, u in components.values())
    check(number(drift) and number(scale), "SEGMENT_SCALE")
    weight = drift**2 / (drift**2 + scale**2) if drift else 0.0
    return dict(
        history_bps=drift,
        uncertainty_bps=scale,
        weight=weight,
        delta_bps=(weight - 1) * drift,
        components=components,
    )


def _calculate(settings, card, baseline, previous, data):
    check(pin(data) == card["panel_version"] and list(data)[-1] == card["window_end"], "SEGMENT_PANEL")
    inputs = {k: [bars[settings[k]] for bars in data.values()] for k in ("market", "sector")}
    on, intra = [_leg(baseline["parameters"], card, inputs, overnight=v) for v in (True, False)]
    phi = min(0.5, max(0, baseline["config"]["overlay"]["D129"]["phi"]))
    mu_on = card["mu_on"] + on["delta_bps"]
    # Keep the incumbent cross-period loading and its 50/50 blend.
    carry = -0.5 * phi * on["delta_bps"]
    mu_id = (previous["mu_close"] - card["mu_on"]) + intra["delta_bps"] + carry
    mu = mu_on + mu_id
    detail = day_slot.complete(card["day_slot"], mu, card["sigma_on"], card["sigma_day"])
    impacts = card["events"]["impacts"]
    unpriced = any(x["on"] is None or x["id"] is None for x in impacts)
    return dict(
        status="research",
        periods=len(data) - 1,
        overnight=on,
        intraday=intra,
        carry_bps=carry,
        mu_on=mu_on,
        mu_id=mu_id,
        mu_close=mu,
        p_up=detail["p_up"],
        sigma_close=detail["sigma_close"],
        implied_close=card["previous_close"] * exp(mu / 10000),
        delta_bps=mu - previous["mu_close"],
        pre_day=card["pre_day"],
        event_status=previous["event_status"],
        unpriced_events=unpriced,
        candle_contribution_bps=detail["contribution_bps"],
    )


def comparison(engine, row, panel):
    """Called inside the original activation transaction. Never issue from a later label."""
    if engine.b.mode not in ("replay", "fixture") or engine.price_study:
        return None
    previous = day_residual.recorded(row)
    if not previous:
        return None
    card, cp, settings = row["card"], row["checkpoint"], row["settings"]
    receipt = dict(
        candidate=VERSION,
        previous=previous["version"],
        issued_at=row["at"],
        card_version=card["version"],
        target=row["day"],
        symbol=row["symbol"],
        mode=engine.b.mode,
        gaps=[],
        status="blocked",
    )
    try:
        check(
            cp["eligible"]
            and not cp["holds"]
            and cp["settings"] == settings
            and cp["target"] == row["day"]
            and cp["at"] == card["at"]
            and cp["card"] == pin(card)
            and instant(cp["at"]) <= instant(row["at"]),
            "SEGMENT_CHECKPOINT",
        )
        baseline = engine.b.read("baseline", cp["baseline"])
        check(
            pin(baseline) == cp["baseline"] and baseline["version"] == card["baseline_version"],
            "SEGMENT_BASELINE",
        )
        verify(baseline, settings, row["day"], instant(cp["at"]))
        cal = sessions(engine.calendar, row["day"], card["at"])
        symbols = [settings[k] for k in ("symbol", "market", "sector")]
        data, lag = history(panel, symbols, cal, card["at"], card["day_slot"]["days"])
        check(not lag, "LAGGED_DAILY")
        receipt.update(_calculate(settings, card, baseline, previous, data))
    except (ValueError, TypeError, KeyError, ArithmeticError, AttributeError, IndexError) as exc:
        receipt["gaps"].append(
            "MISSING_MEAN_UNCERTAINTY"
            if str(exc) == "MISSING_MEAN_UNCERTAINTY"
            else "SEGMENT_INPUT_MISMATCH"
        )
    return versioned(receipt)


def recorded(mode, row):
    """Only a sealed same-activation record can supply a historical comparison."""
    saved = row.get("segment_comparison")
    if not isinstance(saved, dict) or mode not in ("fixture", "replay"):
        return None
    previous = day_residual.recorded(row)
    if (
        previous
        and saved.get("mode") == mode
        and saved.get("candidate") == VERSION
        and saved.get("previous") == previous["version"]
        and saved.get("issued_at") == row["at"]
        and saved.get("card_version") == row["card"]["version"]
        and saved.get("target") == row["day"]
        and saved.get("symbol") == row["symbol"]
        and saved.get("published") is False
        and saved.get("version") == pin({k: v for k, v in saved.items() if k != "version"})
        and (
            saved.get("status") == "blocked"
            or saved.get("status") == "research"
            and saved.get("sigma_close") == previous["sigma_close"]
        )
    ):
        return saved
    return None
