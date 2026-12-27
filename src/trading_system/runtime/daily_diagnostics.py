"""Q21 and S13 evidence available to the research baseline, never an order route."""
from __future__ import annotations

from collections import Counter, defaultdict
from fractions import Fraction
from functools import lru_cache
from math import lcm

from ..baseline import _number
from ..core import canonical, check, decode, instant
from ..monitoring import CHANNELS, _daily, _rolling, adjusted_q
from ..observations import log_bps
from ..training import day_test
from .daily_data import analysis, pin
from .integrity import adjustment_kind
from .outcomes import _observable
from .research_evidence import ERRORS, text

_clock = lru_cache(maxsize=2048)(instant)
UNITS = dict(
    alpha_on_bps="log_bps",
    alpha_id_bps="log_bps",
    sigma_on_bps="log_bps",
    sigma_id_bps="log_bps",
    beta_market="ratio",
    beta_sector="ratio",
)


def _reviewed(feed, settings, at, gaps):
    """Require a separate author and reviewer, one receipt and one visible version."""
    receipts, counts = defaultdict(dict), Counter()
    for ready, row in feed.envelopes("diagnostic_review", at):
        if not text(row.get("review_ref")) or not text(row.get("source_sha256")):
            gaps["INVALID_DIAGNOSTIC_REVIEW"] += 1
            continue
        receipts[row["source_sha256"]].setdefault(pin(row), (ready, row))
    for records in receipts.values():
        counts.update(row["review_ref"] for _, row in records.values())
    scope = pin(settings)
    selected = {settings["symbol"], *settings["peers"]}
    priors, forecasts = defaultdict(dict), defaultdict(dict)
    for kind in ("coefficient_prior", "diagnostic_forecast"):
        for received, row in feed.envelopes(kind, at):
            if row.get("selection_ref") != scope:
                continue
            try:
                ref = pin(row)
                items = receipts[ref]
                check(len(items) == 1, "MISSING_OR_CONFLICTING_REVIEW")
                receipt, (ready, review) = next(iter(items.items()))
                reviewed = _clock(review["available_at"])
                cutoff = max(_clock(received), _clock(ready))
                check(
                    review["decision"] == "approved"
                    and review["subject_kind"] == kind
                    and counts[review["review_ref"]] == 1
                    and text(row["source_ref"])
                    and text(review["reviewer"])
                    and text(row["by"])
                    and review["reviewer"].strip() != row["by"].strip()
                    and _clock(row["available_at"]) <= reviewed <= cutoff <= _clock(at),
                    "DIAGNOSTIC_REVIEW",
                )
                value = dict(
                    record=ref,
                    source_ref=row["source_ref"],
                    receipt=receipt,
                    review_ref=review["review_ref"],
                    available_at=cutoff.isoformat(),
                )
                if kind == "coefficient_prior":
                    name = row["parameter"]
                    check(
                        row["symbol"] == settings["symbol"]
                        and row["unit"] == UNITS[name]
                        and row["source"] in ("published", "unpublished", "local")
                        and text(row["citation"])
                        and text(row["locator"])
                        and _clock(row["prior_at"]) <= _clock(row["available_at"])
                        and _clock(at) < _clock(row["valid_until"]),
                        "LITERATURE_EVIDENCE",
                    )
                    estimate = _number(row["estimate"])
                    check(not name.startswith("sigma") or estimate > 0, "NONPOSITIVE_SCALE")
                    if "single_value_ref" in row:
                        check(text(row["single_value_ref"]), "SINGLE_VALUE_REF")
                        value["single_value_ref"] = row["single_value_ref"]
                    priors[name].setdefault(
                        ref,
                        dict(
                            value,
                            source=row["source"],
                            estimate=estimate,
                            citation=row["citation"],
                            locator=row["locator"],
                            unit=row["unit"],
                        ),
                    )
                else:
                    symbol, day = row["symbol"], row["day"]
                    check(
                        symbol in selected
                        and symbol != settings["symbol"]
                        and text(day)
                        and text(row["score_version"])
                        and row["unit"] == "log_bps"
                        and _clock(row["issued_at"]) <= _clock(row["available_at"]),
                        "PEER_FORECAST",
                    )
                    forecasts[day, symbol].setdefault(
                        ref,
                        dict(
                            value,
                            issued_at=row["issued_at"],
                            score_version=row["score_version"],
                            mu_id=_number(row["mu_id"]),
                        ),
                    )
            except ERRORS:
                gaps["UNVERIFIED_" + kind.upper()] += 1

    def unique(items):
        out = {}
        for key, versions in items.items():
            if len(versions) == 1:
                out[key] = next(iter(versions.values()))
            else:
                gaps["CONFLICTING_DIAGNOSTIC_INPUT"] += 1
        return out

    return unique(priors), unique(forecasts)


