"""Part 1 offline interval calibration and paired scoring. No trading or publication."""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from math import ceil, exp, isfinite, log, pi

from .core import check, instant

_TARGETS = (80, 90)


def _real(x):
    return type(x) in (int, float) and isfinite(x)


def log_score(value_bps, mean_bps, sigma_bps):
    """Gaussian log density evaluated in basis points, in natural-log units."""
    check(all(_real(v) for v in (value_bps, mean_bps, sigma_bps)) and sigma_bps > 0,
          "GAUSSIAN_INPUT")
    z = (value_bps - mean_bps) / sigma_bps
    result = -0.5 * (log(2 * pi) + z * z) - log(sigma_bps)
    check(isfinite(result), "INVALID_SCORE")
    return result


def paired_scores(actual_bps, forecast, baselines, *, issued, outcome_at, matured_at, as_of):
    """Caller supplies the exact three pre-issued comparator distributions."""
    check(instant(issued) < instant(outcome_at) <= instant(matured_at) <= instant(as_of),
          "UNAVAILABLE_OUTCOME")
    check(set(baselines) == {"zero", "previous_volatility", "market_beta"}
          and baselines["zero"][0] == 0, "BASELINES")
    score = log_score(actual_bps, *forecast)
    return {key: score - log_score(actual_bps, *params) for key, params in baselines.items()}


def next_error_rate(previous, *, target, missed, gamma, window):
    """ACI update using a matured final interval. No default T14 step."""
    check(type(target) is int and target in _TARGETS and type(missed) is bool, "ACI_TARGET")
    check(type(window) is int and 40 <= window <= 504 and _real(gamma)
          and 0.001 <= gamma <= 0.02, "ACI_SETTINGS")
    bound = Fraction(1, window + 1)
    check(isinstance(previous, Fraction) and bound <= previous <= 1 - bound, "ACI_STATE")
    step = Fraction(str(gamma))
    adjusted = previous + step * (Fraction(100 - target, 100) - int(missed))
    clipped = min(1 - bound, max(bound, adjusted))
    return clipped, clipped != adjusted


def rank(n, error_rate):
    check(type(n) is int and n > 0 and isinstance(error_rate, Fraction), "QUANTILE_INPUT")
    position = ceil((n + 1) * (1 - error_rate))
    check(1 <= position <= n, "QUANTILE_UNAVAILABLE")
    return position


@dataclass(frozen=True)
class MatureScore:
    """One validated result. Scores are supplied by the versioned scoring rule."""

    session: str
    issued: str
    outcome_at: str
    matured_at: str
    score_bps: float
    realized_bps: float
    final_80: tuple[float, float]
    final_90: tuple[float, float]
    series_ref: str


def _contains(interval, actual):
    lo, hi = interval
    check(all(_real(v) for v in (lo, hi, actual)) and lo <= hi, "INTERVAL")
    return lo <= actual <= hi


def _interval(reference, center, radius):
    lo, hi = center - radius, center + radius
    prices = (reference * exp(lo / 10000), reference * exp(hi / 10000))
    check(all(isfinite(p) and p > 0 for p in prices), "PRICE_RANGE")
    return dict(lower_bps=lo, upper_bps=hi, lower_price=prices[0], upper_price=prices[1])


def calibrate(history, *, cutoff, series_ref, window, gamma, center_bps,
              reference_price, iv_mode, widening):
    """Replay full matured history for one instrument/target/rule, then use last W scores.

    The caller verifies completeness of the approved series, actual trading
    sessions, score units, T14 and (when IV is off) T09. No synthesized scores.
    """
    from datetime import date
    from .core import ET

    end = instant(cutoff)
    check(series_ref.strip() and type(window) is int and 40 <= window <= 504, "WINDOW")
    check(_real(reference_price) and reference_price > 0 and _real(center_bps), "PRICE")
    check(iv_mode in ("ON", "OFF"), "IV_MODE")
    if iv_mode == "OFF":
        check(_real(widening) and 1.01 <= widening <= 1.50, "T09_REQUIRED")
    else:
        check(widening is None, "UNEXPECTED_WIDENING")
    check(_real(gamma) and 0.001 <= gamma <= 0.02, "T14_REQUIRED")
    rates = {t: Fraction(100 - t, 100) for t in _TARGETS}
    clips = dict.fromkeys(_TARGETS, 0)
    hits = {t: [] for t in _TARGETS}
    samples = []
    previous = last_maturity = None
    for row in history:
        check(type(row) is MatureScore and row.series_ref == series_ref, "SERIES")
        session = date.fromisoformat(row.session)
        outcome, maturity = instant(row.outcome_at), instant(row.matured_at)
        check(outcome.astimezone(ET).date() == session and
              instant(row.issued) < outcome <= maturity <= end, "UNAVAILABLE_OUTCOME")
        check(previous is None or (session > previous and maturity >= last_maturity),
              "DUPLICATE_OR_OUT_OF_ORDER")
        previous, last_maturity = session, maturity
        check(_real(row.score_bps) and row.score_bps >= 0, "INVALID_SCORE")
        samples.append(row.score_bps)
        for t, interval in zip(_TARGETS, (row.final_80, row.final_90)):
            hit = _contains(interval, row.realized_bps)
            hits[t].append(hit)
            rates[t], clipped = next_error_rate(rates[t], target=t, missed=not hit,
                                                 gamma=gamma, window=window)
            clips[t] += int(clipped)
        check(row.final_90[0] <= row.final_80[0] <= row.final_80[1] <= row.final_90[1],
              "NON_NESTED_HISTORY")

    observed = min(window, len(samples))
    report = {"observed": observed, "main_target": 90, "clipped": clips,
              "empirical": {t: sum(v[-window:]) / observed if observed else None
                            for t, v in hits.items()}}
    if observed < window:
        return dict(report, intervals=None, reason="INSUFFICIENT_HISTORY")
    ordered = sorted(samples[-window:])
    radius = {t: ordered[rank(window, rate) - 1] for t, rate in rates.items()}
    radius[90] = max(radius[80], radius[90])
    scale = widening if iv_mode == "OFF" else 1
    intervals = {f"coverage_{t}": _interval(reference_price, center_bps, r * scale)
                 for t, r in radius.items()}
    return dict(report, intervals=intervals, reason=None)
