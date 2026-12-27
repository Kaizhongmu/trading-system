"""Skill3 financial arithmetic, comparable groups and reweight-only previews."""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from fractions import Fraction
from math import ceil
import re

from ..core import ET, check, instant
from ..research_scores import rule40
from .book import WEIGHTS, ticker
from .source_rules import publisher, subjects
from .research_evidence import ERRORS, number, ref, text

_BANDS = (
    "counterevidence",
    "early_signal",
    "independent_validation",
    "repeat_commercial",
    "multiple_customers_and_advantage",
)
_FIELDS = (
    "conclusion",
    "product_route",
    "barriers",
    "incumbent_comparison",
    "native_comparison",
    "failure_conditions",
    "guidance",
    "valuation",
    "analyst",
    "holdings_13f",
    "bull_case",
    "bear_case",
    "insiders",
    "risks",
)
_AMOUNTS = (
    "revenue",
    "prior_revenue",
    "operating_income",
    "gross_profit",
    "cash_from_operations",
    "capex",
    "cash",
    "debt",
    "sbc",
)
_VALUATION = ("ps", "pe", "peg")


def multiple_bases(item):
    """Compare only explicit periods. Growth horizons describe PEG alone."""
    basis = item.get("valuation_basis")
    if not item.get("as_of") or not basis:
        return {}
    match = re.fullmatch(
        r"(TTM|LTM|NTM|FY[1-9][0-9]{3})(?: / EPS growth (?:forward |trailing )?[1-9][0-9]?Y)?", basis
    )
    if not match:
        return {}
    periods = {"ps": match[1], "pe": match[1]}
    if basis != match[1]:
        periods["peg"] = basis
    return periods


def _amount(value):
    if value is None:
        return None
    check(
        type(value) in (str, int, float) and re.fullmatch(r"-?[0-9]{1,18}(?:\.[0-9]{1,12})?", str(value)),
        "FISCAL_AMOUNT",
    )
    return Fraction(str(value))


def fiscal_rates(revenue, income, previous):
    """Rates for one period (or totals for equal length windows), never mean quarterly ratios."""
    growth = 100 * (revenue / previous - 1) if previous and previous > 0 and revenue is not None else None
    margin = 100 * income / revenue if revenue and revenue > 0 and income is not None else None
    return growth, margin


