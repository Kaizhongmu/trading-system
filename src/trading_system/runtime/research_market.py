"""Agent 3 market facts, separate hypotheses, matured analogues and alerts."""
from __future__ import annotations

from datetime import date
from fractions import Fraction
from math import fsum
from operator import eq, ge, gt, le, lt
from statistics import mean, stdev

from ..candles import _atr, _patterns, _shape
from ..core import ET, check, instant
from ..observations import historical_match, log_bps, ma_distance, range_position, volume_ratio
from .daily_data import safe_fields, same_session_volumes
from .integrity import adjustment_kind, missing_adjustment_version, price_scope, raw_action, scope_ok
from .source_rules import subjects
from .outcomes import _adjusted, _residual_fit
from .research_evidence import ERRORS, number, ref, text

_COMPARE = {"le": le, "lt": lt, "gt": gt, "ge": ge, "eq": eq}
_MATCH = ("volume_ratio", "return_bps", "gap_bps")
_MECHANISMS = (
    "short_covering",
    "chasing",
    "options_hedging",
    "index_rebalance",
    "accumulation",
    "sentiment",
    "other",
)


def _pattern(rows, by_day=None):
    # Only consecutive daily bars. Never replace a missing day with an older one.
    # In the read-only two-day view _rows has already checked every OHLC value.
    # A flat last body has no history-dependent flags in this textual summary.
    if by_day is not None and rows[-1]["open"] == rows[-1]["close"]:
        return "无振幅" if rows[-1]["high"] == rows[-1]["low"] else "十字星"
    shapes = []
    for row in rows:
        if row is None:
            shapes = []
        else:
            if by_day is None:
                shapes.append(_shape(row))
            else:
                key = row["day"]
                if key not in by_day:
                    by_day[key] = _shape(row)
                shapes.append(by_day[key])
    last = shapes[-1]
    if not last.width:
        return "无振幅"
    if not last.body:
        return "十字星"
    flags, terms = _patterns(shapes, _atr(shapes), Fraction(3, 10))
    names = (
        "doji_body_ratio",
        "long_legged_doji",
        "spinning_top",
        "marubozu",
        "long_body",
        "harami",
        "three_white_soldiers",
        "three_black_crows",
    )
    return "、".join(
        ["阳线" if last.move > 0 else "阴线", *(k for k in names if flags.get(k)), *sorted(terms)]
    )


def _rows(symbol, days, dates, panel, end, errors):
    out = []
    for day in days:
        raw = panel.get(day, {}).get(symbol)
        usable = None
        if raw is not None:
            try:
                stamp = instant(raw["available_at"])
                if stamp <= end:
                    # RT06. Filter every optional receipt family before checking
                    # values or hashing the rolling sequence of source rows.
                    check(scope_ok(raw, symbol, day), "BAR_IDENTITY")
                    raw = dict(safe_fields(raw, end), symbol=symbol, day=day)
                    raw.pop(
                        "pre_versions", None
                    )  # S12 alternatives never change an archived OHLC observation.
                    check(
                        instant(dates[day]["close_at"]) <= stamp
                        and text(raw["source"])
                        and not raw.get("halted")
                        and not raw.get("is_gap"),
                        "BAR_CLOCK",
                    )
                    range_position(raw["open"], raw["low"], raw["high"])
                    range_position(raw["close"], raw["low"], raw["high"])
                    number(raw["volume"], 0, 1e20)
                    if raw.get("post_bps") is not None:
                        number(raw["post_bps"], -1e8, 1e8)
                    usable = raw
            except ERRORS:
                errors["OBSERVATION_INVALID"] += 1
        out.append(usable)
    return out


def _comparable(rows, i, count):
    """Keep original dates. Never join two vendors or two adjustment editions."""
    if missing_adjustment_version(rows[i]):
        return [None] * min(i, count) + [rows[i]]
    identity = price_scope(rows[i])
    values = [v if v and price_scope(v) == identity else None for v in rows[max(0, i - count) : i + 1]]
    cut = max((j + 1 for j, v in enumerate(values) if raw_action(v)), default=0)
    if cut:
        n = min(cut, len(values) - 1)
        values[:n] = [None] * n
    return values


def _history_volume(i, rows, days, dates):
    recent = days[max(0, i - 20) : i]
    values = [v["volume"] if v else None for v in _comparable(rows, i, 20)[:-1]]
    return same_session_volumes(recent, values, days[i], dates)


