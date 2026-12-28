"""Stage one and two. The daily update receives estimates, never label rows."""
from __future__ import annotations

from collections import namedtuple
from math import sqrt
from statistics import mean, variance

from ..baseline import (
    _number,
    monitor_status,
    precision_update,
    recent_third,
    sample_budget,
    score_multiplier,
    weekly_review,
)
from ..core import check, instant
from ..estimation import coefficient_review
from ..observations import log_bps
from ..segment_baseline import _common_moments, _pool, _segment_parameters
from .daily_curves import fit_curves
from .daily_data import (
    analysis,
    eligible_member,
    har,
    history,
    parameters,
    pin,
    sessions,
    variance_profiles,
    verify,
    versioned,
)

_Segments = namedtuple("_Segments", "overnight intraday")


def _weight(research, previous, cutoff, symbol=None):
    """Q21. A previously triggered shadow discount cannot silently recover."""
    score = research.get("score")
    symbol = symbol or research.get("symbol")
    inactive = any(
        c["symbol"] == symbol and c.get("status") != "active" for c in research.get("companies", [])
    )
    if inactive or research.get("provisional") or research.get("score_effective") is False:
        score = None
    if score is not None and "score_at" in research:
        check(instant(research["score_at"]) <= cutoff, "FUTURE_SCORE")
    raw = 1.0 if score is None else score_multiplier(score)
    history = research.get("score_monitor")
    channels = {}
    if history:
        check(instant(history["available_at"]) <= cutoff, "FUTURE_SCORE_MONITOR")
        for k in ("residual", "error"):
            r = history[k]
            if r.get("test") == "NO_STANDARD_ERROR" and r["fdr_q"] is None:
                # Constant daily correlations are descriptive only. S17 uses magnitude
                # independently of the FDR statistic and must not invent a p-value.
                channel = monitor_status(r["company_counts"], correlation=None, fdr_q=None)
                check(
                    len(r["company_counts"]) == 60
                    and channel["valid_days"] >= 45
                    and abs(_number(r["correlation"])) <= 1,
                    "MONITOR_WINDOW",
                )
                channel.update(
                    correlation=r["correlation"],
                    exceeds=abs(r["correlation"]) > 0.3,
                    test="NO_STANDARD_ERROR",
                )
            else:
                channel = monitor_status(
                    r["company_counts"], correlation=r["correlation"], fdr_q=r["fdr_q"]
                )
            channels[k] = channel
    triggered = any(item["exceeds"] is True for item in channels.values())
    held = bool(previous and previous.get("score_weighting", {}).get("discounted"))
    return dict(
        mapping="S15",
        score=score,
        multiplier=1 + (raw - 1) / 2 if triggered or held else raw,
        original=raw,
        discounted=triggered or held,
        channels=channels,
        endogeneity=(
            "alert"
            if triggered
            else "held"
            if held
            else "measured"
            if channels and all(r["exceeds"] is not None for r in channels.values())
            else "insufficient"
        ),
    )


def _rows(panel, selected, market, sector):
    rows = {}
    for old, new in zip(panel, list(panel)[1:]):

        def returns(name):
            a, b = panel[old][name], panel[new][name]
            return log_bps(a["close"], b["open"]), log_bps(b["open"], b["close"])

        m, s = returns(market), returns(sector)
        for name in selected:
            on, intra = returns(name)
            rows[name, new] = _Segments((on, m[0], s[0]), (intra, m[1], s[1]))
    return rows


def _membership(settings, research, cutoff):
    members = {settings["symbol"], *settings["peers"]}
    categories = {settings["category"]} if settings.get("category") else set()
    checked = set()
    for company in research.get("companies", []):
        key = company["symbol"]
        if key not in members:
            continue
        check(key not in checked, "DUPLICATE_MEMBER")
        eligible_member(company, cutoff, target=key == settings["symbol"])
        if company.get("category"):
            categories.add(company["category"])
        checked.add(key)
    check(len(categories) <= 1, "MIXED_COHORT")
    return next(iter(categories), None)


