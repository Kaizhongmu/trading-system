"""Shadow-only R04 replay on an independently pinned clean_cohort panel."""
from __future__ import annotations

from dataclasses import asdict
from math import isclose, sqrt
from statistics import mean, variance

from .baseline import (_number, _references, precision_update, recent_third,
                       sample_budget, score_weighting)
from .cohort import _moments, _reviewed_members
from .core import canonical, check, digest, instant, validate
from .desk_inputs import settings
from .estimation import cohort_betas
from .hierarchical import _completed
from .observations import log_bps, range_position
from .run_policy import decision_ref


def _rows(panel):
    result, benchmarks = {}, {}
    ids = dict(panel.members)
    for row in panel.rows:
        i, d = row.instrument_id, row.trading_date
        check(i in ids and d in panel.dates and (i, d) not in result, "ROW_OUTSIDE_PANEL")
        vectors = row.overnight, row.intraday, row.full_day
        for vector in vectors:
            check(len(vector) == 3, "RETURN_VECTOR")
            for value in vector:
                _number(value)
        factors = tuple(v[1:] for v in vectors)
        check(benchmarks.setdefault(d, factors) == factors, "BENCHMARK_CONFLICT")
        check(all(isclose(on + intra, full, abs_tol=1e-8, rel_tol=0)
                  for on, intra, full in zip(*vectors)), "RETURN_SPLIT")
        opening, high, low, close = row.prices
        for value in (opening, close):
            range_position(value, low, high)
        check(row.intraday[0] == log_bps(opening, close), "INTRADAY_BASIS")
        result[i, d] = row
    for i in ids:
        for a, b in zip(panel.dates, panel.dates[1:]):
            if (i, a) in result and (i, b) in result:
                now = result[i, b]
                check(now.overnight[0] == log_bps(result[i, a].prices[-1], now.prices[0]),
                      "OVERNIGHT_BASIS")
    return result


def _common_moments(peers, dates, rows):
    vectors = [(mean(rows[i, d].overnight[0] for i in peers),
                *rows[peers[0], d].overnight[1:]) for d in dates]
    return vectors, _moments(vectors, variance_ddof=1)


def _slopes(vectors, moments, dates):
    # Stage-one centering is fixed. No new intercept or reversal coefficient.
    gram = moments["centered_bps2"]
    mm, ms = gram[1][1:]
    ss = gram[2][2]
    det = mm * ss - ms * ms
    if det <= 1e-10 * mm * ss:
        return None
    try:
        beta = cohort_betas(dict(moments, included_dates=dates, observed_sessions=len(dates)),
                            method="joint_centered_moments", daily_free_parameters=2)
    except ValueError as exc:
        if str(exc) != "INVALID_RESPONSE_MOMENTS":
            raise
        return None
    # Conditional common-slope uncertainty under the centered linear model.
    residual = [y - beta["beta_market"] * m - beta["beta_sector"] * s for y, m, s in vectors]
    noise = variance(residual) * (len(dates) - 1) / (len(dates) - 3)
    if noise <= 0:
        return None
    return {name: dict(estimate=beta[name], posterior_variance=_number(noise * diag / det))
            for name, diag in (("beta_market", ss), ("beta_sector", mm))}


def _pool(series, recent, multiplier, *, scale=False):
    # Peer dispersion net of sampling noise. Keep the common shock in the
    # mean's variance. For scales use the normal delta approximation.
    n = len(series[0])

    def summary(values):
        v = variance(values)
        if scale:
            return sqrt(v), v / (2 * (len(values) - 1))
        return mean(values), v / len(values)

    estimates, errors = zip(*(summary(x) for x in series))
    between = max(0., variance(estimates) - mean(errors)) if len(series) > 1 else None
    common = mean(estimates)
    common_var = mean(errors) if scale else variance(tuple(map(mean, zip(*series)))) / n
    prior_var = common_var + (between or 0.)
    local, data_var = summary(recent)
    if min(prior_var, data_var) <= 0:
        return None
    value = precision_update(common, 1 / prior_var, local, 1 / data_var, multiplier=multiplier)
    audit = dict(prior=common, prior_variance=prior_var, between_variance=between,
                 local=local, data_variance=data_var, multiplier=multiplier,
                 weight=multiplier * prior_var / (multiplier * prior_var + data_var),
                 shrinkage=value["estimate"] - local)
    return value, audit


def _segment_parameters(rows, instrument_id, peers, dates, recent, vectors, moments, multiplier):
    """Pure R04 arithmetic on validated segment returns. No approval or score lookup."""
    params = _slopes(vectors, moments, dates)
    if params is None:
        return None, None, "UNIDENTIFIED_FACTORS"

    def values(i, days, intraday):
        if intraday:
            return tuple(rows[i, d].intraday[0] for d in days)
        return tuple(y - params["beta_market"]["estimate"] * m
                     - params["beta_sector"]["estimate"] * s
                     for y, m, s in (rows[i, d].overnight for d in days))

    precision = {}
    for key in ("alpha_on_bps", "alpha_id_bps", "sigma_on_bps"):
        intra = key == "alpha_id_bps"
        pooled = _pool(tuple(values(i, dates, intra) for i in peers),
                       values(instrument_id, recent, intra), multiplier,
                       scale=key == "sigma_on_bps")
        if pooled is None:
            return None, None, "ZERO_VARIANCE"
        params[key], precision[key] = pooled
    return params, precision, None