def _fields_at(result, i, rows, policy):
    """Use the latest receipt of each statistic, not the time of its final bar."""
    stock = rows[i]

    def latest(back):
        values = _comparable(rows, i, back)
        return max((v["available_at"] for v in values if v), key=instant)

    ready = {
        k: stock["available_at"] for k in ("open_position", "close_position") if result[k] is not None
    }
    closes = latest(1)
    for k in ("return_bps", "gap_bps"):
        if result[k] is not None:
            ready[k] = closes
    if result["volume_ratio"] is not None:
        ready["volume_ratio"] = latest(20)
    if result["ma_distance_sigma"] is not None:
        ready["ma_distance_sigma"] = latest(max(19, policy.sigma_days))
    if result["after_hours_bps"] is not None:
        ready["after_hours_bps"] = max(stock["available_at"], result["post_at"], key=instant)
    # The pattern code discards the prefix before the most recent gap.
    suffix = []
    for bar in reversed(_comparable(rows, i, 20)):
        if not bar:
            break
        suffix.append(bar["available_at"])
    ready["pattern_text"] = max(suffix, key=instant)
    return ready


def _known(row, metric):
    return row.get("field_at", {}).get(
        metric, row["post_at"] if metric == "after_hours_bps" else row["available_at"]
    )


def _observe(i, rows, days, dates, policy, detailed=False, *, inputs=None, shapes=None):
    r = rows[i]
    if not r:
        return None
    day = days[i]
    recent = _history_volume(i, rows, days, dates)
    pair = _comparable(rows, i, 1)
    prev = pair[0]["close"] if i and pair[0] else None
    result = dict(
        day=day,
        return_bps=log_bps(prev, r["close"]) if prev else None,
        gap_bps=log_bps(prev, r["open"]) if prev else None,
        volume_ratio=volume_ratio(r["volume"], recent),
    )
    if detailed:
        sample = _comparable(rows, i, policy.sigma_days)
        sigma = None
        if len(sample) == policy.sigma_days + 1 and all(sample):
            sigma = stdev(log_bps(a["close"], b["close"]) for a, b in zip(sample, sample[1:])) / 10000
        closes = [b["close"] if b else None for b in _comparable(rows, i, 19)]
        adjusted = bool(i and rows[i - 1] and _adjusted(rows[i - 1], r))
        post_at = r.get("post_at", r["available_at"])
        after = r.get("post_bps") if instant(post_at) > instant(dates[day]["close_at"]) else None
        result.update(
            available_at=r["available_at"],
            source=r["source"],
            open_position=range_position(r["open"], r["low"], r["high"]),
            close_position=range_position(r["close"], r["low"], r["high"]),
            after_hours_bps=after,
            ma_distance_sigma=ma_distance(closes, sigma),
            pattern_text=_pattern(_comparable(rows, i, 20), shapes),
            basis="adjusted" if adjusted else "unverified",
            snapshot_ref=ref(rows[max(0, i - max(policy.sigma_days, 20)) : i + 1]),
        )
        if after is not None:
            result["post_at"] = post_at
        fields = _fields_at(result, i, rows, policy)
        # Retain the existing edition for observations with an unchanged receipt clock.
        if any(instant(ts) != instant(_known(result, k)) for k, ts in fields.items()):
            result["field_at"] = fields
        if inputs is not None:
            history = days[max(0, i - 20) : i]
            count = sum(x is not None for x in recent)
            average = fsum(recent) / 20 if count == 20 else None
            inputs.update(
                snapshot_ref=result["snapshot_ref"],
                field_at=fields,
                session=dates[day]["session_type"],
                source=r["source"],
                available_at=r["available_at"],
                adjustment=adjustment_kind(r),
                edition=None if missing_adjustment_version(r) else r.get("adjustment_version"),
                edition_missing=missing_adjustment_version(r),
                action_days=[
                    d
                    for d, v in zip(
                        days[max(0, i - max(20, policy.sigma_days)) : i + 1],
                        rows[max(0, i - max(20, policy.sigma_days)) : i + 1],
                    )
                    if raw_action(v) and price_scope(v) == price_scope(r)
                ],
                previous_close=prev,
                previous_day=days[i - 1] if prev else None,
                **{k: r[k] for k in ("open", "high", "low", "close", "volume")},
                volume_count=count,
                volume_mean=average,
                volume_window=history,
                other_session_days=[
                    d for d in history if dates[d]["session_type"] != dates[day]["session_type"]
                ],
                different_basis=[
                    d
                    for d, v in zip(
                        days[max(0, i - max(20, policy.sigma_days)) : i],
                        rows[max(0, i - max(20, policy.sigma_days)) : i],
                    )
                    if v and price_scope(v) != price_scope(r)
                ],
                close_count=sum(x is not None for x in closes),
                ma20=fsum(closes) / 20 if len(closes) == 20 and None not in closes else None,
                sigma_days=policy.sigma_days,
                sigma=sigma,
                sigma_observations=sum(bool(a and b) for a, b in zip(sample, sample[1:])),
                previous_at=pair[0]["available_at"] if prev else None,
                post_at=result.get("post_at"),
            )
            if after is not None and r.get("post_input"):
                inputs["post"] = r["post_input"]
            if r.get("post_gap"):
                inputs["post_gap"] = r["post_gap"]
        result["missing_fields"] = sorted(k for k, v in result.items() if v is None)
    return result


