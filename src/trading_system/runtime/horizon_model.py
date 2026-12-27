"""Isolated, day-frozen direction models. Targets start at the closed slot, not a fill."""
from __future__ import annotations

from collections import Counter
from math import exp, fsum, sqrt, tanh

from ..core import ET, check, instant
from ..history_fit import _solve
from ..slots import MINUTE
from .clock import et
from .minute_residual import _closed_slot
from .signal_factors import number, pin, scope
from .signal_kernel import major_event, verified

VERSION = "horizon-logit/1"
HORIZONS = range(1, 391)
MIN_DAYS, MIN_ROWS, RIDGE = 2, 20, 0.10
TERMS = {
    "stock": ("slot_return",),
    "residual": ("relative_return",),
    "trend": ("momentum_5m", "momentum_15m", "momentum_30m"),
    "state": ("open", "close", "daily_volatility"),
    "candle": ("volume", "lagged_candle"),
    "daily": ("daily_mean",),
    "event": ("major_intensity",),
    "ofi": ("true_ofi",),
    "quantile": ("volatility_rank",),
}
GROUPS = tuple(TERMS)
DEFAULT_GROUPS = ("residual", "state", "daily")


def _groups(groups):
    check(
        type(groups) in (tuple, list)
        and groups
        and all(g in GROUPS for g in groups)
        and len(set(groups)) == len(groups),
        "HORIZON_GROUPS",
    )
    return [g for g in GROUPS if g in groups]


def missing_groups(features, groups=DEFAULT_GROUPS):
    return [g for g in _groups(groups) if features["values"][g] is None]


def _vector(f, groups):
    return [1.0] + [v for g in groups for v in f["values"][g]]


def _event(event, symbol, end):
    if type(event) is not dict or event.get("major") is not True:
        return None
    try:
        if (
            event["symbol"] == symbol
            and event["event_id"]
            and event["version"]
            and instant(event["first_known_at"])
            <= instant(event["assessed_at"])
            <= instant(event["available_at"])
            <= instant(event["observed_at"])
            < end
            and major_event(event, end)
        ):
            return [event["intensity"]]
    except (ValueError, KeyError, TypeError):
        pass
    return None


def _ofi(f, p):
    receipt = f["quality"].get("flow_receipt") or {}
    value = f["raw"].get("ofi")
    if (
        f.get("ofi_mode") == p.get("ofi_mode") == "TRUE_OFI"
        and number(value)
        and all(
            type(receipt.get(k)) is str and receipt[k].strip()
            for k in ("reference", "version", "venue", "source")
        )
    ):
        return [value / (1 + abs(value))]
    return None


def _seal(data):
    return dict(data, digest=pin(data))


def _horizon(value):
    check(type(value) is int and value in HORIZONS, "HORIZON_MINUTES")


def features(row, daily, horizon):
    """Recheck the frozen activation and all three synchronized closed feeds."""
    _horizon(horizon)
    try:
        return _features(row, daily, horizon)
    except (KeyError, IndexError, TypeError, ArithmeticError, AttributeError) as exc:
        raise ValueError("HORIZON_INPUT") from exc


def _bound_slot(row, daily, horizon):
    card, settings, cp = daily["card"], daily["settings"], daily["checkpoint"]
    p, f = row["prediction"], row["features"]
    check(
        daily["issued"] is True
        and daily["minute_scheduled"] is True
        and cp["eligible"] is True
        and not cp["holds"]
        and cp["settings"] == settings
        and cp["card"] == pin(card)
        and card["version"] == pin({k: v for k, v in card.items() if k != "version"})
        and cp["at"] == card["at"]
        and card["diagnostic"] is True
        and card["published"] is False
        and cp["target"] == card["target"] == daily["day"] == row["day"]
        and settings["symbol"] == row["symbol"] == daily["symbol"] == card["symbol"]
        and row["selection"] == card["selection_ref"] == pin(settings)
        and f["scope"] == scope(settings)
        and row["input_cutoff"] == p["input_cutoff"]
        and row["slot"] == p["slot"]
        and instant(row["end"]) == instant(p["slot_end"])
        and all(p[k] is False for k in ("production", "published", "orders"))
        and number(p["mean_bps"]),
        "HORIZON_BINDING",
    )
    offset, duration, residual = _closed_slot(p, card, f, row["at"])
    end = instant(row["end"])
    opening = end - offset * MINUTE
    check(
        instant(card["at"]) <= instant(daily["at"]) < opening
        and instant(p["transform_at"]) < opening
        and f["transform_at"] == p["transform_at"]
        and offset + horizon <= duration,
        "HORIZON_CLOCK",
    )
    return offset, duration, residual


