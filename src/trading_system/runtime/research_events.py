"""Agent 3 point-in-time event projections, preserving provenance and revisions."""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from fractions import Fraction

from ..core import ET, check, instant
from ..events import EventKey, _TIERS, _TYPES, direction_group, disagreements
from ..run_policy import overlay
from ..sessions import period
from .book import ticker
from .source_rules import subjects, blind
from .research_evidence import ERRORS, number, ref, text

_SURPRISE = ("above", "inline", "below", "no_baseline")


def _public_at(stamp, calendar):
    first = instant(stamp)
    day = first.astimezone(ET).date()
    session = calendar[day.isoformat()]
    close = instant(session["close_at"]) if session["close_at"] else None
    tag = period(first, day=day, close=close.astimezone(ET).time() if close else None)
    return tag, session["session_date" if close and first < close else "next_session"]


def _poll(job, articles):
    """Three distinct judges and isolated receipt identities. Never create votes."""
    votes = job["ballots"]
    check(type(votes) is list and len(votes) == 3, "VOTE_COUNT")
    ready = max(instant(r.get("source_reviewed_at", r["reviewed_at"])) for r in articles)

    blind(
        votes,
        [
            job["by"],
            job["source_reviewer"],
            *(v for r in articles for v in (r["by"], r["source_reviewer"])),
        ],
    )
    check(all(ready <= instant(v["at"]) <= instant(job["available_at"]) for v in votes), "VOTE_CLOCK")
    medians, widths = [], []
    for key, low in (("direction", -1), ("intensity", 0)):
        x = sorted(number(v[key], low, 1) for v in votes)
        medians.append(x[1])
        widths.append(float(Fraction(str(x[2])) - Fraction(str(x[0]))))
    triggers, edge = disagreements(*widths, job.get("same_tier_conflict", False))
    return dict(
        direction=medians[0],
        intensity=medians[1],
        direction_spread=widths[0],
        intensity_spread=widths[1],
        review_reasons=list(triggers),
        boundaries=list(edge),
    )


def _assessment(job, history, dates):
    symbol, kind = ticker(job["symbol"]), job["type"]
    check(
        kind in _TYPES and text(job["reason"]) and text(job["document_id"]) and text(job["window_ref"]),
        "EVENT_MISSING",
    )
    parent, event_id = EventKey(symbol, kind, job["window_ref"], job["document_id"]).ids()
    refs = sorted(
        job["article_refs"],
        key=lambda k: (_TIERS.index(history[k]["credibility"]), instant(history[k]["body_seen_at"]), k),
    )
    reports = [history[k] for k in refs]
    subjects(job, history)
    first = min((item["published_at"] for item in reports), key=instant)
    known = min((item["first_knowable_at"] for item in reports), key=instant)
    session, first_day = _public_at(first, dates)
    surprise = job.get("surprise", "no_baseline")
    check(surprise in _SURPRISE, "SURPRISE")
    consensus = job.get("consensus_ref")
    if surprise != "no_baseline":
        check(
            consensus in history
            and symbol in history[consensus].get("symbols", [])
            and job.get("comparison")
            and instant(history[consensus]["reviewed_at"]) < instant(first)
            and consensus not in refs,
            "LATE_CONSENSUS",
        )
    else:
        check(consensus is None, "NO_BASELINE")
    for k in ("major", "expiration", "is_backfill"):
        check(type(job.get(k, False)) is bool, "EVENT_FLAGS")
    tier = reports[0]["credibility"]
    return dict(
        event_id=event_id,
        parent_event_id=parent,
        symbols=[symbol],
        type=kind,
        document_ref=ref(job["document_id"]),
        window_ref=job["window_ref"],
        first_day=first_day,
        first_known_at=known,
        first_published_at=first,
        session_type=session,
        available_at=job["reviewed_at"],
        assessed_at=job.get("source_reviewed_at", job["reviewed_at"]),
        assessment_visible_at=job["reviewed_at"],
        source_tier=tier,
        credibility=overlay()["credibility"][tier],
        source_ref=refs[0],
        article_refs=refs,
        reason=job["reason"],
        surprise=surprise,
        consensus_ref=consensus,
        major=job.get("major", False),
        expiration=job.get("expiration", False),
        is_backfill=job.get("is_backfill", False),
        assessment_ref=job["ref"],
        current=job["current"],
        _retired=job.get("support_retired_at"),
        _replaces=job.get("replaces_assessment"),
        _voted=min((v["at"] for v in job["ballots"]), key=instant),
        **_poll(job, reports),
    )