def _single(rows, symbol, days, recent, weight, p):
    """Explicit research-only fallback. Fixed slopes, no fitted peer population."""
    params = {
        name: dict(estimate=value, posterior_variance=None, fixed=True)
        for name, value in (("beta_market", 1.0), ("beta_sector", 0.0))
    }
    audit = {}
    for intra in (False, True):
        series = [
            (r.intraday[0] if intra else r.overnight[0] - r.overnight[1])
            for r in (rows[symbol, d] for d in days)
        ]
        local = series[-len(recent) :]
        long_var, short_var = variance(series), variance(local)
        check(min(short_var, long_var) > 0, "ZERO_VARIANCE")
        for scale in (False, True):
            key = ("sigma_" if scale else "alpha_") + ("id_bps" if intra else "on_bps")
            prior, value = (sqrt(long_var), sqrt(short_var)) if scale else (0.0, mean(local))
            pv = long_var / (2 * (p["prior_days"] - 1) if scale else p["prior_days"])
            dv = short_var / (2 * (len(local) - 1) if scale else len(local))
            result = precision_update(prior, 1 / pv, value, 1 / dv, multiplier=weight)
            params[key] = result
            audit[key] = dict(
                prior=prior,
                prior_variance=pv,
                local=value,
                data_variance=dv,
                weight=weight * pv / (weight * pv + dv),
                multiplier=weight,
                shrinkage=result["estimate"] - value,
            )
    return params, audit


def _estimates(panel, settings, params, weighting):
    symbol, peers = settings["symbol"], settings["peers"]
    days = list(panel)[1:]
    recent = recent_third(days)
    weight = weighting["multiplier"]
    rows = _rows(panel, [symbol, *peers], settings["market"], settings["sector"])
    from .lifecycle import activity

    if peers:
        with activity("cohort"):
            vectors, moments = _common_moments(peers, days, rows)
    with activity("instrument"):
        if peers:
            estimates, precision, reason = _segment_parameters(
                rows, symbol, peers, days, recent, vectors, moments, weight
            )
            check(reason is None, reason)
            sigma = _pool(
                [[rows[s, d].intraday[0] for d in days] for s in peers],
                [rows[symbol, d].intraday[0] for d in recent],
                weight,
                scale=True,
            )
            check(sigma is not None, "ZERO_INTRADAY_VARIANCE")
            estimates["sigma_id_bps"], precision["sigma_id_bps"] = sigma
        else:
            moments = None
            estimates, precision = _single(rows, symbol, days, recent, weight, params)
    cohort = dict(
        peers=peers,
        excludes_target=True,
        start=days[0],
        end=days[-1],
        method="pooled_overnight" if peers else "fixed_market_prior",
        moments=moments,
        daily_free_parameters=2 if peers else 0,
        effective_sessions=len(days),
        mean_volume={s: mean(panel[d][s]["volume"] for d in days) for s in [symbol, *peers]},
        beta_market=estimates["beta_market"],
        beta_sector=estimates["beta_sector"],
    )
    cohort["version"] = pin(cohort)
    budget = sample_budget(
        recent,
        recent,
        observed_bars=0,
        effective_bars=0,
        daily_free_parameters=0,
        intraday_free_parameters=0,
    )
    return dict(
        cohort=cohort,
        recent=list(recent),
        budget=budget,
        parameters=estimates,
        precision=precision,
        beta_market=estimates["beta_market"]["estimate"],
        beta_sector=estimates["beta_sector"]["estimate"],
    )


