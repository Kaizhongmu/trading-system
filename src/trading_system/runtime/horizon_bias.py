"""Explain the fixed six-minute research logit without reading any assessment labels."""
from collections import Counter
from math import exp, fsum

from ..core import check
from . import horizon_model as hm
from .signal_factors import pin


def _range(values):
    return dict(mean=fsum(values) / len(values), low=min(values), high=max(values))


def _directions(probabilities):
    up = sum(p > 0.5 for p in probabilities)
    down = sum(p < 0.5 for p in probabilities)
    return dict(**_range(probabilities), up=up, down=down, neutral=len(probabilities) - up - down)


def _remove(effects, name):
    # A fixed-weight counterfactual, not a refit. Measure every group on the same clock.
    logits, without, deltas = [], [], []
    flips = 0
    for p, terms in effects:
        logits.append(terms[name])
        q = 1 / (1 + exp(-fsum(v for k, v in terms.items() if k != name)))
        without.append(q)
        deltas.append(p - q)
        flips += (p > 0.5 and q < 0.5) or (p < 0.5 and q > 0.5)
    return dict(
        logit=_range(logits),
        delta_p_up=_range(deltas),
        without=_directions(without),
        flipped=flips,
    )


def explain(base, training, issued):
    """The empirical prior is a control. It is never added to the fitted intercept."""
    check(base["horizon"] == 6 and base["groups"] == list(hm.DEFAULT_GROUPS), "BIAS_SCOPE")
    options = {k: base[k] for k in ("symbol", "day", "horizon", "cutoff")}
    rows = hm.training_points(training, **options)
    points = [(f, y, t) for f, y, t in rows if not hm.missing_groups(f, base["support"])]
    check(
        base["training_ref"] == pin([[f["digest"], y, t] for f, y, t in points]),
        "BIAS_TRAINING",
    )
    counts = Counter(f["day"] for f, _, _ in points)
    up = Counter(f["day"] for f, y, _ in points if y > 0)
    result = dict(
        status=base["status"],
        reason=base["reason"],
        training_by_day={d: dict(n=counts[d], up=up[d], rate=up[d] / counts[d]) for d in sorted(counts)},
        pooled_up=sum(up.values()) / len(points) if points else None,
        day_equal_up=fsum(up[d] / counts[d] for d in counts) / len(counts) if counts else None,
        scheduled=sum(cell["eligible"] for cell, *_ in issued),
        issued=0,
    )
    if base["status"] != "ready":
        return result

    # The reference has only a penalized intercept on exactly the same rows.
    (alpha,) = hm._logit(points, counts, ())
    result.update(
        intercept_only_p_up=1 / (1 + exp(-alpha)),
        fitted_intercept_p_up=1 / (1 + exp(-base["weights"][0])),
        coefficients=dict(zip(base["terms"], base["weights"], strict=True)),
    )
    effects = []
    for cell, f, *_ in issued:
        p = cell["p_up"]
        if p is None:
            continue
        vector = hm._vector(f, base["groups"])
        terms = {k: b * x for k, b, x in zip(base["terms"], base["weights"], vector, strict=True)}
        check(p == 1 / (1 + exp(-fsum(terms.values()))), "BIAS_RECONSTRUCTION")
        effects.append((p, terms))
    if not effects:
        result.update(status="insufficient", reason="NO_FORECAST")
        return result
    result.update(
        issued=len(effects),
        full=_directions([p for p, _ in effects]),
        contributions={name: _remove(effects, name) for name in base["terms"]},
    )
    return result