def _consolidate(rows, timeline):
    """Retain all reporting paths. An explicit correction cannot reset event age."""
    first = rows[0]
    versions, seen, current = [], set(), {}
    for item in rows:
        primary = timeline[item["source_ref"]]
        origin = primary["channel"], primary["article_id"]
        check(
            instant(item["first_published_at"]) >= instant(first["first_published_at"]),
            "EVENT_ORIGIN_CONFLICT",
        )
        known = current.get(origin)
        if known and known["source_ref"] == item["source_ref"]:
            # A previously verified secondary source or consensus was withdrawn.
            # Reassessment requires an explicit predecessor and fresh ballots.
            reverified = (
                known.get("_retired")
                and item["_replaces"] == known["assessment_ref"]
                and instant(known["_retired"]) <= instant(item["_voted"])
            )
            check(
                reverified
                or (known["direction"], known["intensity"], known["surprise"])
                == (item["direction"], item["intensity"], item["surprise"]),
                "REUSED_EVENT_VERSION",
            )
        elif known:
            check(timeline[known["source_ref"]]["revision"] < primary["revision"], "STALE_EVENT")
        seen.update(item["article_refs"])
        current[origin] = item
        tier = min(_TIERS.index(r["source_tier"]) for r in current.values())
        best = [r for r in current.values() if _TIERS.index(r["source_tier"]) == tier]
        lead = max(best, key=lambda r: (instant(r["available_at"]), r["assessment_ref"]))
        event = dict(
            lead,
            revision=len(versions) + 1,
            available_at=item["available_at"],
            first_published_at=first["first_published_at"],
            first_known_at=first["first_known_at"],
            session_type=first["session_type"],
            first_day=first["first_day"],
            article_refs=sorted(seen),
            review_reasons=list(lead["review_reasons"]),
            prior_revision_ref=versions[-1]["version"] if versions else None,
        )
        groups = {direction_group(r["direction"]) for r in best}
        surprises = {r["surprise"] for r in best} - {"no_baseline"}
        if len(groups) > 1 or len(surprises) > 1:
            event["review_reasons"].append("same_tier_conflict")
        # "current" is a query-time projection. Later article versions must
        # not invalidate the previously issued event's immutable identity.
        live = event.pop("current")
        for private in ("_retired", "_replaces", "_voted"):
            event.pop(private, None)
        event["version"] = ref(event)
        versions.append(event)
    return versions, live


