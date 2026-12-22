"""Offline Agent 3 Page 2 projections. Only use inputs already resolved by communicate."""
from __future__ import annotations

from copy import deepcopy
from datetime import time
from math import fsum, isfinite, log

from .core import ET, canonical, check, digest, instant, validate
from .sessions import trading_days
from .intake import EvidenceIndex, invalidation_sources
from .events import verify_point

# S11/S12 validation windows. These are not live configuration.
_MA_DAYS = 20
_VOLUME_DAYS = 20


def _finite(value) -> bool:
    try:
        return type(value) in (float, int) and isfinite(value)
    except OverflowError:
        return False


def log_bps(start, end) -> float:
    check(all(_finite(x) and x > 0 for x in (start, end)), "PRICE")
    return 10000 * (log(end) - log(start))


def range_position(price, low, high):
    check(all(_finite(x) and x > 0 for x in (price, low, high))
          and low <= price <= high, "OHLC")
    return None if high == low else (price - low) / (high - low)


def volume_ratio(volume, history):
    """S12. History is in the same time bucket and excludes the current observation."""
    check(len(history) <= _VOLUME_DAYS, "VOLUME_WINDOW")
    check(all(n is None or (_finite(n) and n >= 0) for n in (*history, volume)), "VOLUME")
    if len(history) < _VOLUME_DAYS or volume is None or None in history:
        return None
    mean = fsum(history) / _VOLUME_DAYS
    return volume / mean if mean else None


def ma_distance(closes, sigma):
    """S11. Return sigma must come from the referenced input. T04 has no default."""
    check(len(closes) <= _MA_DAYS, "MA_WINDOW")
    check(all(n is None or (_finite(n) and n > 0) for n in closes), "MA_PRICE")
    check(sigma is None or (_finite(sigma) and sigma >= 0), "SIGMA")
    if not sigma or len(closes) < _MA_DAYS or None in closes:
        return None
    price = closes[-1]
    return (price - fsum(closes) / _MA_DAYS) / price / sigma


def checked_bar(bar, session, as_of, *, kind="equity", after_hours=False):
    """Accept only a full adjusted regular session or an explicit closed after-hours slice."""
    validate("markets.bar", bar)
    check(bar["session_date"] == session["session_date"]
          and bar["session"] == ("after_hours" if after_hours else "regular")
          and bar["kind"] == kind and bar["halt_status"] == "trading", "BAR_SCOPE")
    begin, end = instant(bar["bar_start"]), instant(bar["bar_end"])
    opened, closed = instant(session["open_at"]), instant(session["close_at"])
    if after_hours:
        local_end = end.astimezone(ET)
        check(begin == closed < end and local_end.date().isoformat() == session["session_date"]
              and local_end.time() <= time(20), "AFTER_HOURS")
    else:
        check(opened == begin < end == closed, "REGULAR_SESSION")
    available = instant(bar["available_at"])
    check(end <= instant(bar["received_at"]) <= available <= instant(as_of), "BAR_CLOCK")
    check(bar["price_basis"] == "adjusted" and bar["adjustment_version"].strip()
          and instant(bar["corporate_action_as_of"]) <= available, "ADJUSTMENT")
    check(not set(bar["missing_fields"]).intersection(
        {"open", "high", "low", "close", "volume"}), "INCOMPLETE_BAR")
    for endpoint in ("open", "close"):
        range_position(bar[endpoint], bar["low"], bar["high"])