def observation_inputs(feed, analysis):
    """Open only the exact two-day observation snapshots used at the research cutoff."""
    from collections import Counter
    from .clock import calendar
    from .research_policy import ResearchPolicy

    targets = {
        group["symbol"]: group["days"]
        for group in analysis.get("observations", [])
        if any(r.get("snapshot_ref") for r in group["days"])
    }
    if not targets:
        return {}
    cutoff, target = analysis["at"], analysis["target"]
    policy = ResearchPolicy(sigma_days=analysis["policy"]["sigma_days"])
    at = instant(cutoff)
    dates = {
        row["session_date"]: row
        for row in calendar(target, target)
        if row["session_date"] <= target and row["close_at"] and instant(row["close_at"]) <= at
    }
    days = list(dates)[-(max(policy.sigma_days, 20) + 2) :]
    if not days:
        return {}
    from .after_hours import for_research

    panel = for_research(feed, feed.panel(None, cutoff, target, only=targets, since=days[0]), cutoff)
    evidence = {}
    for symbol, pair in targets.items():
        source = _rows(symbol, days, dates, panel, at, Counter())
        # Two overlapping windows share the exact same, already validated rows.
        # Keep shapes only for this symbol and cutoff. Each window still rebuilds
        # its own consecutive history, true ranges and threshold comparisons.
        shapes = {}
        entries = {}
        for row in pair:
            day = row["day"]
            if not row.get("snapshot_ref") or day not in days:
                continue
            details = {}
            rebuilt = _observe(
                days.index(day), source, days, dates, policy, detailed=True, inputs=details, shapes=shapes
            )
            if rebuilt != row and any(v and "pre_observed_at" in v for v in source):
                # An older daily join only carried the premarket receipt time.
                # Compare the complete old projection before attaching any values.
                old = [
                    {k: v for k, v in x.items() if k != "pre_observed_at"} if x else None for x in source
                ]
                details = {}
                rebuilt = _observe(
                    days.index(day), old, days, dates, policy, detailed=True, inputs=details
                )
            if rebuilt == row:
                entries[day] = details
        if entries:
            evidence[symbol] = entries
    return evidence


def closing_observations(feed, symbol, day, cutoff, current, previous, policy, *, issued):
    """Post-close facts only. Use first prints in the settlement series, including its exact pair."""
    from collections import Counter
    from .clock import calendar

    end = instant(cutoff)
    dates = {
        row["session_date"]: row
        for row in calendar(day, day)
        if row["session_date"] <= day and row["close_at"] and instant(row["close_at"]) <= end
    }
    days = list(dates)[-(max(20, policy.sigma_days) + 2) :]
    if not days or days[-1] != day or not current:
        return None
    scope = price_scope(current)
    bars = [feed.price(symbol, d, cutoff, scope=scope) for d in days[:-2]]
    if len(days) > 1:
        bars.append(previous if previous and price_scope(previous) == scope else None)
    bars.append(current)
    panel = {d: {symbol: bar} for d, bar in zip(days, bars) if bar}
    source = _rows(symbol, days, dates, panel, end, Counter())
    if not source[-1]:
        return None
    pair, inputs = [], {}
    for i in range(max(0, len(days) - 2), len(days)):
        evidence = {}
        row = _observe(i, source, days, dates, policy, detailed=True, inputs=evidence)
        if row:
            inputs[days[i]] = evidence
        pair.append(row or dict(day=days[i], missing_fields=["bar"]))
    return dict(
        symbol=symbol,
        day=day,
        at=cutoff,
        days=pair,
        inputs=inputs,
        inferences=_structure(pair, policy) if issued else [],
    )


