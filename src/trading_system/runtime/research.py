"""Nightly Agent 1–3 and deterministic Review handoff for the private runtime."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from dataclasses import asdict
from datetime import date, datetime, time, timedelta

from ..core import ET, check, instant
from ..trading_clock import calendar_rows
from .book import WEIGHTS
from .research_companies import company_analysis, listing_states
from .research_events import event_priors, events, schedules
from .research_evidence import metric_trends, ref, register, trend_analysis
from .research_market import indicators, observations
from .research_policy import ResearchPolicy
from .research_scope import coverage


def _calendar(calendar, target, cutoff):
    rows = [row for row in calendar if row["session_date"] <= target]
    check(rows and rows[-1]["session_date"] == target and rows[-1]["open_at"], "RESEARCH_TARGET")
    first = rows[0]
    check(instant(first["available_at"]) <= cutoff, "FUTURE_CALENDAR")
    expected = calendar_rows(
        date.fromisoformat(first["session_date"]),
        date.fromisoformat(target),
        available_at=first["available_at"],
        exchange=first["exchange"],
    )
    check(rows == expected or rows == [r for r in expected if r["open_at"]], "RESEARCH_CALENDAR")
    prior = date.fromisoformat(rows[-1]["previous_session"])
    start = datetime.combine(prior, time(7), ET)
    return {row["session_date"]: row for row in expected}, start


def _tasks(quality, companies, observations, ledger, errors, trends, selected):
    tasks = []

    def issue(owner, code, scope, action, *, alert=None):
        key = [owner, code, scope, quality["session_end"]]
        if alert is not None:
            key.append(ref(alert["rule"]))
        tasks.append(
            dict(
                owner=owner,
                reason=code,
                scope=scope,
                action=action,
                id=ref(key),
                **(dict(check=alert) if alert is not None else {}),
            )
        )

    for channel, route in quality["routes"].items():
        if route["without_body"]:
            issue("Skill1", "SOURCE_BODY_MISSING", channel, "补核本窗缺失来源的正文和首发时间")
        if route["observations"] > route["usable"]:
            issue("Skill1", "PENDING_REVIEW", channel, "逐件核对原件、可知时刻与独立复核回执")
    if not trends:
        issue("Agent1", "NO_TREND_EVIDENCE", selected, "补充交叉验证的需求指标、观察窗口和证伪条件")
    for row in companies:
        key = row["symbol"] or row["detail"]["name"]
        if row["gaps"] or row["missing_fields"]:
            issue("Agent2", "COMPANY_GAPS", key, "核实交易状态、四季财务、同业样本和定性分项依据")
    for row in observations:
        if row["gaps"]:
            issue("Data", "MARKET_GAPS", row["symbol"], "核对交易日、复权、盘后报价和历史可比样本")
        for alert in row["invalidation"]:
            scope = row["symbol"] + "/" + alert["rule"]["metric"]
            if alert["state"] == "triggered":
                issue("Agent2", "REASSESS", scope, "复核原论点，保留原分", alert=alert)
            if alert["state"] == "unknown":
                if alert.get("withdrawn"):
                    issue("Agent3", "METRIC_WITHDRAWN", scope, "原观测依据失效，补核当期原件", alert=alert)
                elif alert.get("conflict"):
                    issue("Agent3", "METRIC_CONFLICT", scope, "同日观测冲突，核对原值与单位", alert=alert)
                else:
                    issue("Agent3", "METRIC_MISSING", scope, "补核失效指标", alert=alert)
    for entry in ledger:
        if entry["review_reasons"]:
            issue("Review", "EVENT_CONFLICT", entry["event_id"], "核分歧及同级冲突，不得回写旧版本")
    for reason in sorted(errors):
        issue("Review", reason, selected, "按原件和接收时钟复核，缺失期间只保留可核输入")
    return tasks


def _blocked(state):
    return state.get("start", False) or state["status"] not in ("active", "unverified")


def _major_events(settings, jobs, timeline, states, dates, target):
    """Use the same conflict and point-in-time checks as the event ledger."""
    if not jobs["event"]:
        return []
    scope = {settings["symbol"], *settings["peers"]}
    members = [
        dict(symbol=symbol, **state) for symbol, state in sorted(states.items()) if symbol in scope
    ]
    reviewed = events(jobs["event"], timeline, members, dates, target, None, Counter())["events"]
    return [e for e in reviewed if e["major"] is True and e["intensity"] >= 0.8]


def intraday_flag(*, settings, at, calendar, records, include_events=False):
    """Evaluate only at intake. Persist at actual receipt, consume strictly next slot.

    Always issue a state, including a clearing marker for expired, withdrawn
    or rejected events. Never read prices, outcomes or change a daily card.
    """
    now = instant(at)
    today = now.astimezone(ET).date().isoformat()
    target = next(
        (row["session_date"] for row in calendar if row["session_date"] >= today and row["open_at"]), None
    )
    check(target is not None, "FLAG_CALENDAR")
    dates, start = _calendar(calendar, target, now)
    _, _, timeline, jobs, _, errors = register(records, at=at, start=start)
    states = listing_states(settings, jobs, at, errors, timeline)
    symbol = settings["symbol"]
    state = states.get(
        symbol,
        dict(
            status="unverified",
            start=False,
            valid_until=None,
            status_at=None,
            status_ref=None,
            status_version=None,
        ),
    )

    def start(event):
        # Administrative editions have a new approval clock but no new shock.
        return event.get("major_since", event["assessed_at"])

    major = [
        e
        for e in _major_events(settings, jobs, timeline, states, dates, target)
        if symbol in e["symbols"] and now - timedelta(minutes=10) < instant(start(e)) <= now
    ]
    event = max(major, key=lambda e: (instant(start(e)), e["intensity"], e["version"]), default=None)
    return dict(
        symbol=symbol,
        **state,
        blocked=_blocked(state),
        major=event is not None,
        intensity=event["intensity"] if event else 0.0,
        event_id=event["event_id"] if event else None,
        version=event["version"] if event else None,
        available_at=event["assessment_visible_at"] if event else at,
        assessed_at=start(event) if event else None,
        first_known_at=event["first_known_at"] if event else None,
        observed_at=at,
        **(
            dict(reviewed_events=sorted(major, key=lambda item: item["version"]))
            if include_events
            else {}
        ),
    )


def _first_assessments(old):
    """Recover per-source clocks once when continuing a pre-upgrade cycle."""
    if "assessment_inputs" in old:
        cycle = deepcopy(old["assessment_inputs"])
        # A revised original can disappear from today's usable evidence.
        # Only the verified original, empty score sheet can prove an old
        # status-only lock redundant. A missing sheet does not suffice.
        for row in old.get("companies", ()):
            key = row["symbol"] or "@" + ref(["benchmark", row["detail"]["name"]])
            pin = cycle["profiles"].get(key)
            if (
                pin
                and set(pin) == {"at", "source"}
                and pin["source"] == row.get("source_version") == row.get("score_source")
                and row.get("scores") == dict.fromkeys(WEIGHTS)
                and row.get("reasons") == {}
                and row.get("score_version") == ref([pin["source"], row["scores"], {}])
                and row.get("detail", {}).get("financials") == {}
            ):
                del cycle["profiles"][key]
        return cycle
    first = old.get("assessment_at")
    profiles = {}
    for row in old.get("companies", []):
        if not row.get("score_source"):
            continue
        key = row["symbol"] or "@" + ref(["benchmark", row["detail"]["name"]])
        pin = profiles[key] = dict(source=row["score_source"], at=first)
        for metric in ("growth", "profitability"):
            peers = row["reasons"].get(metric, {}).get("peer_refs")
            if peers:
                pin[metric] = dict(at=first, peers=list(peers))
    return dict(profiles=profiles, trends={t["category"]: first for t in old.get("trends", [])})


def _directions(at, weeks, evidence, proposals, metrics, policy, errors, locks, prior_refs):
    # Admit the first qualified direction per category, holding it for the
    # remaining cycle. Only current originals can support the frozen judgment.
    trends, leads = [], []
    for stamp in sorted({at, *locks.values()}, key=instant):
        end = instant(stamp)
        known = {k: v for k, v in evidence.items() if instant(v["reviewed_at"]) <= end}

        def eligible(rows):
            return [
                r
                for r in rows
                if (locks.get(r["category"], at) if isinstance(r.get("category"), str) else at) == stamp
                and instant(r["reviewed_at"]) <= end
            ]

        found, missing = trend_analysis(known, eligible(proposals), stamp, weeks, errors)
        found.extend(metric_trends(eligible(metrics), known, stamp, weeks, policy, errors))
        # If a revision removes the chosen hypothesis, do not revive a
        # runner-up or recompute that date on a shorter metric history.
        trends.extend(
            dict(t, assessed_at=stamp)
            for t in found
            if t["category"] not in locks or t["ref"] in prior_refs
        )
        if stamp == at:
            leads = missing
    trends.sort(key=lambda r: (-r["impact"], -r["probability"], -r["confidence"], r["ref"]))
    for i, item in enumerate(trends, 1):
        item["rank"] = i
        locks.setdefault(item["category"], at)
    leads = [r for r in leads if not any(t["category"] == r["category"] for t in trends)]
    return trends, leads


def _assess(settings, at, previous, jobs, evidence, metrics, policy, errors, states, material_events):
    weeks = settings["weeks"]
    now = instant(at).astimezone(ET)
    old = previous or {}
    old_time = old.get("assessment_at")
    last = instant(old_time).astimezone(ET) if old_time else None
    material = any(
        last is None or instant(row["assessment_visible_at"]) > last for row in material_events
    )
    due = (
        last is None
        or now >= last + timedelta(weeks=weeks)
        or material
        or old.get("weeks") != weeks
        or old.get("category") != settings["category"]
        or (evidence and not old.get("evidence_count") and not old.get("assessment_inputs"))
    )
    assessed = at if due else old_time
    cycle = _first_assessments({} if due else old)
    trends, leads = _directions(
        at,
        weeks,
        evidence,
        jobs["trend"],
        metrics,
        policy,
        errors,
        cycle["trends"],
        {t["ref"] for t in old.get("trends", [])},
    )
    companies = company_analysis(
        settings, jobs["company"], evidence, at, errors, states=states, pins=cycle["profiles"]
    )
    # On-schedule profiles inherit the cycle time, as in previous snapshots.
    for company in companies:
        if company.get("score_at") == assessed:
            company.pop("first_scored_at")
            company.pop("score_at")
    return assessed, trends, leads, companies, cycle


def analyze(*, settings, at, target, calendar, panel, records, previous, policy=None, monitor=None,
            frozen=None):
    """Consume as-of receipts. Only the review-approved research subset reaches daily."""
    cutoff = instant(at)
    dates, start = _calendar(calendar, target, cutoff)
    policy = policy or ResearchPolicy(**settings.get("research", {}))
    check(type(policy) is ResearchPolicy, "RESEARCH_POLICY")
    if previous:
        check(
            instant(previous["at"]) <= cutoff
            and (previous.get("roster") == frozen["version"] if frozen
                 else previous.get("symbol") == settings["symbol"])
            and previous["version"] == ref({k: v for k, v in previous.items() if k != "version"}),
            "PREVIOUS_RESEARCH",
        )
    news, evidence, timeline, jobs, quality, errors = register(records, at=at, start=start)
    metrics = [
        row
        for row in indicators(jobs["indicator"], evidence, errors)
        if row.get("purpose", "measurement") == "measurement"
    ]
    states = listing_states(settings, jobs, at, errors, timeline)
    symbol = settings["symbol"]
    if frozen:
        # Compute the two nightly deltas on the owner's set. Do not run the
        # company assessor, reweight, discover peers or admit a new start.
        assessed, trends, leads, cycle = frozen["at"], [], [], {}
        companies = []
        current = {j["ref"] for j in jobs["company"]}
        for name in frozen["members"]:
            row = deepcopy(frozen["profiles"][name])
            state = states.get(name)
            if row["source_version"] not in current or not state or state.get("awaiting_resumption"):
                row["status"] = "invalid"
            else:
                row.update(state)
            companies.append(row)
        # Only names in the signed population can contribute events.
        for kind in ("event", "structure", "upcoming", "weak"):
            jobs[kind] = [r for r in jobs[kind] if r.get("symbol") in frozen["profiles"]]
    else:
        major = _major_events(settings, jobs, timeline, states, dates, target)
        assessed, trends, leads, companies, cycle = _assess(
            settings, at, previous, jobs, evidence, metrics, policy, errors, states, major
        )
    selected = next((c for c in companies if c["symbol"] == symbol), None)
    if selected is None:
        check(frozen, "MISSING_COMPANY")
        # Tracking a roster never changes the single stock selected on the desk.
        selected = dict(rank=None, start=False, status="unverified")
    event_data = events(jobs["event"], timeline, companies, dates, target, previous, errors)
    calendar_changes = []
    upcoming = schedules(
        [*jobs["upcoming"], *jobs.get("retired_plans", ())],
        companies,
        target,
        errors,
        evidence=evidence,
        decisions=calendar_changes,
    )
    priors = event_priors(jobs["event_prior"], cutoff, errors)
    roster = coverage(settings, at, evidence, trends, companies, states)
    if frozen:
        tracked = [r for r in roster["companies"] if r["symbol"] in frozen["profiles"]]
        roster.update(
            companies=tracked, tasks=[], ranked=sum(r["stage"] == "ranked" for r in tracked),
            scope="owner_roster", roster=frozen["version"],
        )
    # Only the monitoring screen receives extra, previously imported prices.
    # The daily fit and all official comparisons retain the exact selected basket.
    extras = {
        r["symbol"]
        for r in roster["companies"]
        if r["origin"] == "research"
        and r["stage"] in ("incomplete", "ranked", "related")
        and r["status"] == "active"
    }
    monitoring = panel
    if extras and monitor and not frozen:
        additions = monitor(extras)
        monitoring = {d: dict(items) for d, items in panel.items()}
        for day, more in additions.items():
            for sym in extras.intersection(more):
                monitoring.setdefault(day, {})[sym] = more[sym]
    market = observations(
        settings,
        companies,
        monitoring,
        dates,
        cutoff,
        event_data["event_ledger"],
        upcoming,
        metrics,
        jobs["structure"],
        jobs["weak"],
        timeline,
        policy,
        errors,
        withdrawn=jobs.get("retired_metrics", ()),
    )
    for row in market:
        row["article_refs"] = [r["ref"] for r in news if r["in_window"] and row["symbol"] in r["symbols"]]
    tasks = _tasks(quality, companies, market, event_data["event_ledger"], errors, trends, symbol)
    if frozen:
        tasks = [x for x in tasks if x["owner"] != "Agent1"]
    else:
        tasks.extend(roster["tasks"])
    gaps = sorted({r["reason"] for r in tasks})
    eligible_score = selected["rank"] is not None
    blocked = _blocked(selected) or bool(errors["EVENT_INPUT_REMOVED"])
    if frozen and any(_blocked(r) for r in companies):
        gaps = sorted(set(gaps) | {"FROZEN_COMPANY_INACTIVE"})
        blocked = True
    if _blocked(selected):
        gaps = sorted(set(gaps) | {"INACTIVE_TARGET"})
    status = "blocked" if blocked else "degraded" if gaps else "ready"
    quality.update(
        errors=dict(errors),
        news=len(news),
        registered=len(evidence),
        merged=event_data.pop("merged"),
        backfilled=event_data.pop("backfilled"),
        events=len(event_data["events"]),
        withheld=len(event_data["event_ledger"]) - len(event_data["events"]),
        event_delta=len(event_data["event_delta"]),
        missing=gaps,
        model_calls=0,
        token_usage=None,
        coverage="partial" if gaps else "reviewed",
    )
    review = dict(
        status=status,
        allow_prior=not blocked,
        research_only=True,
        production=False,
        reviewed_at=at,
        checks=["routes", "clock", "provenance", "scores", "events", "observations"],
        tasks=tasks,
        release_ref=ref([event_data["events"], market, companies, quality]),
        next_step="hold" if blocked else "research_prior",
    )
    out = dict(
        **(dict(roster=frozen["version"]) if frozen else {}),
        at=at,
        symbol=symbol,
        target=target,
        weeks=settings["weeks"],
        category=settings["category"],
        selection_ref=ref(settings),
        assessment_at=assessed,
        evidence_count=len(evidence),
        next_assessment_at=(
            instant(assessed).astimezone(ET) + timedelta(weeks=settings["weeks"])
        ).isoformat(),
        news=news,
        trends=trends,
        trend_leads=leads,
        universe=roster,
        companies=companies,
        observations=market,
        quality=quality,
        review=review,
        gaps=gaps,
        tasks=tasks,
        score=selected["total"] if eligible_score else None,
        score_effective=eligible_score,
        provisional=not eligible_score,
        score_at=selected.get("score_at", assessed),
        **(dict(assessment_inputs=cycle) if any(cycle.values()) else {}),
        rank=selected["rank"],
        start=selected["start"],
        upcoming=upcoming,
        **(dict(schedule_decisions=calendar_changes) if calendar_changes else {}),
        event_priors=priors,
        policy=dict(status="pending_confirmation", **asdict(policy)),
        **event_data,
    )
    return dict(out, version=ref(out))