def daily_observation(*, sessions, as_of, instrument_id, trading_date, bars, snapshot_ref,
                      after_hours=None, sigma=None, sigma_rule_ref=None, pattern_text=None):
    """Project one day from a vetted snapshot. Gaps stay at their calendar positions.

    bars includes the target session and any available earlier daily bars. The
    snapshot must bind optional annotations and the supplied sigma rule as well.
    """
    dates = trading_days(sessions, as_of)
    check(trading_date in dates and isinstance(snapshot_ref, str) and snapshot_ref.strip(),
          "DAILY_SNAPSHOT")
    check(sigma is None or (isinstance(sigma_rule_ref, str) and sigma_rule_ref.strip()),
          "SIGMA_RULE")
    calendar = {s["session_date"]: s for s in sessions}
    by_day = {}
    basis = None
    for bar in bars:
        check(bar.get("instrument_id") == instrument_id, "INSTRUMENT")
        day = bar.get("session_date")
        check(day in dates and day <= trading_date and day not in by_day, "BAR_DATE")
        checked_bar(bar, calendar[day], as_of)
        scope = (bar["instrument_id"], bar["adjustment_version"], bar["currency"], bar["venue_scope"])
        check(basis is None or basis == scope, "MIXED_BARS")
        basis = scope
        by_day[day] = bar
    check(trading_date in by_day, "NO_TARGET_BAR")
    current = by_day[trading_date]
    after = None
    if after_hours is not None:
        checked_bar(after_hours, calendar[trading_date], as_of, after_hours=True)
        check(all(after_hours[k] == current[k] for k in (
            "instrument_id", "adjustment_version", "currency", "venue_scope")), "AFTER_HOURS_SCOPE")
        after = log_bps(current["close"], after_hours["close"])

    prior = dates[:dates.index(trading_date)]
    previous = by_day.get(calendar[trading_date]["previous_session"], {}).get("close")
    closes = [by_day.get(day, {}).get("close") for day in (*prior, trading_date)[-_MA_DAYS:]]

    def clocks(day):
        return tuple(instant(calendar[day][k]).astimezone(ET).time()
                     for k in ("open_at", "close_at"))

    # A full regular day cannot supply a half-day denominator, or vice versa.
    history = [by_day.get(day, {}).get("volume") if clocks(day) == clocks(trading_date) else None
               for day in prior[-_VOLUME_DAYS:]]
    result = {
        "trading_date": trading_date, "snapshot_ref": snapshot_ref,
        "volume_ratio": volume_ratio(current["volume"], history),
        "return_bps": log_bps(previous, current["close"]) if previous is not None else None,
        "gap_bps": log_bps(previous, current["open"]) if previous is not None else None,
        "open_position": range_position(current["open"], current["low"], current["high"]),
        "close_position": range_position(current["close"], current["low"], current["high"]),
        "after_hours_bps": after, "ma_distance_sigma": ma_distance(closes, sigma),
        "pattern_text": pattern_text,
    }
    result["missing_fields"] = sorted(k for k, v in result.items() if v is None)
    return result


def historical_match(sample_count, *, matching_rule_ref, sample_set_ref=None,
                     summary=None, confidence=None):
    """Q16 presentation gate. No similarity thresholds or historical samples inferred."""
    check(type(sample_count) is int and sample_count >= 0, "SAMPLE_COUNT")
    check(isinstance(matching_rule_ref, str) and matching_rule_ref.strip(), "MATCHING_RULE")
    if sample_count or sample_set_ref is not None:
        check(isinstance(sample_set_ref, str) and sample_set_ref.strip(), "SAMPLE_SET")
    if summary is not None:
        check(sample_count and isinstance(summary, str) and summary.strip(), "MATCH_SUMMARY")
    mode = "weak" if sample_count in (1, 2) else "none"
    if confidence is not None or (sample_count >= 3 and summary is not None):
        check(sample_count >= 3 and summary and _finite(confidence) and 0 <= confidence <= 1,
              "MATCH_CONFIDENCE")
        mode = "inference"
    return dict(sample_count=sample_count, mode=mode, summary=summary, confidence=confidence,
                matching_rule_ref=matching_rule_ref, sample_set_ref=sample_set_ref)


def _invalidation(checks, *, articles, snapshots, external, as_of, frozen_at, evidence_ready):
    if not any(c["evidence_refs"] for c in checks):
        return
    check(type(articles) is EvidenceIndex, "ARTICLE_INDEX")
    required = invalidation_sources(checks, all_articles=articles.history(as_of),
                                    snapshots=snapshots, external=external, as_of=as_of)
    for ref in required:
        check(articles.ready_at(ref, as_of) <= instant(frozen_at), "NEWS_FREEZE")
        source = articles.require(ref, as_of)
        check(instant(source["available_at"]) <= instant(evidence_ready[ref]), "EVIDENCE_CLOCK")
    for item in checks:
        for ref in item["evidence_refs"]:
            if ref in external:
                check(instant(external[ref]) == instant(evidence_ready[ref]), "EVIDENCE_CLOCK")