def _quarters(job, evidence):
    """Never add YTD values or mix units. All periods at a common disclosure cutoff."""
    rows = job.get("quarters", [])
    check(type(rows) is list and len(rows) <= 4, "QUARTERS")
    if not rows:
        return [], {}, None
    latest, scale, output, totals = None, set(), [], defaultdict(list)
    cutoff = instant(job["available_at"])
    for raw in rows:
        fiscal, unit, stamp = raw["quarter"], raw["unit"], instant(raw["disclosed_at"])
        check(
            re.fullmatch("[0-9]{4}Q[1-4]", fiscal)
            and text(unit)
            and raw["basis"] == "quarter"
            and raw["source_ref"] in job["article_refs"]
            and raw["source_ref"] in evidence
            and date.fromisoformat(raw["period_end"]) <= stamp.astimezone(ET).date()
            and stamp <= instant(evidence[raw["source_ref"]]["available_at"]) <= cutoff,
            "QUARTER_CLOCK",
        )
        proof = raw.get("financial_clock")
        if proof is not None:
            document = evidence[raw["source_ref"]]
            check(
                job.get("financial_receipt")
                and job.get("financial_version")
                and raw.get("financial_origin")
                and document.get("credibility") == "official"
                and job["symbol"] in document.get("symbols", [])
                and proof["published_at"] == document["published_at"]
                and proof["original_at"] == document["available_at"]
                and instant(proof["accepted_at"]) <= instant(proof["published_at"]) <= stamp
                and instant(proof["accepted_at"]) <= instant(proof["received_at"])
                and max(instant(proof["original_at"]), instant(proof["received_at"]))
                == instant(proof["basis_at"])
                <= cutoff,
                "QUARTER_CLOCK",
            )
        period = int(fiscal[:4]) * 4 + int(fiscal[-1])
        check(
            latest is None or (period == latest + 1 and output[-1]["period_end"] < raw["period_end"]),
            "NONCONTIGUOUS_FISCAL",
        )
        latest = period
        scale.add(unit)
        v = {k: _amount(raw.get(k)) for k in _AMOUNTS}
        revenue, prior = v["revenue"], v["prior_revenue"]
        growth, margin = fiscal_rates(revenue, v["operating_income"], prior)
        for k, val in v.items():
            if val is not None:
                totals[k].append(str(raw[k]))

        def ratio(k):
            if revenue and revenue > 0 and v[k] is not None:
                return float(100 * v[k] / revenue)

        fc, cap = v["cash_from_operations"], v["capex"]
        check(cap is None or cap >= 0, "CAPEX_OUTFLOW_POSITIVE")
        output.append(
            dict(
                quarter=fiscal,
                unit=unit,
                period_end=raw["period_end"],
                disclosed_at=raw["disclosed_at"],
                **(
                    dict(
                        financial_origin=raw["financial_origin"],
                        financial_clock=proof,
                        cash_from_operations=raw.get("cash_from_operations"),
                        capex=raw.get("capex"),
                        prior_revenue=raw.get("prior_revenue"),
                    )
                    if proof
                    else {}
                ),
                source_ref=raw["source_ref"],
                revenue=raw.get("revenue"),
                operating_income=raw.get("operating_income"),
                growth_pct=float(growth) if growth is not None else None,
                gross_margin_pct=ratio("gross_profit"),
                operating_margin_pct=float(margin) if margin is not None else None,
                free_cash_flow=float(fc - cap) if fc is not None and cap is not None else None,
                cash=raw.get("cash"),
                debt=raw.get("debt"),
                sbc_pct=ratio("sbc"),
            )
        )
    check(len(scale) == 1, "FISCAL_SCALE")
    metrics = {}

    def total(k):
        return sum(map(Fraction, totals[k])) if len(totals[k]) == 4 else None

    revenue = total("revenue")
    if revenue and revenue > 0:
        growth, margin = fiscal_rates(revenue, total("operating_income"), total("prior_revenue"))
        if growth is not None:
            metrics["growth"] = growth
        if margin is not None:
            metrics["profitability"] = margin
    if len(metrics) == 2:
        raw_score, band = rule40(totals)
        metrics["rule40"] = raw_score
        return output, metrics, band
    return output, metrics, None