def events(jobs, timeline, companies, dates, target, previous, errors):
    groups, invalid, origins = defaultdict(list), set(), {}
    members = {r["symbol"]: r for r in companies if r["symbol"]}
    for job in jobs:
        try:
            event = _assessment(job, timeline, dates)
            symbol = event["symbols"][0]
            if symbol not in members:
                continue
            key = (symbol, event["type"], event["document_ref"])
            origin = origins.setdefault(key, event["event_id"])
            if origin != event["event_id"]:
                invalid.update([origin, event["event_id"]])
                errors["EVENT_WINDOW_CONFLICT"] += 1
            groups[event["event_id"]].append(event)
        except ERRORS:
            errors["EVENT_INVALID"] += 1

    prior = {r["event_id"]: r for r in (previous or {}).get("event_ledger", [])}
    days = sorted(day for day, r in dates.items() if r["open_at"] and day <= target)
    versions, ledger, delta, eligible = [], [], [], []
    merged, backfilled = 0, 0
    for key, items in sorted(groups.items()):
        if key in invalid:
            continue
        try:
            history, live = _consolidate(items, timeline)
            current = history[-1]
            old = prior.get(key)
            if old:
                check(old["version"] in {h["version"] for h in history}, "EVENT_HISTORY_REWRITTEN")
            sources = {k for h in items for k in h["article_refs"]}
            merged += len(sources) - 1
            backfilled += int(current["is_backfill"])
            row = members[current["symbols"][0]]
            reasons = list(current["review_reasons"])
            if row["start"] or row["status"] != "active":
                reasons.append("inactive_or_start")
            if not live:
                reasons.append("superseded")
            if current["is_backfill"]:
                reasons.append("backfill")
            if current["first_day"] not in days[-11:]:
                reasons.append("expired_or_unavailable")
            was_seen = old and old.get("admitted", False)
            if not was_seen and current["first_day"] not in days[-3:]:
                reasons.append("late_initial_event")
            record = dict(
                current, exclusions=sorted(set(reasons)), admitted=bool(was_seen or not reasons)
            )
            if not reasons:
                eligible.append(current)
            versions.extend(history)
            ledger.append(record)
            if (
                not old
                or old["version"] != record["version"]
                or old.get("exclusions") != record["exclusions"]
            ):
                delta.append(record)
        except ERRORS:
            errors["EVENT_CHAIN_INVALID"] += 1
    if set(prior) - {e["event_id"] for e in ledger}:
        errors["EVENT_INPUT_REMOVED"] += 1
    return dict(
        events=eligible,
        event_ledger=ledger,
        event_delta=delta,
        event_versions=versions,
        merged=merged,
        backfilled=backfilled,
    )


def schedules(jobs, companies, target, errors):
    valid = {c["symbol"] for c in companies if c["status"] == "active" and not c["start"]}
    out = {}
    for job in jobs:
        try:
            symbol, day, kind = ticker(job["symbol"]), job["scheduled_day"], job["type"]
            check(
                date.fromisoformat(day).isoformat() == day
                and kind in (*_TYPES, "expiry")
                and instant(job["available_at"]).astimezone(ET).date().isoformat() <= day
                and text(job["schedule_ref"])
                and type(job.get("cancelled", False)) is bool
                and type(job.get("major", False)) is bool,
                "SCHEDULE",
            )
            if symbol in valid:
                key = symbol, job["schedule_ref"]
                out.pop(key, None)
                if day >= target and not job.get("cancelled"):
                    out[key] = dict(
                        symbol=symbol,
                        scheduled_day=day,
                        type=kind,
                        expiration=kind == "expiry",
                        major=job.get("major", False),
                        article_refs=job["article_refs"],
                        available_at=job["reviewed_at"],
                    )
        except ERRORS:
            errors["SCHEDULE_INVALID"] += 1
    return sorted(out.values(), key=lambda r: (r["scheduled_day"], r["symbol"]))


def event_priors(jobs, cutoff, errors):
    """Explicit, time-limited, independently reviewed amplitudes. No implicit 1 bp."""
    priors = {}
    for job in jobs:
        try:
            check(
                job["type"] in _TYPES
                and job["direction_group"] in ("positive", "negative", "neutral")
                and job["surprise"] in _SURPRISE
                and job["unit"] == "log_bps"
                and job["approved"] is True
                and text(job["approval_ref"])
                and instant(job["approved_at"]) <= instant(job["available_at"])
                and cutoff < instant(job["valid_until"]),
                "PRIOR_UNAPPROVED",
            )
            key = "|".join(
                [job["type"], job["direction_group"], job["surprise"], "unspecified", "unspecified"]
            )
            priors[key] = dict(
                on_bps=number(job["on_bps"], -1e6, 1e6),
                id_bps=number(job["id_bps"], -1e6, 1e6),
                available_at=job["reviewed_at"],
                source_ref=job["ref"],
                approved=True,
            )
        except ERRORS:
            errors["EVENT_PRIOR_INVALID"] += 1
    return priors
