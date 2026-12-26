"""Stage-three read-only transforms. No training, storage or label access."""
from __future__ import annotations

from math import fsum, sqrt
from statistics import mean, stdev

from ..baseline import _number
from ..core import check, instant
from ..observations import log_bps
from ..prior import daily_increment, sigma_rank, variance_shares, volatility, weak_update
from ..prior_check import regime
from .daily_curves import exposure, group, parent_id
from .daily_data import pin, pre_volume_window, volume_window


def _flags(event, flags):
    kind = event.get("type")
    if kind in ("earnings", "macro", "expiry"):
        flags.add(kind)
    if kind == "macro" and event.get("major") is True:
        flags.add("major_macro")
    if event.get("expiration") is True:
        flags.add("expiry")


def _increment(event, k, responses, cold, cutoff, rule):
    key = group(event)
    curve = responses["curves"].get(key)
    if curve and curve["h_on"][k] and curve["h_id"][k]:
        on, intra = daily_increment(
            curve,
            k=k,
            direction=event["direction"],
            intensity=event["intensity"],
            credibility=event["credibility"],
        )
        return dict(mode=curve["mode"], on=on, id=intra, response_ref=pin(curve))
    if k >= rule["fallback_sessions"]:
        return dict(mode="DECAY_EXPIRED", on=0.0, id=0.0)
    decay = 2 ** (-k / rule["half_life"])
    prior = cold.get(key)
    if not prior:
        # Decay is dimensionless. Its initial value of one is not one basis point.
        return dict(mode="NO_COLD_AMPLITUDE", decay=decay, on=None, id=None)
    check(
        instant(prior["available_at"]) <= cutoff and prior["source_ref"] and prior["approved"] is True,
        "COLD_PRIOR",
    )
    strength = exposure(event) * decay
    return dict(
        mode="DECAY",
        decay=decay,
        on=strength * _number(prior["on_bps"]),
        id=strength * _number(prior["id_bps"]),
        response_ref=pin(prior),
    )


def news(research, days, symbol, baseline, cutoff):
    target, flags, current = days[-1], set(), {}
    for event in research.get("events", []):
        if instant(event["available_at"]) > cutoff or symbol not in event["symbols"]:
            continue
        check(
            not event.get("is_backfill")
            and not event.get("review_reasons")
            and event.get("current", True) is True,
            "EVENT_NOT_ADMITTED",
        )
        key = event["event_id"]
        previous = current.get(key)
        if previous:
            check(event["first_day"] == previous["first_day"], "EVENT_AGE_CHANGED")
            if instant(event["available_at"]) < instant(previous["available_at"]):
                continue
            check(
                instant(event["available_at"]) > instant(previous["available_at"]) or event == previous,
                "EVENT_CONFLICT",
            )
        current[key] = event
    impacts, intensity, represented = [], 0.0, set()
    for key, event in sorted(current.items()):
        first = event["first_day"]
        if first > target or first < days[-11]:
            continue
        check(first in days, "NON_TRADING_EVENT_DAY")
        k = len(days) - 1 - days.index(first)
        strength = exposure(event)
        if k == 0 or event.get("scheduled_day") == target:
            _flags(event, flags)
            intensity = max(intensity, event["intensity"])
            flags.add("news")
        identity = parent_id(event), group(event), k
        if strength and identity not in represented:
            represented.add(identity)
            applied = _increment(
                event,
                k,
                baseline["responses"],
                research.get("event_priors", {}),
                cutoff,
                baseline["config"]["R01"],
            )
            impacts.append(dict(event_id=key, version=pin(event), k=k, **applied))
    for event in research.get("upcoming", []):
        if event.get("symbol") == symbol and event["scheduled_day"] == target:
            if "available_at" in event and instant(event["available_at"]) > cutoff:
                continue
            _flags(event, flags)
    return dict(
        flags=sorted(flags),
        intensity=intensity,
        impacts=impacts,
        on=fsum(e["on"] for e in impacts if e["on"] is not None),
        id=fsum(e["id"] for e in impacts if e["id"] is not None),
    )


def _structure(research, symbol):
    rows = [row for row in research.get("observations", []) if row.get("symbol") == symbol]
    check(len(rows) <= 1, "DUPLICATE_STRUCTURE")
    return rows[0] if rows else {}


def weak(research, settings, history, beta, p, scale, cutoff):
    """The gain acts on innovations only. Volume and ranking cannot enter either mean."""
    symbol = settings["symbol"]
    bound = scale * p["weak_cap"]
    contributions = {}

    def add(kind, signal, confidence, expected=0.0):
        # Bounded, low-precision measurements share one prior precision scale.
        delta = weak_update(
            kind=kind,
            signal_bps=signal,
            confidence=confidence,
            expected_bps=expected,
            signal_precision=p["weak_precision_ratio"],
            prior_precision=1.0,
        )
        contributions[kind] = max(-bound, min(bound, delta))

    def intraday(day, name):
        r = history[day][name]
        return log_bps(r["open"], r["close"])

    weights = [2 ** (-k / 2.5) for k in range(5)]
    residuals = [
        intraday(d, symbol)
        - beta[0] * intraday(d, settings["market"])
        - beta[1] * intraday(d, settings["sector"])
        for d in reversed(list(history)[-5:])
    ]
    add("reversal", -fsum(w * r for w, r in zip(weights, residuals)) / fsum(weights), 1.0)
    observations = _structure(research, symbol)
    inference = []
    for item in observations.get("inferences", []):
        if item.get("direction") is None or item.get("confidence") is None:
            continue
        d, c = _number(item["direction"]), _number(item["confidence"])
        check(-1 <= d <= 1 and 0 <= c <= 1, "INFERENCE_RANGE")
        if "available_at" in item and instant(item["available_at"]) > cutoff:
            continue
        inference.append(d * c)
    if inference:
        add("inference", scale * mean(inference), 1.0)
    extra = observations.get("weak", {})
    for kind in ("short_interest", "analyst", "pead"):
        signal = extra.get(kind)
        if not signal or instant(signal["available_at"]) > cutoff:
            continue
        check(signal["source_ref"], "WEAK_SOURCE")
        if kind == "pead":
            errors = [_number(v) for v in signal["prior_eps_errors"]]
            if len(errors) != 8 or not stdev(errors):
                continue
            surprise = _number(signal["eps_error"]) / stdev(errors)
            if abs(surprise) < p["pead_threshold"]:
                continue
        add(kind, signal["signal_bps"], signal["confidence"], signal["expected_bps"])
    value = min(bound, max(-bound, fsum(contributions.values())))
    return dict(
        id=value,
        components=contributions,
        cap_bps=bound,
        gain=p["weak_precision_ratio"] / (1 + p["weak_precision_ratio"]),
    )