def _profile(job, evidence):
    """Each qualitative statement carries attribution, source, date and field."""
    fields = defaultdict(list)
    for claim in job.get("claims", []):
        field, key = claim["field"], claim["source_ref"]
        check(
            field in _FIELDS
            and key in job["article_refs"]
            and text(claim["text"])
            and claim["kind"] in ("fact", "issuer", "third_party"),
            "COMPANY_CLAIM",
        )
        source = evidence[key]
        observed = source["published_at"]
        row = dict(kind=claim["kind"], text=claim["text"], source_ref=key, source_date=observed)
        if field == "holdings_13f":
            q = date.fromisoformat(claim["quarter_end"])
            check(q <= instant(observed).astimezone(ET).date(), "FUTURE_HOLDING")
            row.update(quarter_end=q.isoformat(), note="13F 为季末快照，披露通常滞后约 45 天，无法推定成交时点。")
        if field == "insiders":
            check(claim["plan"] in ("10b5-1", "outside_plan", "unknown"), "INSIDER_PLAN")
            row["plan"] = claim["plan"]
        if field in ("bull_case", "bear_case", "risks"):
            n = claim["impact_rank"]
            check(
                type(n) is int and 1 <= n <= 3 and all(c["impact_rank"] != n for c in fields[field]),
                "IMPACT_RANK",
            )
            row["impact_rank"] = n
        if field in ("analyst", "valuation"):
            day = claim.get("as_of")
            if day is not None:
                published = instant(source.get("updated_at") or observed).astimezone(ET).date()
                on = date.fromisoformat(day)
                check(on.isoformat() == day and on <= published, "CLAIM_DATE")
                row["as_of"] = day
            if source.get("updated_at"):
                row["source_updated_at"] = source["updated_at"]
        if field == "analyst":
            dist = claim["distribution"]
            check(
                type(dist) is dict
                and all(text(k) and type(x) is int and 0 <= x <= 10**9 for k, x in dist.items())
                and len({k.strip().casefold() for k in dist}) == len(dist),
                "ANALYST",
            )
            count = sum(dist.values())
            average = claim.get("average_target")
            unit = claim.get("unit")
            if average is not None:
                number(average, 0, 1e12)
                check(unit is None or text(unit), "TARGET_UNIT")
            # One rating is an observation, not a distribution or a consensus.
            # A separately reported aggregate can stand without rating counts.
            if count == 1:
                row["single_rating"] = next(k for k in dist if dist[k])
            row.update(
                distribution=dist if count > 1 else {}, average_target=average if count != 1 else None
            )
            if unit and row["average_target"] is not None:
                row["unit"] = unit
        if field == "valuation":
            basis = claim.get("valuation_basis")
            if basis is not None:
                check(text(basis), "VALUATION_BASIS")
                row["valuation_basis"] = basis
            row.update(
                {k: None if claim.get(k) is None else number(claim[k], -1e12, 1e12) for k in _VALUATION}
            )
            row["comparable_basis"] = multiple_bases(row)
        if field == "guidance":
            expected = _amount(claim.get("expected"))
            actual = _amount(claim.get("actual"))
            estimated = claim["estimate_ref"]
            check(
                estimated in job["article_refs"]
                and text(claim["unit"])
                and instant(evidence[estimated]["reviewed_at"]) < instant(observed),
                "GUIDANCE_CLOCK",
            )
            row.update(
                expected=claim.get("expected"),
                actual=claim.get("actual"),
                unit=claim["unit"],
                estimate_ref=estimated,
                deviation=float(actual - expected)
                if actual is not None and expected is not None
                else None,
            )
        fields[field].append(row)
    for key in ("bull_case", "bear_case", "risks"):
        fields[key].sort(key=lambda item: item["impact_rank"])
    gaps = [
        k
        for k in _FIELDS
        if not fields[k] or (k in ("bull_case", "bear_case", "risks") and len(fields[k]) < 3)
    ]
    for section, keys in (("analyst", ("distribution", "average_target")), ("valuation", _VALUATION)):
        for k in keys:
            if fields[section] and not any(v[k] is not None and v[k] != {} for v in fields[section]):
                gaps.append(section + "." + k)
    return dict(fields), gaps


def _qualitative(job, evidence):
    scores, reasons = dict.fromkeys(WEIGHTS), {}
    for key in ("barrier", "maturity", "demand_fit"):
        item = job.get("basis", {}).get(key)
        if item is None:
            continue
        refs = item["article_refs"]
        check(
            type(refs) is list
            and refs
            and set(refs) <= set(job["article_refs"])
            and item["stage"] in _BANDS
            and text(item["reason"]),
            "RATING_SOURCE",
        )
        band = _BANDS.index(item["stage"]) + 1
        if band >= 3:
            check(
                any(
                    publisher(evidence[k]["publisher"]) != publisher(job["name"])
                    and (not job["symbol"] or job["symbol"] in evidence[k].get("symbols", []))
                    and evidence[k]["credibility"] in ("media", "official")
                    for k in refs
                ),
                "INDEPENDENT_BASIS",
            )
        if band >= 4:
            check(len({evidence[k]["body_sha256"] for k in refs}) >= 2, "REPEAT_BASIS")
        if band == 5:
            check(
                len(set(item["customers"])) >= 2
                and all(map(text, item["customers"]))
                and text(item["advantage"]),
                "MULTIPLE_CUSTOMERS",
            )
        scores[key] = band
        reasons[key] = dict(stage=item["stage"], reason=item["reason"], article_refs=refs)
    return scores, reasons


def _listing(job, at, selected):
    """Market-access facts expire independently of the research cycle."""
    symbol, status = ticker(job["symbol"]), job["status"]
    if status == "unlisted":
        status = "delisted"
    check(
        status in ("active", "halted", "delisted", "expired")
        and job["status_ref"] in job["article_refs"],
        "LISTING_STATUS",
    )
    start = job.get("start", False)
    check(type(start) is bool, "MEMBERSHIP")
    if start:
        check(
            job["related_to"] in selected
            and symbol != job["related_to"]
            and job["link"]
            in ("supply_chain", "customer", "competitor", "regulation", "technology_bottleneck")
            and text(job["transmission"]),
            "TRANSMISSION",
        )
    until = job.get("valid_until")
    if status == "active":
        check(
            job["exchange"] in ("NYSE", "Nasdaq")
            and job["instrument"] in ("common", "ADR")
            and (job["instrument"] != "ADR" or job["liquidity_ref"] in job["article_refs"])
            and until,
            "LISTING",
        )
    if until and instant(until) <= instant(at):
        status = "expired"
    return dict(
        status=status,
        start=start,
        valid_until=until,
        status_at=job["reviewed_at"],
        status_ref=job["status_ref"],
        status_version=job["ref"],
        **(
            dict(status_declared_at=job["statement_at"])
            if job.get("statement_at") and job["statement_at"] != job["reviewed_at"]
            else {}
        ),
    )