def _changes(bars):
    out = [None] if bars else []
    for left, right in zip(bars, bars[1:]):
        out.append(
            log_bps(left["close"], right["close"]) if left and right and _adjusted(left, right) else None
        )
    return out


def _residual(i, symbol, peers, data, settings, policy):
    # Same pure shrinkage estimator as the delayed outcome writer. No access
    # to a label store, no fitting on i+1, no raw-price return as a substitute.
    if i < policy.beta_days or i + 1 >= len(data[symbol]):
        return None
    first = i - policy.beta_days + 1
    own, market, sector = (
        data[k][first : i + 2] for k in (symbol, settings["market"], settings["sector"])
    )
    if any(None in r for r in (own, market, sector)):
        return None
    valid = [data[k][first : i + 1] for k in peers if k != symbol and None not in data[k][first : i + 1]]
    if not valid:
        return None
    center = _residual_fit(list(zip(map(mean, zip(*valid)), market[:-1], sector[:-1])), (1.0, 0.0))
    if not center:
        return None
    beta = _residual_fit(list(zip(own[:-1], market[:-1], sector[:-1])), center)
    return own[-1] - beta[0] * market[-1] - beta[1] * sector[-1] if beta else None


def _matches(symbol, peers, rows, data, settings, days, dates, policy):
    rule = f"T05-06/{policy.match_days}/{policy.match_tolerance}/{policy.beta_days}"
    empty = historical_match(0, matching_rule_ref=rule)
    if not days or not rows[-1]:
        return dict(empty, reason="NO_RECENT_DAY")
    current = _observe(len(days) - 1, rows, days, dates, policy)
    if any(current[k] is None for k in _MATCH):
        return dict(empty, reason="INCOMPLETE_FEATURES")
    if len(days) <= 20 or None in data[symbol][-20:]:
        return dict(empty, reason="ADJUSTMENT_UNVERIFIED")
    sample = []
    for i in reversed(range(20, len(days) - 1)):
        if dates[days[i]]["session_type"] != dates[days[-1]]["session_type"]:
            continue
        past = _observe(i, rows, days, dates, policy)
        if not past or any(past[k] is None for k in _MATCH):
            continue
        result = _residual(i, symbol, peers, data, settings, policy)
        if result is not None:
            sample.append((past, result))
            if len(sample) == policy.match_days:
                break
    if len(sample) < 3:
        return dict(empty, reason="INSUFFICIENT_MATURED_RESIDUALS", eligible=len(sample))
    scales = {k: stdev(row[k] for row, _ in sample) for k in _MATCH}
    if min(scales.values()) <= 0:
        return dict(empty, reason="ZERO_FEATURE_VARIANCE", eligible=len(sample))
    selected = [
        (past["day"], y)
        for past, y in sample
        if all(abs(current[k] - past[k]) <= policy.match_tolerance * scales[k] for k in _MATCH)
    ]
    n = len(selected)
    if not n:
        return dict(empty, reason="NO_MATCH", eligible=len(sample))
    avg = mean(y for _, y in selected)
    direction = sum((y > 0) - (y < 0) for _, y in selected)
    confidence = abs(direction) / (n + policy.confidence_strength) if n >= 3 else None
    summary = ("仅弱参考，" if n < 3 else "") + f"{n} 次匹配，次日平均残差 {avg:.2f} 个基点。"
    return dict(
        historical_match(
            n,
            matching_rule_ref=rule,
            sample_set_ref=ref(selected),
            summary=summary,
            confidence=confidence,
        ),
        eligible=len(sample),
        mean_residual_bps=avg,
        matched_days=[d for d, _ in selected],
        scales=scales,
        confidence_method="绝对净方向票数 / (匹配数 + 收缩强度)",
    )


def _structure(days, policy):
    if len(days) != 2 or any(
        r.get("close_position") is None or r.get("return_bps") is None for r in days
    ):
        return []
    positive = all(d["return_bps"] > 0 and d["close_position"] >= 1 - policy.close_tail for d in days)
    negative = all(d["return_bps"] < 0 and d["close_position"] <= policy.close_tail for d in days)
    if not positive and not negative:
        return []
    direction = 1 if positive else -1
    edge = min(abs(2 * d["close_position"] - 1) for d in days)
    adjusted = all(d["basis"] == "adjusted" for d in days)
    return [
        dict(
            text=("连续收高，可能存在追涨压力。" if positive else "连续收低，可能存在抛售压力。") + "仅据日线无法确认交易者身份或动机。",
            confidence=edge * 2 / (2 + policy.confidence_strength),
            direction=direction if adjusted else None,
            available_at=max(
                (_known(d, k) for d in days for k in ("return_bps", "close_position")), key=instant
            ),
            basis="two_closes",
            evidence_refs=[r["snapshot_ref"] for r in days],
        )
    ]