def fit_segment_baseline(panel, *, instrument_id, cohort_id, as_of, r04_decision_ref,
                         score_inputs=None, close_times=None):
    """Caller supplies an audited stage-one panel and optional early close instants."""
    _reviewed_members(panel)
    _references(instrument_id, cohort_id, panel.category_id, panel.snapshot_ref,
                panel.list_version, r04_decision_ref)
    config = settings()
    rule = config["R04"]
    check(r04_decision_ref == decision_ref("R04") and rule["peers_exclude_self"]
          and rule["estimator"] == "hierarchical", "R04_DECISION")
    check(instant(panel.as_of) == instant(as_of), "PANEL_CUTOFF")
    _completed(panel.dates, as_of, close_times)
    members = dict(panel.members)
    check(instrument_id in members, "OUTSIDE_COHORT")
    peers = tuple(i for i in members if i != instrument_id)
    rows = _rows(panel)
    evidence = score_inputs if score_inputs is not None else dict(
        score=None, effective_day=None, available_at=None, score_snapshot_ref=None,
        mapping_version=None)
    weighting = score_weighting(instrument_id=instrument_id, list_version=panel.list_version,
                                as_of=as_of, **evidence)
    dates = panel.dates
    recent = dates[-rule["recent_sessions"]:]
    observed = tuple(d for d in recent if (instrument_id, d) in rows)
    budget = sample_budget(recent, observed, observed_bars=0, effective_bars=0,
                           daily_free_parameters=0, intraday_free_parameters=0) if recent else None
    common_days = sum(bool(peers) and all((i, d) in rows for i in peers) for d in dates)
    result = dict(status="degraded", published=False, instrument_id=instrument_id,
                  category_id=panel.category_id, cohort_id=cohort_id, list_version=panel.list_version,
                  as_of=as_of, r04_decision_ref=r04_decision_ref, version=config["version"],
                  panel_digest=digest(canonical(asdict(panel))), peers=peers,
                  common_sessions=common_days, observed_sessions=len(observed),
                  window_start=recent[0] if recent else None, window_end=recent[-1] if recent else None,
                  budget=budget, score_weighting=weighting, parameters=None,
                  fit_report_ref=None, precision_audit_ref=None)
    if len(dates) != rule["sessions"]:
        return dict(result, reason="SESSION_WINDOW")
    check(recent == recent_third(dates), "R04_WINDOW")
    if not peers:
        return dict(result, reason="NO_PEERS")
    if any(s != "active" for s in members.values()):
        return dict(result, reason="INACTIVE_MEMBER")
    if panel.gaps or len(rows) != len(dates) * len(members):
        return dict(result, reason="INCOMPLETE_PANEL")
    vectors, moments = _common_moments(peers, dates, rows)
    result.update(common_moments_digest=digest(canonical(dict(
        panel=result["panel_digest"], peers=peers, dates=dates, segment="overnight",
        weighting="equal", moments=moments))), beta_residual_df=len(dates)-3,
        local_sigma_df=len(recent)-1)
    params, precision, failure = _segment_parameters(
        rows, instrument_id, peers, dates, recent, vectors, moments, weighting["multiplier"])
    if failure:
        return dict(result, reason=failure)
    result.update(parameters=params, precision=precision, common_daily_free_parameters=2,
                  reason="SINGLE_PEER" if len(peers) == 1 else None)
    if result["reason"] is None:
        result["status"] = "ok"
    result["precision_audit_ref"] = digest(canonical(dict(
        score_inputs=score_inputs, precision=precision, panel=result["panel_digest"],
        as_of=as_of, instrument_id=instrument_id, decision=r04_decision_ref)))
    result["fit_report_ref"] = digest(canonical(dict(report=result, close_times=close_times)))
    return result


def segment_review_digest(payload, *, panel, as_of, score_inputs=None, close_times=None):
    """Independent reviewer pin. Does not authenticate a sender or issue an approval."""
    return digest(canonical(dict(payload=payload, panel=asdict(panel), as_of=as_of,
                                 score_inputs=score_inputs, close_times=close_times,
                                 decision=decision_ref("R04"))))


def verify_segment_baseline(payload, *, panel, har, verified_refs, reviewed_digest,
                            instrument_id, cohort_id, as_of, r04_decision_ref,
                            score_inputs=None, close_times=None):
    """Replay against independent HAR, references and a separately reviewed digest."""
    validate("predictions.baseline", payload)
    result = fit_segment_baseline(panel, instrument_id=instrument_id, cohort_id=cohort_id,
                                  as_of=as_of, r04_decision_ref=r04_decision_ref,
                                  score_inputs=score_inputs, close_times=close_times)
    check(result["status"] == "ok", "BASELINE_DEGRADED")
    keys = ("instrument_id", "category_id", "list_version", "cohort_id", "window_start",
            "window_end", "observed_sessions", "r04_decision_ref", "fit_report_ref",
            "precision_audit_ref", "score_weighting")
    expected = dict({key: result[key] for key in keys}, har=har,
                    **result["parameters"], **result["budget"])
    check(canonical(expected) == canonical({k: payload[k] for k in expected}), "BASELINE_REPLAY")
    refs = {payload[k] for k in ("endogeneity_report_ref", "change_report_ref",
                                 "r04_decision_ref", "fit_report_ref", "precision_audit_ref")}
    refs.update((panel.snapshot_ref, cohort_id, har["window_audit_ref"], har["variance_share_ref"]))
    if result["score_weighting"]["status"] == "APPLIED":
        refs.update((score_inputs["score_snapshot_ref"], score_inputs["mapping_version"],
                     score_inputs["score"]["company_snapshot_ref"]))
    _references(*refs)
    check(isinstance(verified_refs, (set, frozenset, dict)) and refs <= set(verified_refs),
          "BASELINE_REFS")
    check(reviewed_digest == segment_review_digest(payload, panel=panel, as_of=as_of,
                                                   score_inputs=score_inputs, close_times=close_times),
          "BASELINE_REVIEW_MISMATCH")
    return result