def listing_clock(job, timeline):
    # Arrival and review govern when a claim is admissible, not which fact
    # it describes. Publication/edition and statement clocks resolve order.
    source = job.get("status_ref")
    item = timeline.get(source, {}) if isinstance(source, str) else {}
    declared = instant(job["statement_at"])
    publication = item.get("updated_at") or item.get("published_at")
    if not publication and not job["current"]:
        publication = job.get("retired_origin")
    return (instant(publication) if publication else declared, declared)


def listing_states(settings, jobs, at, errors, timeline):
    """RT07. Refresh trading status on every observation, including between scores."""
    selected = {settings["symbol"], *settings["peers"]}
    states, times = {}, {}
    for job in sorted(
        [*jobs["company"], *jobs["listing"], *jobs.get("retired_stops", ())],
        key=lambda item: (*listing_clock(item, timeline), item["ref"]),
    ):
        if job.get("symbol") is None:
            continue
        try:
            symbol = ticker(job["symbol"])
        except ERRORS:
            errors["LISTING_SYMBOL"] += 1
            continue
        old = states.get(symbol)
        prior_time = times.get(symbol)
        times[symbol] = listing_clock(job, timeline)
        try:
            state = _listing(job, at, selected)
            if not job["current"]:
                state["awaiting_resumption"] = True
            if old and (
                prior_time == times[symbol] or instant(old["status_at"]) == instant(state["status_at"])
            ):
                check(
                    all(old[k] == state[k] for k in ("status", "valid_until", "start")),
                    "LISTING_CONFLICT",
                )
            # A standalone listing receipt only updates trading status. It
            # cannot promote a monitored external company into the core list.
            if old and job["kind"] == "listing":
                state["start"] = old["start"]
            states[symbol] = state
        except ERRORS:
            errors["LISTING_INVALID"] += 1
            states[symbol] = dict(
                status="invalid",
                start=False,
                valid_until=None,
                status_at=job["reviewed_at"],
                status_ref=None,
                status_version=job["ref"],
            )
    return states


def _company(job, evidence, at, selected, *, assess=True):
    subjects(job, evidence)
    name, cat, status = job["name"], job["category"], job["status"]
    check(text(name) and text(cat), "COMPANY_STATUS")
    start = job.get("start", False)
    if job.get("symbol") is None:
        check(not start and status == "unlisted" and job["exchange"] == "unlisted", "BENCHMARK")
        symbol = None
    else:
        symbol = job["symbol"]
        status = _listing(job, at, selected)["status"]
    claims, gaps = _profile(job, evidence)
    scores, reasons = _qualitative(job, evidence) if assess else (dict.fromkeys(WEIGHTS), {})
    try:
        quarters, metrics, band = _quarters(job, evidence)
    except ERRORS:
        quarters, metrics, band = [], {}, None
        gaps.append("fiscal_evidence_invalid")
    scores["rule40"] = band if assess else None
    if band is not None and assess:
        reasons["rule40"] = dict(method="TTM 营收同比增速 + TTM 经营利润率", pct=float(metrics["rule40"]))
    if len(quarters) < 4:
        gaps.append("quarters")
    for q in quarters:
        gaps.extend(f"{q['quarter']}.{k}" for k, v in q.items() if v is None)
    rules = []
    for item in job.get("invalidations", []):
        check(
            text(item["metric"])
            and text(item["unit"])
            and text(item["condition"])
            and item["op"] in ("lt", "le", "gt", "ge", "eq")
            and type(item["horizon"]) is int
            and item["horizon"] in (1, 2)
            and item["source_ref"] in job["article_refs"],
            "INVALIDATION_RULE",
        )
        rules.append(
            dict(
                metric=item["metric"],
                unit=item["unit"],
                op=item["op"],
                condition=item["condition"],
                horizon=item["horizon"],
                threshold=number(item["threshold"], -1e18, 1e18),
                source_ref=item["source_ref"],
            )
        )
    if not rules:
        gaps.append("invalidations")
    detail = dict(
        name=name,
        exchange=job["exchange"],
        instrument=job.get("instrument"),
        claims=claims,
        quarters=quarters,
        **(
            dict(financial_receipt=job["financial_receipt"], financial_version=job["financial_version"])
            if any("financial_clock" in q for q in quarters)
            else {}
        ),
        invalidations=rules,
        valid_until=job.get("valid_until"),
        article_refs=job["article_refs"],
        transmission=job.get("transmission") if start else None,
        financials={k: float(v) for k, v in metrics.items()},
    )
    return dict(
        symbol=symbol,
        category=cat,
        status=status,
        start=start,
        scores=scores,
        reasons=reasons,
        detail=detail,
        gaps=gaps,
        as_of=job["reviewed_at"],
        source_version=job["ref"],
        _metrics=metrics,
    )