def _checks(company, observations, indicators, *, withdrawn=()):
    """Use the latest observation, not the last review of any period."""
    results = []
    first_day = (
        instant(company["as_of"]).astimezone(ET).date().isoformat() if company.get("as_of") else None
    )
    for rule in company["detail"].get("invalidations", []):
        candidates = []
        if observations and observations[-1].get(rule["metric"]) is not None:
            row = observations[-1]
            unit = {
                "return_bps": "bps",
                "gap_bps": "bps",
                "after_hours_bps": "bps",
                "volume_ratio": "ratio",
                "ma_distance_sigma": "sigma",
                "open_position": "ratio",
                "close_position": "ratio",
            }.get(rule["metric"])
            observed = _known(row, rule["metric"]) if unit else None
            if (
                unit
                and unit == rule["unit"]
                and row["day"] >= first_day
                and instant(observed) >= instant(company["as_of"])
            ):
                candidates.append(
                    (row["day"], instant(observed), row[rule["metric"]], [row["snapshot_ref"]])
                )

        def matches(item):
            return (
                item["symbol"] == company["symbol"]
                and item["unit"] == rule["unit"]
                and item["metric"] == rule["metric"]
                and instant(item["reviewed_at"]) >= instant(company["as_of"])
                and item["observed_on"] >= first_day
                and item["category"] == company["category"]
                and item.get("scope", "security") == "security"
            )

        for item in indicators:
            if matches(item):
                candidates.append(
                    (
                        item["observed_on"],
                        instant(item["reviewed_at"]),
                        item["value"],
                        item["article_refs"],
                    )
                )
        state, value, refs = "unknown", None, []
        meta = {}
        retired = [x for x in withdrawn if matches(x)]
        last_retired = max((x["observed_on"] for x in retired), default=None)
        if last_retired and all(day < last_retired for day, *_ in candidates):
            meta.update(observed_on=last_retired, withdrawn=True)
            clocks = [x.get("withdrawn_at") for x in retired if x["observed_on"] == last_retired]
            if clocks and all(clocks):
                meta["withdrawn_at"] = max(clocks, key=instant)
        elif candidates:
            observed_on = max(c[0] for c in candidates)
            current = [c for c in candidates if c[0] == observed_on]
            latest = max(c[1] for c in current)
            # An earlier surviving receipt cannot settle a same-day conflict
            # until the competing evidence actually ceases to apply.
            effective = latest
            if observed_on == last_retired:
                removals = [x.get("withdrawn_at") for x in retired if x["observed_on"] == observed_on]
                effective = max([latest, *(instant(t) for t in removals if t)]) if all(removals) else None
                if effective != latest:
                    meta["source_available_at"] = latest.isoformat()
            meta.update(
                observed_on=observed_on, available_at=effective.isoformat() if effective else None
            )
            found = {c[2] for c in current}
            refs = sorted({key for c in current for key in c[3]})
            if effective is None:
                meta["withdrawn"] = True
            elif len(found) == 1:
                value = next(iter(found))
                state = "triggered" if _COMPARE[rule["op"]](value, rule["threshold"]) else "clear"
            else:
                meta["conflict"] = True
        results.append(
            dict(
                rule=rule,
                state=state,
                value=value,
                evidence_refs=refs,
                request_reassessment=state == "triggered",
                **meta,
            )
        )
    return results


def indicators(jobs, evidence, errors):
    def report_day(source, measurement):
        # The exact edition may report a newer observation. Never move the
        # original publication or a pre-event consensus to the update clock.
        stamp = source.get("updated_at") if measurement else None
        return instant(stamp or source["published_at"]).astimezone(ET).date().isoformat()

    out = []
    for job in jobs:
        try:
            subjects(job, evidence)
            check(
                all(text(job[k]) for k in ("metric", "unit", "symbol", "category"))
                and date.fromisoformat(job["observed_on"]).isoformat() == job["observed_on"]
                and all(
                    job["observed_on"]
                    <= report_day(evidence[k], job.get("purpose", "measurement") == "measurement")
                    and job["category"] in evidence[k]["domains"]
                    for k in job["article_refs"]
                ),
                "METRIC_CLOCK",
            )
            number(job["value"], -1e18, 1e18)
            out.append(job)
        except ERRORS:
            errors["INDICATOR_INVALID"] += 1
    return out


