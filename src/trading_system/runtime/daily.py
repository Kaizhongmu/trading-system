"""Part 1 Communicate workers. Daily reads aggregates, never event labels."""
from __future__ import annotations

from fractions import Fraction
from math import exp, sqrt
from statistics import mean

from .. import safety
from ..baseline import _number
from ..calibration import next_error_rate, rank
from ..core import check, instant
from ..observations import log_bps
from ..prior import means
from . import daily_coverage, day_slot
from .daily_data import analysis, checkpoint, har, history, pin, premarket, sessions, verify, versioned
from .daily_factors import news, profile, regime_scores, volatility_terms, weak
from .daily_review import review
from .integrity import adjustment_kind
from .daily_train import fit

__all__ = ("fit", "prior", "review")


def _interval(
    records, center, cutoff, target, overlay, iv_mode, basis, calendar, key, gap_pp=10, scope=None
):
    """Only actual issued coverage feedback drives ACI. Scalar errors seed ranks."""
    window = overlay["S22"]["window_sessions"]
    rates = {80: Fraction(1, 5), 90: Fraction(1, 10)}
    values, dates, last, feedback = [], [], "", {}
    evaluated = {}
    if scope is None:
        # A direct calibration probe supplies an already selection-filtered stream.
        anchor = next(
            (
                r["coverage_scope"]
                for r in reversed(records)
                if type(r) is dict
                and r["day"] < target
                and instant(r["available_at"]) <= cutoff
                and daily_coverage.valid(r.get("coverage_scope"))
            ),
            None,
        )
        if anchor:
            scope = dict(
                anchor,
                rv_basis=basis,
                iv_mode=iv_mode,
                overlay_version=overlay["version"],
                overlay_ref=pin(overlay),
            )
    for r in records:
        if type(r) is dict:
            if r["day"] >= target or instant(r["available_at"]) > cutoff:
                continue
            check(last < r["day"], "ERROR_SEQUENCE")
            last = r["day"]
            if r.get("rv_basis", basis) != basis:
                continue
            if r["day"] in calendar:
                stamp = calendar[r["day"]]["open_at" if key == "on" else "close_at"]
                check(instant(stamp) <= instant(r["available_at"]), "IMMATURE_ERROR")
            error = _number(r["error"])
            dates.append((len(values), r["day"], r["available_at"]))
            hits = r.get("hits") or {}
            if all(str(level) in hits for level in rates):
                check(len(values) >= window, "EARLY_ACI_FEEDBACK")
                for level, old in rates.items():
                    hit = hits[str(level)]
                    check(type(hit) is bool, "ACI_HIT")
                    rates[level], _ = next_error_rate(
                        old,
                        target=level,
                        missed=not hit,
                        gamma=overlay["T14"]["aci_gamma"],
                        window=window,
                    )
                feedback[r["day"]] = hits
            if (
                scope
                and r.get("coverage_ready") is True
                and r.get("coverage_scope") == scope
                and type(hits.get("90")) is bool
            ):
                evaluated[r["day"]] = hits
        else:
            error = _number(r)
        values.append(abs(error))
    # Only T16 uses a session window. A missing label or unissued band still
    # occupies its trading day. ACI and conformal ranks keep the full history.
    days = [d for d, session in calendar.items() if d < target and session["open_at"]][-window:]
    recent = [evaluated.get(day) for day in days]
    mature = [hits for hits in recent if hits is not None]
    coverage = {}
    for level in ("80", "90"):
        observed = [r[level] for r in mature if level in r]
        coverage[level] = mean(observed) if observed else None
    trial = dict(T16_min_days=60, T16_gap_pp=gap_pp)
    monitor = safety._coverage([(int(r["90"]), 1) if r is not None else None for r in recent], trial)
    report = dict(
        observations=len(values),
        updates=len(feedback),
        window=window,
        version=pin([key, basis, values, dates, feedback, days, trial, scope, recent]),
        scope_ref=pin(scope) if scope else None,
        coverage=coverage,
        coverage_sessions=monitor["sessions"],
        mature_sessions=monitor["mature_sessions"],
        coverage_start=days[0] if days else None,
        coverage_end=days[-1] if days else None,
        warning=monitor["would_alert"],
        rates={str(k): float(v) for k, v in rates.items()},
    )
    if len(values) < window:
        return None, report
    ordered = sorted(values[-window:])
    width = {k: ordered[rank(window, v) - 1] for k, v in rates.items()}
    width[90] = max(width.values())
    factor = overlay["T09"]["iv_off_width"] if iv_mode == "OFF" else 1.0
    return {str(k): [center - factor * v, center + factor * v] for k, v in width.items()}, report


