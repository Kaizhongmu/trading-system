"""Research only. Learn the residual contrast, never replace the signed six-minute base."""
from collections import Counter
from math import exp, fsum

from ..core import check, instant
from . import horizon_model as hm
from .signal_factors import number, pin
from .signal_kernel import verified

VERSION = "residual-offset/1"


def bind(features, prediction):
    """Keep the original feature format unchanged for all existing experiments."""
    check(
        features["horizon"] == 6
        and verified(features)
        and verified(prediction)
        and features["primary"] == prediction["digest"],
        "OFFSET_BINDING",
    )
    data = {k: v for k, v in features.items() if k != "digest"}
    return hm._seal(dict(data, anchor_rule=VERSION, original_p_up=prediction.get("p_up")))


def missing(f):
    check(f.get("anchor_rule") == VERSION and f["horizon"] == 6, "OFFSET_BINDING")
    p = f["original_p_up"]
    if not number(p) or not 0 < p < 1:
        return "ORIGINAL_PROBABILITY"
    if f["values"]["residual"] is None:
        return "MISSING_RESIDUAL"
    return None


def _move(p, shift):
    """sigmoid(logit(p) + shift), with exact identity at zero."""
    return p if not shift else p / (p + (1 - p) * exp(-shift))


def _coefficient(rows, shift=0.0):
    # The derivative is strictly increasing. Its unpenalized part is bounded by E|x|.
    radius = fsum(w * abs(x) for p, x, y, w in rows) / hm.RIDGE
    left, right = -radius, radius
    for _ in range(55):
        b = (left + right) / 2
        gradient = hm.RIDGE * b + fsum(w * x * (_move(p, shift + b * x) - y) for p, x, y, w in rows)
        if abs(gradient) < 1e-13:
            break
        if gradient > 0:
            right = b
        else:
            left = b
    return b


def fit(samples, *, symbol, day, cutoff):
    """Fit two one-dimensional, day-balanced scores using only mature prior sessions."""
    available = hm.training_points(samples, horizon=6, day=day, cutoff=cutoff, symbol=symbol)
    gaps = Counter()
    points = []
    for f, y, t in available:
        gap = missing(f)
        if gap:
            gaps[gap] += 1
        else:
            points.append((f, y, t))
    selections = {f["selection"] for f, _, _ in points}
    check(len(selections) <= 1, "HORIZON_SCOPE")
    counts = Counter(f["day"] for f, _, _ in points)
    days = len(counts)
    rows = [
        (f["original_p_up"], f["values"]["residual"][0], int(y > 0), 1 / (days * counts[f["day"]]))
        for f, y, _ in points
    ]
    reason = None
    if days < hm.MIN_DAYS or len(rows) < hm.MIN_ROWS:
        reason = "MISSING_INPUTS" if gaps else "SHORT_HISTORY"
    elif len({y for _, _, y, _ in rows}) < 2:
        reason = "ONE_CLASS"
    elif len({x for _, x, _, _ in rows}) < 2:
        reason = "CONSTANT_RESIDUAL"

    rate = original = shrunk = intercept = center = slope = None
    if not reason:
        rate = fsum(w * y for _, _, y, w in rows)
        original = fsum(w * p for p, _, _, w in rows)
        # Nuisance calibration only. The ridge score implies shrunk = rate - ridge * intercept.
        intercept = _coefficient([(p, 1.0, y, w) for p, _, y, w in rows])
        shrunk = fsum(w * _move(p, intercept) for p, _, _, w in rows)
        center = fsum(w * x for _, x, _, w in rows)
        slope = _coefficient([(p, x - center, y, w) for p, x, y, w in rows], intercept)

    model = dict(
        rule=VERSION,
        day=day,
        symbol=symbol,
        horizon=6,
        cutoff=cutoff,
        selection=next(iter(selections), None),
        status="insufficient" if reason else "ready",
        reason=reason,
        n=len(points),
        available_n=len(available),
        missing_counts=dict(gaps),
        days=days,
        dates=sorted(counts),
        prior_p_up=rate,
        original_mean_p_up=original,
        shrunk_prior_p_up=shrunk,
        ridge=hm.RIDGE,
        training_intercept=intercept,
        residual_center=center,
        slope=slope,
        training_ref=pin([[f["digest"], y, mature] for f, y, mature in points]),
        production=False,
        orders=False,
        published=False,
    )
    return dict(model, version=pin(model))


def predict(model, f):
    """Only the change from a zero residual is allowed to move the incumbent odds."""
    hm._verify(f)
    check(
        model["rule"] == VERSION
        and model["version"] == pin({k: v for k, v in model.items() if k != "version"})
        and all(model[k] == f[k] for k in ("symbol", "day", "horizon"))
        and instant(model["cutoff"]) <= instant(f["end"]),
        "OFFSET_MODEL",
    )
    if model["status"] != "ready":
        return None
    check(model["selection"] == f["selection"], "HORIZON_SCOPE")
    if missing(f):
        return None
    # [a + b*(x-center)] - [a + b*(0-center)] = b*x. No extra base or daily term.
    return _move(f["original_p_up"], model["slope"] * f["values"]["residual"][0])