def volatility_terms(history, symbol, pre, levels, flags, p, overlay, *, calendar, pre_day):
    rows = [panel[symbol] for panel in history.values()]
    last = rows[-1]
    base = levels["sigma_bps"]
    days = list(history)
    session = volume_window(
        days[-21:-1], [r["volume"] for r in rows[-21:-1]], days[-1], last["volume"], dates=calendar
    )
    prior = pre_volume_window(history, symbol, pre, pre_day, calendar)
    vr = session["ratio"]
    pre_ratio = prior["ratio"] if prior else None
    observed = [x for x in (vr, pre_ratio) if x is not None]
    volume = None
    if observed:
        excess = max(0.0, max(observed) - 1)
        volume = p["volume_loading"] * base * min(excess, 2.0)
    negative = p["negative_loading"] * max(0.0, -log_bps(rows[-2]["close"], last["close"]))
    iv = (pre or {}).get("iv_bps")
    if iv is None:
        iv = last.get("iv_bps")
    if iv is not None:
        check(_number(iv) > 0, "IV_LEVEL")
    t = overlay["T08"]
    multipliers = [t[k] for k in ("earnings", "macro", "expiry") if k in flags]
    pre_value = pre["pre_bps"] if pre else 0.0
    result = volatility(
        har_bps=base * (1 - p["iv_weight"] if iv is not None else 1),
        pre_bps=pre_value,
        abs_pre_loading=p["pre_loading"],
        negative_bps=negative,
        volume_bps=volume if volume is not None else 0.0,
        iv_bps=iv * p["iv_weight"] if iv is not None else None,
        event_multipliers=multipliers,
        cap=t["event_cap"],
    )
    return dict(
        result,
        volume_ratio=vr,
        volume_window=session,
        pre_volume_window=prior,
        pre_volume_ratio=pre_ratio,
        volume_bps=volume,
        negative_bps=negative,
        events=multipliers,
        iv_bps=iv,
        har_bps=base,
        pre_contribution_bps=p["pre_loading"] * abs(pre_value) if pre else None,
    )


def regime_scores(
    session_days, symbol, levels, values, sigma, sigma_on, pre, history, news, cutoff, overlay, last_gap
):
    """A short price proxy is only for isolated diagnostics. Never fill q_sigma from it."""
    rows = [
        dict(
            instrument_id=r.get("symbol", symbol),
            trading_date=r["day"],
            available_at=r["available_at"],
            rv_basis=r["rv_basis"],
            sigma_day_bps=r["sigma_day"],
        )
        for r in history
        if r["day"] < session_days[-1] and instant(r["available_at"]) <= cutoff
    ]
    q = None
    if (
        len(rows) >= 252
        and [r["trading_date"] for r in rows[-252:]] == session_days[-253:-1]
        and all(r["rv_basis"] == levels["rv_basis"] for r in rows[-252:])
    ):
        q = sigma_rank(
            sigma,
            rows[-252:],
            days=session_days,
            instrument=symbol,
            basis=levels["rv_basis"],
            cutoff=cutoff,
        )
    proxy = sum(sqrt(v) <= sigma for v in values) / len(values) if q is None else None
    scores = regime(
        flags=news["flags"],
        intensity=news["intensity"],
        pre_bps=pre["pre_bps"] if pre else last_gap,
        sigma_on_bps=sigma_on,
        q_sigma=q if q is not None else proxy,
        t10=overlay["T10"]["intensity"],
        t11=overlay["T11"]["high_volatility"],
        t12=overlay["T12"]["pre_sigma_ratio"],
        vectors=overlay["T30"],
    )
    return dict(
        regime=dict(trend=scores["trend"], range=scores["range_bound"], event=scores["event"]),
        q_sigma=q,
        price_proxy_quantile=proxy,
        regime_basis="price_proxy" if q is None or pre is None else "full",
    )


def profile(session, minutes, profiles):
    duration = (instant(session["close_at"]) - instant(session["open_at"])).seconds // 60
    check(type(minutes) is int and minutes in (1, 2, 3, 6), "SLOT_WIDTH")
    selected = profiles[str(duration)]
    buckets = variance_shares(session["open_at"], session["close_at"], selected["masses"])
    count = 30 // minutes
    return [b["share"] / count for b in buckets for _ in range(count)], selected["method"]