def _blank(symbol, category):
    return dict(
        symbol=symbol,
        category=category,
        status="unverified",
        start=False,
        scores=dict.fromkeys(WEIGHTS),
        reasons={},
        detail={},
        gaps=["company_evidence"],
        as_of=None,
        source_version=None,
        _metrics={},
    )


def _scorable(row):
    return any(v is not None for v in row["scores"].values()) or any(
        row["_metrics"].get(k) is not None for k in ("growth", "profitability")
    )


def _peer_scores(rows, pins, at, states, latest):
    """Q09. Lock each comparable set only when its first estimate is possible."""
    by_group = defaultdict(list)
    sources = {r["source_version"]: r for r in rows}
    active = set()
    for row in rows:
        symbol = row["symbol"]
        state = states.get(symbol, {})
        if symbol and state.get("status") == "active" and row["category"] == latest[symbol]["category"]:
            active.add(symbol)
            if not state.get("start"):
                by_group[row["category"]].append(row)
    for row in rows:
        symbol = row["symbol"]
        if not symbol or not _scorable(row):
            continue
        pin = pins[symbol]
        row["first_scored_at"] = row["score_at"] = pin["at"]
        for metric in ("growth", "profitability"):
            x = row["_metrics"].get(metric)
            if x is None:
                continue
            group = pin.get(metric)
            if group is None:
                if symbol not in active:
                    continue
                peers = sorted(
                    r["source_version"]
                    for r in by_group[row["category"]]
                    if r["symbol"] != symbol and metric in r["_metrics"]
                )
                if len(peers) < 5:
                    continue
                group = pin[metric] = dict(at=at, peers=peers)
            refs = group["peers"]
            # A withdrawn source invalidates its comparisons. Never silently
            # replace that peer or re-bin an already scored stock after a halt.
            if not all(k in sources and metric in sources[k]["_metrics"] for k in refs):
                continue
            values = [sources[k]["_metrics"][metric] for k in refs]
            rank = 1 + sum(y < x for y in values) + Fraction(sum(y == x for y in values), 2)
            row["scores"][metric] = ceil(5 * rank / (len(values) + 1))
            row["reasons"][metric] = dict(
                pct=float(x),
                peers=len(values),
                mean_rank=float(rank),
                method="同主分类五分位",
                peer_refs=refs,
            )
            row["score_at"] = max(row["score_at"], group["at"], key=instant)
    for row in rows:
        row["score_version"] = (
            ref([row["source_version"], row["scores"], row["reasons"]]) if _scorable(row) else None
        )
        row.pop("_metrics")