def _weak(symbol, jobs, timeline, end, errors):
    """Only explicit low-frequency innovations with independent reviewed inputs."""
    signals = {}
    for job in jobs:
        if job.get("symbol") != symbol:
            continue
        try:
            kind = job["signal_type"]
            check(
                kind in ("analyst", "short_interest", "pead")
                and instant(job["reviewed_at"]) <= end < instant(job["valid_until"]),
                "SIGNAL_WINDOW",
            )
            item = dict(
                signal_bps=number(job["signal_bps"], -1e6, 1e6),
                expected_bps=number(job["expected_bps"], -1e6, 1e6),
                confidence=number(job["confidence"], 0, 1),
                available_at=job["reviewed_at"],
                source_ref=job["ref"],
            )
            if kind == "pead":
                keys = job["prior_refs"]
                values = job["prior_eps_errors"]
                check(
                    type(keys) is list
                    and type(values) is list
                    and len(keys) == len(set(keys)) == len(values) == 8
                    and job["current_ref"] in job["article_refs"]
                    and set(keys) <= set(job["article_refs"])
                    and all(
                        instant(timeline[k]["reviewed_at"])
                        < instant(timeline[job["current_ref"]]["published_at"])
                        for k in keys
                    ),
                    "PEAD_HISTORY",
                )
                item.update(
                    prior_eps_errors=[number(v, -1e12, 1e12) for v in values],
                    eps_error=number(job["eps_error"], -1e12, 1e12),
                )
            signals[kind] = item
        except ERRORS:
            errors["WEAK_INVALID"] += 1
    return signals


def observations(
    settings,
    companies,
    panel,
    dates,
    end,
    ledger,
    upcoming,
    metrics,
    facts,
    slow,
    timeline,
    policy,
    errors,
    *,
    withdrawn=(),
):
    days = sorted(day for day, r in dates.items() if r["close_at"] and instant(r["close_at"]) <= end)
    active = {c["symbol"] for c in companies if c["symbol"] is not None}
    peers = [
        c["symbol"]
        for c in companies
        if c["symbol"]
        and not c["start"]
        and c["status"] in ("active", "unverified")
        and c["symbol"] in [settings["symbol"], *settings["peers"]]
    ]
    bars = {
        key: _rows(key, days, dates, panel, end, errors)
        for key in sorted(active | {settings["market"], settings["sector"]})
    }
    returns = {k: _changes(v) for k, v in bars.items()}
    out = []
    for c in companies:
        symbol = c["symbol"]
        if not symbol:
            continue
        obs, gaps = [], []
        for i in range(max(0, len(days) - 2), len(days)):
            row = _observe(i, bars[symbol], days, dates, policy, detailed=True)
            if not row:
                gaps.append("missing_bar/" + days[i])
                obs.append(dict(day=days[i], missing_fields=["bar"]))
            else:
                gaps.extend(row["day"] + "/" + k for k in row["missing_fields"])
                if row["basis"] != "adjusted":
                    gaps.append("unverified_adjustment/" + row["day"])
                obs.append(row)
        if len(days) < 2:
            gaps.append("two_session_calendar")
        inferred = _structure(obs, policy)
        for job in facts:
            if job.get("symbol") != symbol or not days or job.get("day") != days[-1]:
                continue
            try:
                check(job["mechanism"] in _MECHANISMS and text(job["text"]), "EXPLANATION")
                inferred.append(
                    dict(
                        text=job["text"],
                        mechanism=job["mechanism"],
                        direction=number(job["direction"], -1, 1),
                        confidence=number(job["confidence"], 0, 1),
                        available_at=job["reviewed_at"],
                        evidence_refs=job["article_refs"],
                        basis="news",
                    )
                )
            except ERRORS:
                errors["STRUCTURE_INVALID"] += 1
        matching = _matches(symbol, peers, bars[symbol], returns, settings, days, dates, policy)
        if not matching["sample_count"]:
            gaps.append(matching["reason"])
        checks = _checks(c, obs, metrics, withdrawn=withdrawn)
        out.append(
            dict(
                symbol=symbol,
                days=obs,
                news=[e for e in ledger if symbol in e["symbols"]],
                inferences=inferred,
                history=matching,
                invalidation=checks,
                weak=_weak(symbol, slow, timeline, end, errors),
                upcoming=[e for e in upcoming if symbol == e["symbol"]],
                gaps=gaps,
            )
        )
    return out