def validate_observation(row, *, sessions, evidence_ready, articles=None,
                         frozen_at=None, other_evidence=None):
    """Structural checks plus resolved-input clocks. The caller authenticates the references.

    evidence_ready is the as-of manifest of permitted source inputs. Derived references
    carry the latest underlying information time, not a fabricated review timestamp.
    other_evidence is the independently classified, non-news, non-snapshot
    subset for this instrument. Invalidation must resolve news across all revisions.
    """
    validate("news.observation", row)
    cutoff = instant(row["as_of"])
    days = trading_days(sessions, row["as_of"])
    calendar = {s["session_date"]: s for s in sessions}
    closed = [day for day in days if instant(calendar[day]["close_at"]) <= cutoff]
    today = cutoff.astimezone(ET).date().isoformat()
    check(closed and (calendar[closed[-1]]["next_session"] > today or today in days),
          "STALE_CALENDAR")
    observed = [item["trading_date"] for item in row["observations"]]
    check(observed == [d for d in closed[-2:] if d in observed], "OBSERVATION_DATE")
    check(len(observed) == 2 or "observations" in row["missing_fields"], "MISSING_DAY")

    def ready(ref):
        check(ref in evidence_ready and ref.strip()
              and instant(evidence_ready[ref]) <= cutoff, "EVIDENCE_CLOCK")

    snapshots = set()
    for item in row["observations"]:
        ref = item["snapshot_ref"]
        ready(ref)
        check(ref not in snapshots and instant(calendar[item["trading_date"]]["close_at"])
              <= instant(evidence_ready[ref]), "SNAPSHOT_CLOCK")
        snapshots.add(ref)
        check({k for k, v in item.items() if v is None} == set(item["missing_fields"]),
              "MISSING_MEASURE")
    if row["start_score_ref"] is not None:
        ready(row["start_score_ref"])
    pairs = set()
    for entry in row["news"]:
        check(entry["direction"] is None, "NO_BUSINESS_DIRECTION")
        pair = (entry["article_ref"], entry["event_revision_ref"])
        check(pair not in pairs, "DUPLICATE_NEWS")
        pairs.add(pair)
        ready(pair[0])
        if pair[1] is not None:
            ready(pair[1])
    for ref in row["upcoming_refs"]:
        ready(ref)
    for item in row["observed_inferences"]:
        check(set(item["evidence_refs"]) <= snapshots, "OBSERVATION_EVIDENCE")
    if row["market_structure"] is not None:
        check(set(row["market_structure"]["evidence_refs"]) <= {r for r, _ in pairs},
              "NEWS_EVIDENCE")
    for item in row["invalidation_checks"]:
        ready(item["condition_ref"])
        for ref in item["evidence_refs"]:
            ready(ref)
        for key in ("alert_ref", "reassessment_request_ref"):
            if item[key] is not None:
                ready(item[key])
    _invalidation(row["invalidation_checks"], articles=articles, snapshots=snapshots,
                  external={} if other_evidence is None else other_evidence, as_of=row["as_of"],
                  frozen_at=frozen_at, evidence_ready=evidence_ready)
    match = row["historical_match"]
    check(historical_match(**{k: v for k, v in match.items() if k != "mode"}) == match,
          "MATCH_MODE")
    ready(match["matching_rule_ref"])
    if match["sample_set_ref"] is not None:
        ready(match["sample_set_ref"])


def _derived_clock(cutoff, ready, available, effective, frozen):
    check(cutoff <= ready <= instant(available) <= instant(effective) <= frozen,
          "EVENT_READY")


