"""One completed exchange session per observation, one specific future session per card."""
from __future__ import annotations

from math import erfc, fsum, hypot, isfinite, sqrt

from .. import candles
from ..core import check, instant
from ..slots import MINUTE
from . import candle_signal as signal
from .daily_data import pin


def _minutes(session):
    return (instant(session["close_at"]) - instant(session["open_at"])) // MINUTE


def _rate(bar, session):
    volume = bar.get("volume")
    length = _minutes(session)
    if type(volume) in (int, float) and isfinite(volume) and volume > 0 and length > 0:
        return volume / length
    return None


def _heat(data, symbol, calendar, p):
    rates = [_rate(group[symbol], calendar[day]) for day, group in data.items()]
    n = p["heat_lookback"]
    if len(rates) < n + 2 or None in rates:
        return dict(status="unavailable")
    ratios = [rates[i] * n / fsum(rates[i - n : i]) for i in range(n, len(rates))]
    states = [x >= p["heat_ratio"] for x in ratios]
    # The latest state supplies context only. Its unknown successor is never a label.
    subset = [y for x, y in zip(states, states[1:]) if x == states[-1]]
    all_days = len(states) - 1
    pooled = (sum(states[1:]) + 1) / (all_days + 2)
    strength = p["heat_prior"]
    return dict(
        status="ready",
        reference_per_minute=fsum(rates[-n:]) / n,
        last_ratio=ratios[-1],
        last_hot=states[-1],
        threshold=p["heat_ratio"],
        probability=(sum(subset) + strength * pooled) / (len(subset) + strength),
        samples=len(subset),
        events=sum(subset),
        all_samples=all_days,
        pooled_probability=pooled,
    )


def prepare(settings, data, calendar, target, sigma, lag, *, params=None):
    p = signal.parameters(settings) if params is None else params
    check(pin({k: v for k, v in p.items() if k != "ref"}) == p["ref"], "CANDLE_CONFIG")
    symbol = settings["symbol"]
    last = next(reversed(data))
    result = dict(target=target, through=last, parameters=p, days=len(data), scale_bps=sigma)
    if lag:
        return dict(result, status="lagged", contribution_bps=None, heat=dict(status="unavailable"))
    check(calendar[target]["previous_session"] == last, "CANDLE_DAY_GAP")
    bars = [candles._shape(item[symbol]) for item in data.values()]
    candle = signal.score(bars, p)
    score = candle["score"]
    return dict(
        result,
        status=candle["status"],
        candle=candle,
        contribution_bps=p["daily_weight"] * sigma * score / 2 if score is not None else None,
        heat=_heat(data, symbol, calendar, p),
    )


def complete(detail, mu, on_sigma, id_sigma):
    sigma = hypot(on_sigma, id_sigma)
    return dict(
        detail,
        sigma_close=sigma,
        p_up=erfc(-mu / (sigma * sqrt(2))) / 2 if detail["status"] != "lagged" else None,
    )


def settle(card, bar, session, close_bps):
    detail = card.get("day_slot")
    if not detail:
        return {}
    check(detail["target"] == session["session_date"] == card["target"], "CANDLE_DAY_SCOPE")
    heat = detail["heat"]
    rate = _rate(bar, session)
    result = dict(version=card["version"], parameters=detail["parameters"]["ref"])
    if heat["status"] == "ready" and rate is not None:
        ratio = rate / heat["reference_per_minute"]
        hot = ratio >= heat["threshold"]
        result.update(ratio=ratio, hot=hot, heat_brier=(heat["probability"] - int(hot)) ** 2)
    if close_bps is not None and detail["p_up"] is not None:
        result.update(
            up=close_bps > 0,
            up_brier=(detail["p_up"] - int(close_bps > 0)) ** 2,
            error_bps=close_bps - card["mu_close"],
        )
    return dict(day_slot=result)