def _forecast(symbol, company, day, settings, issued, projections, opening, score_at, gaps):
    if symbol == settings["symbol"]:
        return _number(issued["card"]["mu_id"]), issued["card"]["version"]
    row = projections.get((day, symbol))
    if not row:
        return None, None
    known = max(_clock(company["as_of"]), _clock(company["status_at"]), _clock(score_at))
    if (
        known <= _clock(row["issued_at"]) <= _clock(row["available_at"]) < opening
        and row["score_version"] == company["score_version"]
    ):
        return row["mu_id"], pin(row)
    gaps["MISALIGNED_PEER_FORECAST"] += 1
    return None, None


def _scale(weights):
    """Convert percentage weights to an exact common integer scale once per window."""
    parts = {k: Fraction(str(v)) for k, v in weights.items()}
    denom = lcm(*(w.denominator for w in parts.values()))
    return {k: int(v * denom) for k, v in parts.items()}, 100 * denom


def _score(company, scale):
    weights, denom = scale
    scores = company["scores"]
    check(
        scores.keys() == weights.keys() and all(type(v) is int and 1 <= v <= 5 for v in scores.values()),
        "SCORE_RANGE",
    )
    return sum(weights[k] * v for k, v in scores.items()) / denom


def _points(book, feed, settings, day, session, issued, label, at, forecasts, gaps, scale):
    """Reconstruct each cross section from the actual pre-open freeze and first targets."""
    opening, close = _clock(session["open_at"]), _clock(session["close_at"])
    card, checkpoint = issued["card"], issued["checkpoint"]
    issue = _clock(issued["at"])
    old = book.read("research", checkpoint["research"])
    check(
        old
        and pin(old) == checkpoint["research"]
        and old["version"] == card["research_version"]
        and old["selection_ref"] == pin(settings)
        and card["version"] == pin({k: v for k, v in card.items() if k != "version"})
        and issued["symbol"] == card["symbol"] == settings["symbol"]
        and card["target"] == checkpoint["target"] == day
        and _clock(old["score_at"]) <= _clock(old["at"]) <= _clock(card["at"]) <= issue < opening
        and close <= _clock(label["observed_at"]) <= _clock(label["available_at"]) <= _clock(at),
        "MONITOR_ISSUE",
    )
    analysis(old, settings, day, opening)
    companies = {r["symbol"]: r for r in old["companies"]}
    eligible = set(settings["peers"]) | {settings["symbol"]}
    if not any(r.get("rank") for symbol, r in companies.items() if symbol in eligible):
        gaps["NO_EFFECTIVE_SCORES"] += 1
        return [], len(eligible)

    def quote_units(row):
        return [row.get(k) for k in ("source", "adjustment_version", "currency", "price_basis")]

    def quote(symbol):
        if symbol == settings["symbol"]:
            row = feed.price(
                symbol,
                day,
                label.get("input_cutoff", label["available_at"]),
                scope=issued.get("price_scope"),
            )
        else:
            row = feed.price(
                symbol,
                day,
                at,
                match=lambda r: adjustment_kind(r) == "adjusted" and quote_units(r) == basis,
            )
        check(
            _observable(row, symbol, day)
            and adjustment_kind(row) == "adjusted"
            and text(row.get("adjustment_version"))
            and close <= _clock(row["available_at"]) <= _clock(at),
            "MONITOR_PRICE",
        )
        return log_bps(row["open"], row["close"]), quote_units(row), pin(row)

    stock, basis, stock_ref = quote(settings["symbol"])
    check(stock == _number(label["id"]) and label["basis"] == "adjusted", "MONITOR_LABEL")
    market, m_basis, m_ref = quote(settings["market"])
    sector, s_basis, s_ref = quote(settings["sector"])
    check(basis == m_basis == s_basis, "MONITOR_BASIS")
    effect = _number(card["beta_market"]) * market + _number(card["beta_sector"]) * sector
    points = []
    for symbol in sorted(eligible):
        try:
            company = companies[symbol]
            measured = company.get("score_at", old.get("assessment_at", old["score_at"]))
            check(
                company["status"] == "active"
                and not company["missing_fields"]
                and company["rank"]
                and company["total"] == _score(company, scale)
                and company["score_version"]
                == pin([company["score_source"], company["scores"], company["reasons"]])
                and _clock(measured) <= _clock(old["at"])
                and _clock(company["as_of"]) <= issue
                and _clock(company["status_at"]) <= issue,
                "SCORE_NOT_EFFECTIVE",
            )
            y, units, price = (stock, basis, stock_ref) if symbol == settings["symbol"] else quote(symbol)
            check(units == basis, "MONITOR_BASIS")
            forecast, ref = _forecast(
                symbol, company, day, settings, issued, forecasts, opening, measured, gaps
            )
            points.append(
                dict(
                    company_id=symbol,
                    membership="regular",
                    score_state="EFFECTIVE",
                    score=company["total"],
                    residual_bps=y - effect,
                    error_bps=y - forecast if forecast is not None else None,
                    evidence=pin([checkpoint["research"], card["version"], price, m_ref, s_ref, ref]),
                )
            )
        except ERRORS:
            gaps["EXCLUDED_COMPANY"] += 1
    return points, len(eligible) - len(points)


