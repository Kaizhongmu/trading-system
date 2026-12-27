"""Part 2 frozen mixture and six-minute kernel. No learning or market access."""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from math import erfc, expm1, fsum, isfinite, sqrt

from .core import check
from .slots import Window

REGIMES = ("trend", "range_bound", "event")


def _finite(value):
    check(type(value) in (float, int) and isfinite(value), "INVALID_NUMBER")
    return value


def _probabilities(probabilities):
    check(set(probabilities) == set(REGIMES)
          and all(0 <= _finite(v) <= 1 for v in probabilities.values())
          and fsum(probabilities.values()) == 1, "REGIME_PROBABILITY")


def gate_branch(probabilities, *, major_news, q_sigma, mu_id_bps, sigma_day_bps):
    """Select the branch only. The actual g values must come from validation."""
    _probabilities(probabilities)
    check(type(major_news) is bool and 0 <= _finite(q_sigma) <= 1
          and _finite(sigma_day_bps) > 0, "GATE_INPUTS")
    _finite(mu_id_bps)
    if major_news or probabilities["event"] >= 0.6:
        return "event"
    if q_sigma >= 0.9:
        return "extreme"
    if probabilities["trend"] >= 0.6:
        return "trend_strong" if abs(mu_id_bps) >= 0.5 * sigma_day_bps else "trend_weak"
    if probabilities["range_bound"] >= 0.6:
        return "range_bound"
    ps = [Fraction(str(p)) for p in probabilities.values()]
    if max(ps) < Fraction(3, 5) and max(ps) - min(ps) <= Fraction(15, 100):
        return "no_dominant"
    return "unclassified"


def lookup(table, branch, *, validated, beats_unit):
    """No invented midpoint. Unmapped states cannot silently use another state."""
    check(validated is True and type(beats_unit) is bool, "UNVERIFIED_GATE")
    if not beats_unit:
        return "validated_unit_fallback", 1.0
    check(branch in table, "UNMAPPED_GATE")
    return branch, min(2.0, max(0.5, _finite(table[branch])))


@dataclass(frozen=True)
class FrozenWeights:
    entries: tuple[tuple[str, float], ...]


def mix(probabilities, coefficients):
    """Once per card and accepted model, never in response to an intraday event."""
    _probabilities(probabilities)
    check(set(coefficients) == set(REGIMES), "WEIGHT_REGIME")
    factors = set(coefficients["trend"])
    check(factors and all(set(row) == factors for row in coefficients.values())
          and all(type(k) is str and k.strip() for k in factors), "FACTOR_SET")
    entries = []
    for key in sorted(factors):
        weight = fsum(probabilities[r] * _finite(coefficients[r][key]) for r in REGIMES)
        entries.append((key, _finite(weight)))
    return FrozenWeights(tuple(entries))


def kernel(window: Window, mu_id_bps, r_sofar_bps, weights: FrozenWeights, g, factors):
    """Prechecked inputs only. Lookup, products, sums and the specified clamp."""
    drift = (mu_id_bps + (-r_sofar_bps)) * window.fraction
    drift = min(window.cap_bps, max(-window.cap_bps, drift))
    contributions = tuple((key, g * w * factors[key]) for key, w in weights.entries)
    return drift, contributions, drift + sum(value for _, value in contributions)


def diagnostics(window, *, mu_id_bps, r_sofar_bps, weights, g, factors):
    """Offline compatibility. The shadow writer calls the checked kernel directly."""
    return forecast_values(window, mu_id_bps=mu_id_bps, r_sofar_bps=r_sofar_bps,
                           weights=weights, g=g, factors=factors)


def forecast_values(window, *, mu_id_bps, r_sofar_bps, weights, g, factors):
    """Formatting is separate from the hot arithmetic kernel."""
    keys = {key for key, _ in weights.entries}
    check(keys and set(factors) == keys and len(weights.entries) == len(keys), "FACTOR_SET")
    return _checked_values(window, mu_id_bps, r_sofar_bps, weights, g, factors)


def opening_values(window, *, mu_id_bps, r_sofar_bps, g):
    """Only the predeclared opening branch. No invented values or factor contributions."""
    return _checked_values(window, mu_id_bps, r_sofar_bps, FrozenWeights(()), g, {})


def _checked_values(window, mu_id_bps, r_sofar_bps, weights, g, factors):
    check(0.5 <= _finite(g) <= 2 and _finite(window.sigma_bps) > 0
          and 0 < _finite(window.fraction) <= 1 and window.cap_bps == window.sigma_bps * 0.5,
          "SLOT_SCALE")
    for val in (mu_id_bps, r_sofar_bps, *factors.values(), *(v for _, v in weights.entries)):
        _finite(val)
    drift, items, result = kernel(window, mu_id_bps, r_sofar_bps, weights, g, factors)
    _finite(result)
    sigma = window.sigma_bps
    return dict(drift_bps=drift, g=g,
                contributions=[dict(factor_id=k, contribution_bps=v) for k, v in items],
                r_hat_bps=result, r_hat_percent=_finite(100 * expm1(result / 10000)),
                sigma_6min_bps=sigma, p_up=0.5 * erfc(-result / sigma / sqrt(2)))