def _project_news(links, articles, events, company, as_of, structure, evidence_ready, frozen,
                  points=None):
    """Link only the resolved, matching event revision. No new scoring or vote here."""
    cutoff = instant(as_of)
    items = []
    resolved = {}
    for article_ref, event_ref in links:
        check(type(articles) is EvidenceIndex, "ARTICLE_INDEX")
        article = articles.preview(article_ref, as_of)
        check(articles.ready_at(article_ref, as_of) <= frozen, "NEWS_FREEZE")
        if event_ref is not None or (structure and article_ref in structure["evidence_refs"]):
            check(article["state"] == "evidence", "LEAD_ONLY")
        if event_ref is not None:
            check(event_ref in events and event_ref in evidence_ready, "EVENT_REF")
            if event_ref not in resolved:
                event = deepcopy(events[event_ref])
                validate("news.event", event)
                check(digest(canonical(event)) == event_ref, "EVENT_VERSION")
                ready = verify_point(event, articles=articles, as_of=as_of, points=points)
                _derived_clock(cutoff, ready, event["available_at"], event["effective_from"], frozen)
                resolved[event_ref] = event
            event = resolved[event_ref]
            check(event["review_status"] == "pending" and not event["model_eligible"],
                  "NO_BUSINESS_APPROVAL")
            check(article_ref in event["article_refs"] and all(
                company[k] == event[k] for k in ("list_version", "instrument_id", "membership")),
                "EVENT_MISMATCH")
            check(instant(event["first_published_at"]) <= instant(event["first_known_at"]) <= cutoff
                  and (not event["revised_at"] or instant(event["revised_at"]) <= cutoff),
                  "EVENT_CLOCK")
        items.append(dict(article_ref=article_ref, event_revision_ref=event_ref,
                          credibility=article["credibility"], direction=None, reason=None))
    return items


def _research_clock(cutoff, research, evidence, disclosures):
    at = instant(research)
    check(at <= cutoff and all(instant(t) <= at for t in evidence)
          and all(instant(t) <= at for t in disclosures), "FUTURE_RESEARCH")


def observation_row(*, company, as_of, frozen_at, sessions, snapshots, matching, evidence_ready,
                    news_links=(), articles=None, events=None, upcoming_refs=(),
                    start_score_ref=None, market_structure=None, observed_inferences=(),
                    invalidation_checks=(), missing_fields=(), other_evidence=None, points=None):
    """Build one Page 2 candidate without copying Agent 2's score or rank.

    snapshots maps each resolved reference to daily_observation keyword inputs.
    news_links contains (article_ref, event_revision_ref or None) from the as-of manifest.
    """
    validate("news.company", company)
    cutoff, frozen = instant(as_of), instant(frozen_at)
    check(cutoff <= frozen, "OBSERVATION_FREEZE")
    check(company["membership"] in ("regular", "start")
          and company["primary_category_id"] in company["category_ids"]
          and instant(company["research_as_of"]) <= cutoff, "COMPANY_SCOPE")
    _research_clock(cutoff, company["research_as_of"],
                    (v["available_at"] for v in company["evidence"]),
                    (v["disclosed_at"] for k in ("quarters", "institutional_holdings")
                     for v in company[k]))
    check(all(s["exchange"] == company["exchange"].upper() for s in sessions), "EXCHANGE")
    values = []
    for ref, inputs in snapshots.items():
        check(ref in evidence_ready and instant(evidence_ready[ref]) <= cutoff, "SNAPSHOT_CLOCK")
        # Input facts must already exist at this snapshot's own timestamp, even when
        # a later cutoff would also allow a subsequent quote or adjustment.
        rule = inputs.get("sigma_rule_ref")
        if rule is not None:
            check(rule in evidence_ready
                  and instant(evidence_ready[rule]) <= instant(evidence_ready[ref]), "SIGMA_CLOCK")
        values.append(daily_observation(
            sessions=sessions, as_of=evidence_ready[ref], snapshot_ref=ref,
            instrument_id=company["instrument_id"], **inputs))
    missing = set(missing_fields)
    if len(values) < 2:
        missing.add("observations")
    row = {
        "instrument_id": company["instrument_id"], "membership": company["membership"],
        "list_version": company["list_version"], "category_id": company["primary_category_id"],
        "start_score_ref": start_score_ref, "as_of": as_of,
        "news": _project_news(news_links, articles, events or {}, company, as_of,
                              market_structure, evidence_ready, frozen, points),
        "upcoming_refs": list(upcoming_refs), "market_structure": market_structure,
        "observations": sorted(values, key=lambda v: v["trading_date"]),
        "observed_inferences": list(observed_inferences), "historical_match": matching,
        "invalidation_checks": list(invalidation_checks), "missing_fields": sorted(missing),
    }
    validate_observation(row, sessions=sessions, evidence_ready=evidence_ready, articles=articles,
                         frozen_at=frozen_at, other_evidence=other_evidence)
    return deepcopy(row)