def _statistics(samples, dates):
    """S16–20. Equally weighted valid dates, fixed two-channel family, no imputed p values."""
    channels, tests = {}, {}
    for key in CHANNELS:
        channel = _rolling([s[key] for s in samples], [1] * len(samples))
        channels[key] = channel
        r = channel["correlation"]
        if r is None:
            channel.update(test="INSUFFICIENT_CROSS_SECTIONS")
            continue
        series = {day: [value] for day, value in zip(dates, channel["daily_correlations"])}
        test = day_test(series, aggregation="mean", alternative="less" if r < 0 else "greater")
        channel.update(test=test.get("reason", "TWO_SIDED_DAY_T"), t=test.get("t"), exceeds=abs(r) > 0.3)
        if test["status"] == "MEASURED":
            tests[key] = min(1.0, 2 * test["p_raw"])
    for k, q in (adjusted_q(tuple(tests), tests, method="BY") if tests else {}).items():
        channels[k].update(p_value=tests[k], fdr_q=q)
    return dict(channels, adjustment="BY", hypotheses=list(CHANNELS), tests=len(tests))


def _monitor(book, feed, settings, calendar, at, target, forecasts, gaps):
    cutoff = _clock(at)
    days = [
        r
        for r in calendar
        if r.get("open_at") and r["session_date"] < target and _clock(r["close_at"]) <= cutoff
    ][-60:]
    dates = [s["session_date"] for s in days]
    check(
        all(_clock(s["available_at"]) <= cutoff for s in days)
        and all(x["next_session"] == y["session_date"] for x, y in zip(days, days[1:])),
        "MONITOR_CALENDAR",
    )
    issues = {
        d: (row, label)
        for d, row, label in book.rows("daily", at, labeled=True, descending=True, limit=60)
        if row["issued"] and row["settings"] == settings and d in dates
    }
    samples, refs, excluded = [], [], []
    scale = _scale(settings["weights"])
    for d, s in zip(dates, days):
        points, missing = [], None
        if d in issues:
            try:
                points, missing = _points(
                    book, feed, settings, d, s, *issues[d], at, forecasts, gaps, scale
                )
            except ERRORS:
                gaps["UNUSABLE_DAILY_EVIDENCE"] += 1
        refs.append(pin(points) if points else None)
        samples.append(_daily(points)[0])
        excluded.append(missing)
    return dict(
        available_at=at,
        dates=dates,
        selection=pin(settings),
        issue_days=len(issues),
        basis="adjusted_open_close_joint_beta",
        evidence=refs,
        excluded_scores=excluded,
        **_statistics(samples, dates),
    )


def supplement(*, book, feed, settings, research, at, target, calendar):
    """Bind only as-of diagnostics to the original Agent 3 handoff without editing its review."""
    check(
        research.get("version") == pin({k: v for k, v in research.items() if k != "version"})
        and research["selection_ref"] == pin(settings)
        and research["target"] == target
        and _clock(research["at"]) <= _clock(at),
        "DIAGNOSTIC_SCOPE",
    )
    gaps = Counter()
    priors, forecasts = _reviewed(feed, settings, at, gaps)
    monitor = _monitor(book, feed, settings, calendar, at, target, forecasts, gaps)
    if not priors:
        gaps["NO_REVIEWED_COEFFICIENT_PRIORS"] += 1
    for channel in CHANNELS:
        if monitor[channel]["correlation"] is None:
            gaps["INSUFFICIENT_" + channel.upper() + "_MONITOR"] += 1
        elif monitor[channel]["fdr_q"] is None:
            gaps["UNTESTABLE_" + channel.upper() + "_MONITOR"] += 1
    extra = dict(
        research,
        score_monitor=monitor,
        coefficient_priors=priors,
        diagnostic_status=dict(
            available_at=at,
            agent3=research["version"],
            gaps=dict(gaps),
            monitor_ref=pin(monitor),
            priors_ref=pin(priors),
            published=False,
        ),
    )
    del extra["version"]
    return decode(canonical(dict(extra, version=pin(extra))))