def verify_warmup(row, daily):
    """Validate an issued drift for counts only. Never construct a factor row for it."""
    try:
        _bound_slot(row, daily, 6)
        p = row["prediction"]
        check(
            p["model_used"] == "WARMUP_DRIFT"
            and p["factor_applicable"] is False
            and p["slot"] < p["first_factor_slot"],
            "HORIZON_WARMUP",
        )
    except (KeyError, IndexError, TypeError, ArithmeticError, AttributeError) as exc:
        raise ValueError("HORIZON_INPUT") from exc


def _features(row, daily, horizon):
    p, f = row["prediction"], row["features"]
    check(p["model_used"] != "WARMUP_DRIFT", "HORIZON_BINDING")
    offset, duration, residual = _bound_slot(row, daily, horizon)
    end = instant(row["end"])
    card, settings = daily["card"], daily["settings"]
    risk, mu, q = card["sigma_day"], card["mu_id"], card.get("q_sigma")
    check(
        number(risk) and risk > 0 and number(mu) and (q is None or (number(q) and 0 <= q <= 1)),
        "HORIZON_SCALE",
    )
    # All transforms are bounded and fixed before reading outcomes. Unknown
    # volatility rank cannot be inferred from the daily volatility scale.
    raw = f["raw"]
    scale = risk * sqrt(settings["minutes"] / duration)
    trend = [raw.get(name) for name in TERMS["trend"]]
    candle = f.get("candle") or {}
    volume, score = raw.get("volume"), candle.get("score")
    periods = [v for v in candle.get("periods", {}).values() if v.get("score") is not None]
    lagged = (
        number(score)
        and periods
        and all(instant(v["end"]) <= end - settings["minutes"] * MINUTE for v in periods)
    )
    values = dict(
        stock=[tanh(raw["slot_bps"] / scale)],
        residual=[tanh(residual / scale)],
        trend=[tanh(v) for v in trend] if all(map(number, trend)) else None,
        state=[float(offset < 90), float(offset >= duration - 60), risk / (100 + risk)],
        candle=[volume / (10000 + volume), score] if number(volume) and volume >= 0 and lagged else None,
        daily=[tanh(mu / risk)],
        event=_event(p.get("event"), row["symbol"], end),
        ofi=_ofi(f, p),
        quantile=[2 * q - 1] if q is not None else None,
    )
    return _seal(
        dict(
            rule=VERSION,
            day=row["day"],
            symbol=row["symbol"],
            horizon=horizon,
            issued_at=row["at"],
            end=row["end"],
            horizon_end=(end + horizon * MINUTE).astimezone(ET).isoformat(),
            selection=row["selection"],
            card_version=card["version"],
            primary=p["digest"],
            residual_bps=residual,
            q_sigma=q,
            values=values,
            missing=[g for g in GROUPS if values[g] is None],
        )
    )


def _probability(weights, x):
    return 1 / (1 + exp(-fsum(b * v for b, v in zip(weights, x))))


def _logit(points, counts, groups):
    """Newton steps for mean daily log loss plus L2, including the intercept."""
    size = 1 + sum(len(TERMS[g]) for g in groups)
    weights = [0.0] * size
    rows = [(_vector(f, groups), int(y > 0), 1 / (len(counts) * counts[f["day"]])) for f, y, _ in points]
    for _ in range(12):
        gradient = [RIDGE * b for b in weights]
        hessian = [[0.0] * size for _ in weights]
        for i in range(size):
            hessian[i][i] = RIDGE
        for x, y, mass in rows:
            p = _probability(weights, x)
            for i, v in enumerate(x):
                gradient[i] += mass * (p - y) * v
                curvature = mass * p * (1 - p) * v
                for j, z in enumerate(x):
                    hessian[i][j] += curvature * z
        delta = _solve(hessian, gradient)
        weights = [b - d for b, d in zip(weights, delta)]
        if max(map(abs, delta)) < 1e-10:
            break
    return weights