def reweight(companies, weights):
    """Preview only. No analyst re-score and no mutation of the source snapshot."""
    check(
        type(weights) is dict
        and weights.keys() == WEIGHTS.keys()
        and all(type(w) in (int, float) and 0 <= w <= 100 for w in weights.values())
        and sum(Fraction(str(w)) for w in weights.values()) == 100,
        "WEIGHTS",
    )
    out, order = [], {}
    for base in companies:
        scores = base["scores"]
        check(
            scores.keys() == weights.keys()
            and all(value is None or type(value) is int and 1 <= value <= 5 for value in scores.values()),
            "SCORE_RANGE",
        )
        missing = sorted(k for k, v in scores.items() if v is None)
        mass = sum((Fraction(str(weights[k])) / 100 for k in missing), Fraction())
        contributions = {
            k: (Fraction(str(weights[k])) * v / 100 if v is not None else None) for k, v in scores.items()
        }
        subtotal = sum(x for x in contributions.values() if x is not None)
        interval = (
            dict(lower=float(subtotal + mass), upper=float(subtotal + 5 * mass)) if missing else None
        )
        row = dict(
            base,
            weights=weights.copy(),
            contributions={k: float(v) if v is not None else None for k, v in contributions.items()},
            covered_weight=float(1 - mass),
            missing_fields=missing,
            provisional_interval=interval,
            total=None if missing else float(subtotal),
            rank=None,
        )
        if not missing and row["status"] == "active" and not row["start"]:
            order[row["symbol"]] = (-subtotal, -scores["barrier"], -scores["demand_fit"])
        out.append(row)
    keys = sorted(order.values())
    for row in out:
        if row["symbol"] in order:
            row["rank"] = 1 + keys.index(order[row["symbol"]])
    return sorted(out, key=lambda r: (r["start"], r["rank"] or len(out) + 1, r["symbol"] or ""))


def company_analysis(settings, jobs, evidence, at, errors, *, states, pins):
    selected = {settings["symbol"], *settings["peers"]}
    category = settings["category"]
    latest, by_version = {}, {}

    def identity(key):
        return key if isinstance(key, str) else "@" + ref(list(key))

    for job in jobs:
        try:
            symbol = job.get("symbol")
            if symbol not in selected and (not category or job["category"] != category):
                continue
            key = symbol or ("benchmark", job["name"])
            # Reviews set the admissible time. A late review of an earlier
            # disclosure cannot replace the more recent company profile.
            if key not in latest or instant(job["statement_at"]) >= instant(latest[key]["statement_at"]):
                latest[key] = job
            by_version[job["ref"]] = job
        except ERRORS:
            errors["COMPANY_SCOPE"] += 1

    # A previous empty preview cannot score a company. Admit each first
    # reviewed profile once; newer editions can update facts, never its score.
    scored = {}
    for key, job in latest.items():
        tag = identity(key)
        pin = pins.get(tag)
        original = by_version.get(pin["source"]) if pin else job
        if original is None:
            continue
        try:
            read_at = pin["at"] if pin else at
            check(instant(original["reviewed_at"]) <= instant(read_at) <= instant(at), "SCORE_CLOCK")
            profile = _company(original, evidence, read_at, selected)
            # Recover status-only profiles pinned by the previous release.
            if pin and not _scorable(profile):
                del pins[tag]
                pin = None
                if job is not original:
                    profile = _company(job, evidence, at, selected)
            scored[key] = profile
            if not pin and _scorable(profile):
                pins[tag] = dict(source=job["ref"], at=at)
        except ERRORS:
            errors["COMPANY_INVALID"] += 1
    _peer_scores(list(scored.values()), pins, at, states, latest)
    rows = []
    for key, job in latest.items():
        old = scored.get(key)
        if old is not None and old["source_version"] == job["ref"]:
            row = old
        else:
            pin = pins.get(identity(key))
            if old is None and (not pin or pin["source"] == job["ref"]):
                continue
            try:
                row = _company(job, evidence, at, selected, assess=False)
            except ERRORS:
                errors["COMPANY_INVALID"] += 1
                continue
            row.pop("_metrics")
            if old and old["category"] == row["category"]:
                for field in ("scores", "reasons", "score_version", "score_at", "first_scored_at"):
                    if field in old:
                        row[field] = old[field]
            else:
                row["score_version"] = None
        row["score_source"] = old["source_version"] if old and row["score_version"] else None
        rows.append(row)
    for symbol in sorted(selected - {r["symbol"] for r in rows}):
        blank = _blank(symbol, category)
        blank.pop("_metrics")
        blank.update(score_source=None, score_version=None)
        rows.append(blank)
    for row in rows:
        if row["symbol"] in states:
            row.update(states[row["symbol"]])
            row["detail"]["valid_until"] = row["valid_until"]
    return reweight(rows, settings["weights"])