def _bands(errors, row, cutoff, overlay, calendar, gap_pp=10):
    audit, bands, prices = {}, {}, {}
    for key in ("on", "id", "close"):
        bands[key], audit[key] = _interval(
            errors.get(key, []),
            row["mu_" + key],
            cutoff,
            row["target"],
            overlay,
            row["iv_mode"],
            row["rv_basis"],
            calendar,
            key,
            gap_pp,
            daily_coverage.identity(row),
        )
        if audit[key]["warning"]:
            row["gaps"].append("T16_COVERAGE_" + key.upper())
        if bands[key] is None:
            row["gaps"].append("INSUFFICIENT_CALIBRATION_" + key.upper())
        elif key != "id" and row["previous_close"] is not None:
            prices[key] = {
                k: [row["previous_close"] * exp(value / 10000) for value in pair]
                for k, pair in bands[key].items()
            }
    return dict(bands=bands, calibration=audit, price_bands=prices)


def _market(data, name, pre):
    rows = [by_symbol[name] for by_symbol in data.values()]
    gaps = [log_bps(a["close"], b["open"]) for a, b in zip(rows, rows[1:])]
    intra = [log_bps(r["open"], r["close"]) for r in rows[1:]]
    return dict(
        on=pre["pre_bps"] if pre else mean(gaps),
        id=mean(intra),
        basis="premarket" if pre else "mean_completed_gaps",
    )


def estimate(baseline, market_forecast, sector_forecast, impact, terms, *, with_terms=False):
    estimates = baseline["parameters"]
    bm = baseline["beta_market"]
    return means(
        alpha_on=estimates["alpha_on_bps"]["estimate"],
        alpha_id=estimates["alpha_id_bps"]["estimate"],
        beta_market=bm,
        beta_sector=baseline["beta_sector"],
        market_pre=market_forecast["on"],
        sector_pre=sector_forecast["on"],
        event_on=impact["on"],
        event_id=impact["id"],
        weak_on=0.0,
        weak_id=terms["id"],
        phi=baseline["config"]["overlay"]["D129"]["phi"],
        market_benchmark_on=bm * market_forecast["on"],
        market_benchmark_id=bm * market_forecast["id"],
        with_terms=with_terms,
    )