def _changes(previous, row, research, cutoff):
    shifts, literature = {}, {}
    for name, current in row["parameters"].items():
        before = (previous or {}).get("parameters", {}).get(name)
        if before and before["posterior_variance"] is not None:
            old = before["estimate"]
            flag = weekly_review(old, before["posterior_variance"], current["estimate"])
            shifts[name] = dict(
                delta=current["estimate"] - old,
                review_required=flag,
                previous_variance=before["posterior_variance"],
                window_changed=previous["recent"] != row["recent"],
                precision_changed=previous["score_weighting"]["multiplier"]
                != row["score_weighting"]["multiplier"],
                panel_changed=previous["panel_version"] != row["panel_version"],
            )
        prior = research.get("coefficient_priors", {}).get(name)
        if prior:
            check(
                prior["source_ref"] and instant(prior["available_at"]) <= cutoff, "COEFFICIENT_REFERENCE"
            )
            literature[name] = dict(
                source_ref=prior["source_ref"],
                prior_ref=pin(prior),
                available_at=prior["available_at"],
                estimate_before_discount=prior["estimate"],
                **coefficient_review(
                    prior["estimate"],
                    current["estimate"],
                    source=prior["source"],
                    single_value_ref=prior.get("single_value_ref"),
                ),
            )
    return dict(
        changes=shifts,
        literature=literature,
        triggered=[
            k for channel in (shifts, literature) for k, r in channel.items() if r["review_required"]
        ],
    )


def fit(*, settings, at, target, calendar, panel, research, labels, previous):
    """Consume an as-of snapshot. Return a new research version or explicit refusal."""
    row = dict(
        symbol=settings["symbol"],
        at=at,
        target=target,
        selection=pin(settings),
        gaps=[],
        beta_market=None,
        beta_sector=None,
        status="blocked",
    )
    try:
        cal = sessions(calendar, target, at)
        cutoff = instant(at)
        if previous is not None:
            verify(previous, settings, target, cutoff)
        row["previous_version"] = previous["version"] if previous else None
        row["gaps"].extend(analysis(research, settings, target, cutoff))
        config = parameters(settings)
        row["config"] = config
        p = config["defaults"]
        symbol, peers = settings["symbol"], settings["peers"]
        names = [symbol, settings["market"], settings["sector"], *peers]
        check(len(names) == len(set(names)), "COHORT_MEMBERS")
        row["category"] = _membership(settings, research, cutoff)
        frozen, lag = history(panel, names, cal, at, p["cohort_days"] + 1)
        if lag:
            row["gaps"].append("LAGGED_DAILY")
        if len(peers) < 2:
            row["gaps"].append("SINGLE_PEER" if peers else "NO_PEERS_FIXED_PRIOR")
        weighting = _weight(research, previous, cutoff, symbol)
        if weighting["score"] is None:
            row["gaps"].append("SCORE_UNAVAILABLE")
        row.update(
            score_weighting=weighting,
            panel_version=pin(frozen),
            lag=lag,
            research_version=research.get("version"),
            window_end=list(frozen)[-1],
            har=har(frozen, symbol, p)[0],
            profiles=variance_profiles(frozen, symbol, cal, p),
            **_estimates(frozen, settings, p, weighting),
        )
        from .lifecycle import activity

        with activity("fit_check"):
            row["review"] = _changes(previous, row, research, cutoff)
        if "diagnostic_status" in research:
            row["review"]["diagnostics"] = research["diagnostic_status"]
            row["gaps"].extend(research["diagnostic_status"]["gaps"])
        # Keep the original labels immutable. An unresolved direction/time conflict
        # is not permission to fit the original attribution in a later cycle.
        held = {
            x["event_id"]: x
            for x in research.get("event_ledger", [])
            if (
                {
                    "direct_transmission_conflict",
                    "origin_clock_conflict",
                    "superseded",
                    "same_tier_conflict",
                    "reprint_conflict",
                }
                & set(x.get("exclusions", []))
            )
            and instant(x["available_at"]) <= cutoff
        }
        with activity("responses") as fitted:
            row["responses"] = fit_curves(settings, cal, labels, cutoff, config, held=held)
            if "SHORT_EVENT_LIBRARY" in row["responses"]["gaps"]:
                fitted("waiting", "samples")
        row["gaps"].extend(row["responses"]["gaps"])
        row["review"].update(
            response_version=pin(row["responses"]), cohort_version=row["cohort"]["version"]
        )
        row["status"] = "estimated" if peers else "prior_only"
    except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
        row["gaps"].append(str(exc) if isinstance(exc, ValueError) else "INVALID_TRAINING_INPUT")
        row.update(beta_market=None, beta_sector=None)
    return versioned(row)