def _verify(f):
    _horizon(f["horizon"])
    check(
        verified(f)
        and f["rule"] == VERSION
        and type(f["day"]) is str
        and f["day"] == instant(f["end"]).astimezone(ET).date().isoformat()
        and instant(f["end"]) <= instant(f["issued_at"]) < instant(f["horizon_end"])
        and instant(f["horizon_end"]) == instant(f["end"]) + f["horizon"] * MINUTE
        and f["missing"] == missing_groups(f, GROUPS)
        and all(
            values is None
            or (len(values) == len(TERMS[g]) and all(number(v) and abs(v) <= 1 for v in values))
            for g, values in f["values"].items()
        ),
        "HORIZON_FEATURES",
    )


def training_points(samples, *, horizon, day, cutoff, symbol):
    """Canonical nonflat, mature, unique observations in issuance order."""
    _horizon(horizon)
    stamp = instant(cutoff)
    opening = et(day, "09:30")
    check(day == opening.date().isoformat() and stamp <= opening, "HORIZON_FIT_CLOCK")
    unique = {}
    for sample in samples:
        f = sample["features"]
        if f["symbol"] != symbol or f["horizon"] != horizon or f["day"] >= day:
            continue
        _verify(f)
        mature = sample.get("matured_at")
        if not mature or not instant(f["horizon_end"]) <= instant(mature) <= stamp:
            continue
        y = sample.get("actual_bps")
        if y is None:
            continue
        check(number(y), "HORIZON_LABEL")
        key = instant(f["end"])
        item = (f, y, mature)
        check(unique.setdefault(key, item) == item, "HORIZON_CONFLICT")
    return [unique[k] for k in sorted(unique) if unique[k][1] != 0]


def fit(samples, *, horizon, day, cutoff, symbol, groups=DEFAULT_GROUPS, support=None):
    """Freeze one symbol and horizon. Skip future, late, or flat observations."""
    _horizon(horizon)
    # An empty predictor is an intercept-only comparison on a named group's support.
    groups = [] if groups == () and support is not None else _groups(groups)
    required = groups if support is None else _groups(support)
    check(set(groups) <= set(required), "HORIZON_SUPPORT")
    points = training_points(samples, horizon=horizon, day=day, cutoff=cutoff, symbol=symbol)
    available_n = len(points)
    missing = Counter(g for f, _, _ in points for g in missing_groups(f, required))
    points = [(f, y, t) for f, y, t in points if not missing_groups(f, required)]
    selections = {f["selection"] for f, _, _ in points}
    check(len(selections) <= 1, "HORIZON_SCOPE")
    counts = Counter(f["day"] for f, _, _ in points)
    signs = Counter(f["day"] for f, y, _ in points if y > 0)
    reason = None
    if len(counts) < MIN_DAYS or len(points) < MIN_ROWS:
        reason = "MISSING_GROUPS" if missing else "SHORT_HISTORY"
    elif sum(signs.values()) in (0, len(points)):
        reason = "ONE_CLASS"
    prior = weights = None
    if not reason:
        prior = fsum(signs[d] / counts[d] for d in counts) / len(counts)
        weights = _logit(points, counts, groups)
    model = dict(
        rule=VERSION,
        horizon=horizon,
        symbol=symbol,
        day=day,
        cutoff=cutoff,
        selection=next(iter(selections), None),
        groups=groups,
        support=required,
        available_n=available_n,
        missing=sorted(missing),
        missing_counts=dict(missing),
        terms=["intercept", *(t for g in groups for t in TERMS[g])],
        ridge=RIDGE,
        days=len(counts),
        dates=sorted(counts),
        n=len(points),
        positives=sum(signs.values()),
        status="insufficient" if reason else "ready",
        reason=reason,
        prior_p_up=prior,
        weights=weights,
        training_ref=pin([[f["digest"], y, mature] for f, y, mature in points]),
        production=False,
        orders=False,
        published=False,
    )
    return dict(model, version=pin(model))


def predict(model, features):
    """Return the unrounded research probability, or None when fit is unavailable."""
    _verify(features)
    check(
        model["version"] == pin({k: v for k, v in model.items() if k != "version"})
        and model["rule"] == VERSION
        and all(model[k] == features[k] for k in ("day", "symbol", "horizon"))
        and instant(model["cutoff"]) <= instant(features["end"]),
        "HORIZON_MODEL",
    )
    if model["status"] == "insufficient":
        return None
    check(model["selection"] == features["selection"], "HORIZON_SCOPE")
    if model["groups"] and missing_groups(features, model["groups"]):
        return None
    return _probability(model["weights"], _vector(features, model["groups"]))