def _prepare(row, settings, at, target, calendar, panel, research, baseline, errors):
    cal = sessions(calendar, target, at)
    days = list(cal)
    cutoff = instant(at)
    verify(baseline, settings, target, cutoff)
    row["gaps"].extend(baseline["gaps"])
    check(baseline["status"] != "blocked", "BASELINE_BLOCKED")
    row["gaps"].extend(analysis(research, settings, target, cutoff))
    point = checkpoint(at, days)
    active = next((c for c in research.get("companies", []) if c["symbol"] == settings["symbol"]), None)
    if baseline.get("category") and active and active.get("category"):
        check(active["category"] == baseline["category"], "BASELINE_CATEGORY")
    if point == "initialization":
        row["gaps"].append("OFF_CHECKPOINT")
    same_day = point == "v2"
    pre_day = target if same_day else days[-2]
    symbol, market, sector = settings["symbol"], settings["market"], settings["sector"]
    names = [symbol, market, sector]
    data, lag = history(panel, names, cal, at, 22)
    if lag:
        row["gaps"].append("LAGGED_DAILY")
    if any(adjustment_kind(r) == "raw" for d in data.values() for r in d.values()):
        row["gaps"].append("RAW_PRICES")
    pre = {s: premarket(panel, pre_day, s, cutoff, same_day=same_day) for s in names}
    for key, name in zip(("STOCK", "MARKET", "SECTOR"), names):
        if pre[name] is None:
            row["gaps"].append("NO_" + key + "_PRE")
        elif pre[name]["pre_volume"] is None:
            row["gaps"].append("NO_" + key + "_PRE_VOLUME")
    cfg = baseline["config"]
    p, overlay = cfg["defaults"], cfg["overlay"]
    estimates = baseline["parameters"]
    bm, bs = baseline["beta_market"], baseline["beta_sector"]
    on_sigma = estimates["sigma_on_bps"]["estimate"]
    market_forecast = _market(data, market, pre[market])
    sector_forecast = _market(data, sector, pre[sector])
    market_on, market_id = bm * market_forecast["on"], bm * market_forecast["id"]
    impact = news(research, days, symbol, baseline, cutoff)
    if any(i["mode"] == "NO_COLD_AMPLITUDE" for i in impact["impacts"]):
        row["gaps"].append("NO_COLD_AMPLITUDE")
    levels, values = har(data, symbol, p)
    rv_basis = levels["rv_basis"]
    if rv_basis == "RANGE_PROXY":
        row["gaps"].append(rv_basis)
    terms = weak(research, settings, data, (bm, bs), p, estimates["sigma_id_bps"]["estimate"], cutoff)
    risk = volatility_terms(
        data, symbol, pre[symbol], levels, impact["flags"], p, overlay, calendar=cal, pre_day=pre_day
    )
    if risk["volume_ratio"] is None:
        row["gaps"].append("VOLUME_WINDOW_INCOMPLETE")
    if risk["pre_volume_window"] and risk["pre_volume_ratio"] is None:
        row["gaps"].append("PRE_VOLUME_WINDOW_INCOMPLETE")
    sigma_day = risk["sigma_day_bps"]
    detail = day_slot.prepare(settings, data, cal, target, levels["sigma_bps"], lag)
    delta = detail["contribution_bps"]
    if delta is not None:
        terms.update(id_before_candle=terms["id"], candle_bps=2 * delta)
        terms["id"] += 2 * delta
    forecast = estimate(baseline, market_forecast, sector_forecast, impact, terms)
    mu_on, mu_id = forecast["mu_on_bps"], forecast["mu_id_bps"]
    row["day_slot"] = day_slot.complete(detail, mu_on + mu_id, on_sigma, sigma_day)
    if risk["iv_mode"] == "OFF":
        row["gaps"].append("IV_OFF")
    previous, last = [d[symbol] for d in data.values()][-2:]
    market_state = regime_scores(
        days,
        symbol,
        levels,
        values,
        sigma_day,
        on_sigma,
        pre[symbol],
        errors.get("sigma", []),
        impact,
        cutoff,
        overlay,
        log_bps(previous["close"], last["open"]),
    )
    if market_state["q_sigma"] is None:
        row["gaps"].append("SHORT_SIGMA_HISTORY")
    yesterday = levels["last_bps2"] if not lag else None
    reference = last["close"] if not lag else None
    shares, method = profile(cal[target], settings["minutes"], baseline["profiles"])
    row.update(
        status="research",
        checkpoint=point,
        pre_day=pre_day,
        pre=pre,
        lag=lag,
        previous_close=reference,
        panel_version=pin(data),
        window_end=levels["last"],
        rank=research.get("rank"),
        start=research.get("start"),
        research_version=research.get("version"),
        baseline_version=baseline["version"],
        beta_market=bm,
        beta_sector=bs,
        market_on=market_on,
        market_id=market_id,
        market_forecast=market_forecast,
        sector_forecast=sector_forecast,
        mu_on=mu_on,
        mu_id=mu_id,
        mu_close=mu_on + mu_id,
        implied_open=reference * exp(mu_on / 10000) if reference else None,
        implied_close=reference * exp((mu_on + mu_id) / 10000) if reference else None,
        sigma_on=on_sigma,
        sigma_day=sigma_day,
        shares=shares,
        profile_method=method,
        sigma_slots=[sigma_day * sqrt(s) for s in shares],
        weak=terms,
        events=impact,
        event_flags=impact["flags"],
        risk=risk,
        har=levels,
        rv_basis=rv_basis,
        rv_yesterday_bps2=yesterday,
        sigma_yesterday=sqrt(yesterday) if yesterday else None,
        iv_mode=risk["iv_mode"],
        **market_state,
    )
    row.update(daily_coverage.series(settings, overlay, rv_basis, risk["iv_mode"]))
    row.update(
        _bands(errors, row, cutoff, overlay, cal, settings.get("safety", {}).get("T16_gap_pp", 10))
    )
    return versioned(row)


def prior(*, settings, at, target, calendar, panel, research, baseline, errors):
    """A missing mandatory input yields an explicit stop, never a zero forecast."""
    row = dict(symbol=settings["symbol"], target=target, at=at, gaps=[])
    try:
        if type(errors) is list:
            errors = {"id": errors}
        check(type(errors) is dict, "CALIBRATION_INPUT")
        return _prepare(row, settings, at, target, calendar, panel, research, baseline, errors)
    except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
        gaps = row["gaps"] + [str(exc) if isinstance(exc, ValueError) else "INVALID_PRIOR_INPUT"]
        return versioned(
            dict(
                symbol=settings["symbol"],
                target=target,
                at=at,
                gaps=gaps,
                status="blocked",
                mu_on=None,
                mu_id=None,
                sigma_day=None,
                sigma_on=None,
                q_sigma=None,
                regime={},
                shares=[],
                beta_market=None,
                beta_sector=None,
                market_on=None,
                market_id=None,
                sigma_yesterday=None,
                rv_yesterday_bps2=None,
                bands={"id": None, "on": None, "close": None},
            )
        )
