"""Part 1 stage two. Pure offline diagnostics with no fit, publication or R04 default.

Inputs come from independently verified snapshots. Keep HAR history outside the
parameter sample. The posterior calculation does not authorize an estimator.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from fractions import Fraction
from math import floor, fsum, isfinite, log, sqrt

from .core import ET, check, instant, validate
from .observations import checked_bar, log_bps, range_position
from .sessions import trading_days, validate_session


def _number(value):
    try:
        check(type(value) in (int, float) and isfinite(value), "FINITE_NUMBER")
    except OverflowError:
        raise ValueError("FINITE_NUMBER") from None
    return value


def _references(*values):
    check(all(isinstance(v, str) and v.strip() for v in values), "BASELINE_REFERENCE")


def recent_third(dates):
    """Q19. No implicit rounding scheme for a non-integral session count."""
    ordered = tuple(dates)
    check(ordered and ordered == tuple(sorted(set(ordered))), "SESSION_SEQUENCE")
    check(len(ordered) % 3 == 0, "FRACTIONAL_SESSION")
    return ordered[-(len(ordered) // 3):]


def bar_counts(series):
    """Parameter table C. One continuous sequence per day, no overnight pairs.

    The common mean and denominator use the same observations at all lags.
    A constant or unmeasurable series allows no new intraday parameters.
    """
    runs = [tuple(_number(v) for v in seq) for seq in series]
    n = sum(map(len, runs))
    if not n:
        return 0, 0
    mean = fsum(x for seq in runs for x in seq) / n
    centered = [tuple(x - mean for x in seq) for seq in runs]
    ss = sum_squares(x for seq in centered for x in seq)
    if not ss:
        return n, 0
    positive = []
    for lag in range(1, max(map(len, centered))):
        rho = fsum(seq[i] * seq[i-lag] for seq in centered
                   for i in range(lag, len(seq))) / ss
        if rho <= 0:
            return n, min(n, floor(n / (1 + 2 * fsum(positive))))
        positive.append(rho)
    return n, 0


def sample_budget(window, observations, *, observed_bars, effective_bars,
                  daily_free_parameters, intraday_free_parameters):
    """Q20. Bar count must already be corrected for serial dependence."""
    days, window = tuple(observations), tuple(window)
    check(window and window == tuple(sorted(set(window))), "BASELINE_WINDOW")
    check(len(set(days)) == len(days) and set(days) <= set(window), "SESSION_SAMPLE")
    check(all(type(v) is int and v >= 0 for v in
              (observed_bars, effective_bars, daily_free_parameters,
               intraday_free_parameters)), "SAMPLE_COUNTS")
    check(effective_bars <= observed_bars, "BAR_COUNT")
    check(10 * daily_free_parameters <= len(days), "DAILY_BUDGET")
    check(10 * intraday_free_parameters <= effective_bars, "INTRADAY_BUDGET")
    return dict(effective_sessions=len(days), effective_bars=effective_bars,
                daily_free_parameters=daily_free_parameters,
                intraday_free_parameters=intraday_free_parameters)


def baseline_window(panel, *, instrument_id, as_of, audited_intraday,
                    daily_free_parameters, intraday_free_parameters):
    """Allow only an actual member and the recent tail of a verified stage-one panel."""
    _references(instrument_id)
    check(instant(panel.as_of) <= instant(as_of), "FUTURE_PANEL")
    check(instrument_id in dict(panel.members), "OUTSIDE_COHORT")
    window = recent_third(panel.dates)
    dates = [row.trading_date for row in panel.rows
             if row.instrument_id == instrument_id and row.trading_date in window]
    check(set(audited_intraday) <= set(window), "INTRADAY_WINDOW")
    raw, effective = bar_counts(audited_intraday.values())
    budget = sample_budget(window, dates, observed_bars=raw, effective_bars=effective,
                           daily_free_parameters=daily_free_parameters,
                           intraday_free_parameters=intraday_free_parameters)
    blockers = ("R04_UNRESOLVED",)
    if not dates:
        blockers += ("NO_DAILY_OBSERVATIONS",)
    return dict(window_start=window[0], window_end=window[-1], observed_sessions=len(dates),
                budget=budget, blockers=blockers, published=False)


def inspect_baseline(payload, *, panel, cohort_id, as_of, audited_intraday,
                     har, weighting, verified_refs):
    """Cross-check an externally supplied candidate. No reference can override R04.

    Callers separately verify the cohort pin and the as-of audit of the inputs.
    This function neither fits nor certifies any coefficients.
    """
    validate("predictions.baseline", payload)
    audit = baseline_window(panel, instrument_id=payload["instrument_id"], as_of=as_of,
                            audited_intraday=audited_intraday,
                            daily_free_parameters=payload["daily_free_parameters"],
                            intraday_free_parameters=payload["intraday_free_parameters"])
    check((payload["category_id"], payload["list_version"], payload["cohort_id"])
          == (panel.category_id, panel.list_version, cohort_id), "BASELINE_SCOPE")
    check(all(payload[k] == audit[k] for k in
              ("window_start", "window_end", "observed_sessions"))
          and all(payload[k] == v for k, v in audit["budget"].items()), "BASELINE_COUNTS")
    check(payload["har"] == har and payload["score_weighting"] == weighting,
          "BASELINE_INPUTS")
    check(all(payload[k] in verified_refs for k in
              ("fit_report_ref", "endogeneity_report_ref",
               "precision_audit_ref", "change_report_ref"))
          and all(har[k] in verified_refs for k in
                  ("window_audit_ref", "variance_share_ref")), "BASELINE_REFS")
    return audit


def precision_update(prior, prior_precision, estimate, data_precision, *, multiplier):
    """D118. Apply the score once to data precision only."""
    check(_number(prior_precision) > 0 and _number(data_precision) > 0, "PRECISION")
    check(0.8 <= _number(multiplier) <= 1.2, "PRECISION_MULTIPLIER")
    adjusted = data_precision * multiplier
    precision = _number(prior_precision + adjusted)
    mean = _number(prior) * (prior_precision / precision) + _number(estimate) * (adjusted / precision)
    return dict(estimate=_number(mean), posterior_variance=_number(1 / precision))


def weekly_review(previous, previous_variance, current):
    """S14. A change from a zero-variance estimate always needs review."""
    check(_number(previous_variance) >= 0, "NEGATIVE_VARIANCE")
    delta = abs(_number(current) - _number(previous))
    return delta > 2 * sqrt(previous_variance)


def score_multiplier(total):
    """S15 starting function for verified complete scores, not live configuration."""
    check(1 <= _number(total) <= 5, "TOTAL_SCORE")
    return min(1.2, max(0.8, 1 + 0.10 * (total - 3)))


def score_weighting(score, *, instrument_id, list_version, effective_day, as_of,
                    available_at, score_snapshot_ref, mapping_version):
    """Caller has verified the snapshot and mapping pins. A preview never carries weight."""
    def unused(reason):
        return dict(status="NOT_USED", reason=reason, multiplier=1)

    if score is None:
        return unused("SCORE_UNAVAILABLE")
    validate("news.score", score)
    check(score["instrument_id"] == instrument_id and score["list_version"] == list_version
          and score["membership"] == "regular", "SCORE_SCOPE")
    check(instant(available_at) <= instant(as_of), "FUTURE_SCORE")
    if score["mode"] != "effective":
        return unused("PREVIEW")
    if score["provisional"] or score["missing_fields"]:
        return unused("PROVISIONAL")
    if not score["precision_eligible"]:
        return unused("SCORE_INELIGIBLE")
    validate_session(effective_day, as_of)
    check(effective_day["session_date"] == score["effective_session"]
          and effective_day["session_type"] != "closed"
          and instant(effective_day["open_at"]) <= instant(as_of), "SCORE_EFFECTIVE_DATE")
    _references(score_snapshot_ref, mapping_version)
    weights = {k: Fraction(str(v)) for k, v in score["weights"].items()}
    check(sum(weights.values()) == 1 and score["covered_weight"] == 1, "WEIGHT_SUM")
    parts = {k: weights[k] * score["scores"][k] for k in weights}
    check(all(parts[k] == Fraction(str(score["contributions"][k])) for k in parts)
          and sum(parts.values()) == Fraction(str(score["total"])), "CONTRIBUTIONS")
    return dict(status="APPLIED", score_snapshot_ref=score_snapshot_ref,
                mapping_version=mapping_version, multiplier=score_multiplier(score["total"]))


def monitor_status(company_counts, *, correlation, fdr_q):
    """S16–19. Evaluate each audited series separately, without choosing a pooling method.

    Counts cover consecutive sessions. None denotes an unmeasurable cross section
    (including constancy). Use after removing provisional scores and duplicates.
    """
    counts = tuple(company_counts)
    check(len(counts) <= 60 and all(v is None or (type(v) is int and v >= 0)
                                   for v in counts), "MONITOR_WINDOW")
    valid = sum(v is not None and v >= 20 for v in counts)
    measured = len(counts) == 60 and valid * 4 >= 3 * len(counts)
    if measured and correlation is not None:
        check(abs(_number(correlation)) <= 1, "CORRELATION")
        check(0 <= _number(fdr_q) <= 1, "FDR_REQUIRED")
        exceeds = abs(correlation) > 0.3
    else:
        correlation = fdr_q = exceeds = None
    return dict(company_counts=counts, valid_days=valid, correlation=correlation,
                fdr_q=fdr_q, exceeds=exceeds)


def shadow_multiplier(multiplier, *, residual, error):
    """S20. No live update or automatic recovery, even when both series normalize."""
    check(0.8 <= _number(multiplier) <= 1.2, "PRECISION_MULTIPLIER")
    if residual["exceeds"] is True or error["exceeds"] is True:
        return 1 + (multiplier - 1) * 0.5
    return None


@dataclass(frozen=True)
class VarianceDay:
    instrument_id: str
    session_date: str
    basis: str
    bps2: float
    available_at: str
    adjustment_version: str
    venue_scope: str
    currency: str


def sum_squares(returns_bps):
    values = tuple(returns_bps)
    check(values, "NO_INTRADAY_RETURNS")
    return _number(fsum(_number(x) * x for x in values))


def realized_day(session, bars, *, instrument_id, as_of, approved_sources):
    """Q20. Full regular session in calendar order, including early closes.

    First increment starts at today's opening, subsequent ones at the prior
    completed close. Overnight gaps are never part of the daily RV.
    """
    validate_session(session, as_of)
    check(session["session_type"] != "closed", "CLOSED_SESSION")
    cursor, end = instant(session["open_at"]), instant(session["close_at"])
    cutoff = instant(as_of)
    check(end <= cutoff, "OPEN_SESSION")
    prefix = None
    returns = []
    previous = None
    ready = instant(session["available_at"])
    for bar in bars:
        validate("markets.bar", bar)
        check(bar["source_ref"] in approved_sources, "RV_SOURCE")
        check(bar["instrument_id"] == instrument_id and bar["kind"] == "equity"
              and bar["session_date"] == session["session_date"]
              and bar["session"] == "regular" and bar["halt_status"] == "trading"
              and bar["price_basis"] == "adjusted", "RV_BAR_SCOPE")
        check(instant(bar["bar_start"]) == cursor, "NONCONTIGUOUS_BAR")
        cursor += timedelta(minutes=5)
        check(instant(bar["bar_end"]) == cursor <= end, "FIVE_MINUTES")
        available = instant(bar["available_at"])
        check(cursor <= instant(bar["received_at"]) <= available <= cutoff
              and instant(bar["corporate_action_as_of"]) <= available, "RV_CLOCK")
        ready = max(ready, available)
        scope = (bar["adjustment_version"], bar["venue_scope"], bar["currency"])
        _references(*scope, bar["source_ref"], instrument_id)
        check(prefix is None or prefix == scope, "RV_BAR_BASIS")
        prefix = scope
        check(not {"open", "high", "low", "close"}.intersection(bar["missing_fields"]), "RV_PRICE_GAP")
        for key in ("open", "close"):
            range_position(bar[key], bar["low"], bar["high"])
        returns.append(log_bps(bar["open"] if previous is None else previous, bar["close"]))
        previous = bar["close"]
    check(cursor == end and prefix, "INCOMPLETE_RV")
    return VarianceDay(instrument_id, session["session_date"], "RV_5MIN",
                       sum_squares(returns), ready.isoformat(), *prefix)


def range_day(session, bar, *, instrument_id, as_of, approved_sources):
    """Parameter table C. This yields a proxy observation only, never true RV."""
    validate_session(session, as_of)
    check(session["session_type"] != "closed", "CLOSED_SESSION")
    checked_bar(bar, session, as_of)
    _references(instrument_id, bar["source_ref"])
    check(bar["instrument_id"] == instrument_id and bar["source_ref"] in approved_sources,
          "RANGE_SCOPE")
    variance = log_bps(bar["low"], bar["high"]) ** 2 / (4 * log(2))
    ready = max(instant(session["available_at"]), instant(bar["available_at"]))
    return VarianceDay(instrument_id, session["session_date"], "RANGE_PROXY", variance,
                       ready.isoformat(), bar["adjustment_version"],
                       bar["venue_scope"], bar["currency"])


def _levels(values, basis):
    check(basis in ("RV_5MIN", "RANGE_PROXY"), "HAR_BASIS")
    check(len(values) == 22 and all(_number(v) >= 0 for v in values), "HAR_WINDOW")
    prefix = "rv" if basis == "RV_5MIN" else "range"
    return {f"{prefix}_{n}_bps2": fsum(values[-n:]) / n for n in (1, 5, 22)}


def _variance_scope(point, instrument_id, basis, close, cutoff):
    check(point.instrument_id == instrument_id and point.basis == basis, "MIXED_HAR")
    check(close <= instant(point.available_at) <= cutoff, "HAR_CLOCK")
    scope = point.adjustment_version, point.venue_scope, point.currency
    _references(*scope)
    return scope


def har_window(sessions, days, *, instrument_id, as_of, basis, variance_share_ref,
               window_audit_ref, proxy_approval_ref=None):
    """Supply authorized range proxy variances separately. Never substitute a day."""
    _references(instrument_id, variance_share_ref, window_audit_ref)
    if basis == "RANGE_PROXY":
        _references(proxy_approval_ref)
    sessions = tuple(sessions)
    calendar = {s["session_date"]: s for s in sessions}
    cutoff = instant(as_of)
    closed = [d for d in trading_days(sessions, as_of)
              if instant(calendar[d]["close_at"]) <= cutoff]
    check(len(closed) >= 22, "INCOMPLETE_HAR_CALENDAR")
    following = calendar[closed[-1]]["next_session"]
    check(following > cutoff.astimezone(ET).date().isoformat()
          or following in calendar and calendar[following]["session_type"] != "closed",
          "STALE_HAR_CALENDAR")
    points = tuple(days)
    check([p.session_date for p in points] == closed[-22:], "HAR_SESSION_ORDER")
    scope = {_variance_scope(p, instrument_id, basis,
                             instant(calendar[p.session_date]["close_at"]), cutoff)
             for p in points}
    check(len(scope) == 1, "MIXED_HAR_ADJUSTMENTS")
    return dict(rv_basis=basis, variance_share_ref=variance_share_ref,
                window_audit_ref=window_audit_ref,
                **_levels([p.bps2 for p in points], basis))
