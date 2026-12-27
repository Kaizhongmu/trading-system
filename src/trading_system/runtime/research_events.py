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
from .source_rules import subjects, blind, principal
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
    if any(any(k in v for k in ("poll", "seat", "receipt")) for v in votes):
        check(
            all(text(v["receipt"]) and text(v["poll"]) and type(v["seat"]) is int for v in votes)
            and len({v["poll"] for v in votes}) == 1
            and len({principal(v["receipt"]) for v in votes}) == 3
            and {v["seat"] for v in votes} == {1, 2, 3},
            "BALLOT_BINDING",
        )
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


def _vote_keys(votes):
    """A judge cannot cast two votes on one story at the same instant.

    Legacy imports had no receipt. Use the same normalized identity and UTC
    instant on both paths so adding fields does not mint a second vote.
    """
    for vote in votes:
        yield ref(["judge_at", principal(vote["judge"]), instant(vote["at"]).isoformat()])
        if vote.get("receipt"):
            yield ref(["receipt", principal(vote["receipt"])])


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
    if job.get("replaces_assessment") is not None:
        check(text(job["replaces_assessment"]), "INVALID_EVENT_REPLACEMENT")
    direct = all(symbol in r["symbols"] for r in reports)
    from .sec_events import reviewed

    ratings = _poll(job, reports)
    poll = job["ballots"][0].get("poll")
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
        relation="direct" if direct else "transmitted",
        transmission=job.get("transmission") if not direct else None,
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
        _witnesses=tuple(_vote_keys(job["ballots"])),
        _poll_id=principal(poll) if poll else None,
        _voted=min((v["at"] for v in job["ballots"]), key=instant),
        **ratings,
        **reviewed(job, history),
    )


def _retired_by(row, stamp):
    return bool(row.get("_retired") and instant(row["_retired"]) <= stamp)


def _successor_valid(known, item, timeline):
    """Compare against what was withdrawn by the incoming assessment's own clock."""
    cutoff = instant(item["available_at"])
    if _retired_by(item, cutoff):
        return False
    if not known:
        return True
    prior = timeline[known["source_ref"]]
    source = timeline[item["source_ref"]]
    same = known["source_ref"] == item["source_ref"]
    if _retired_by(known, cutoff):
        # A newly reviewed primary edition is itself a verifiable link. If the
        # primary was reused, the replacement must instead identify its predecessor.
        linked = (
            not same
            and source["article_id"] == prior["article_id"]
            and source["channel"] == prior["channel"]
            and prior["revision"] < source["revision"]
        )
        if not linked and item["_replaces"] != known["assessment_ref"]:
            return False
        if instant(item["_voted"]) <= instant(known["_retired"]):
            return False
    elif same:
        # Re-sending the same material cannot extend a live ten-minute window.
        if set(item["article_refs"]) == set(known["article_refs"]):
            return False
        if any(known[k] != item[k] for k in ("direction", "intensity", "surprise")):
            return False
    elif prior["article_id"] == source["article_id"] and prior["channel"] == source["channel"]:
        return prior["revision"] < source["revision"]
    return True


def _consolidate(rows, timeline, errors):
    """Make one immutable revision at each accepted receipt. Never merge attribution roles."""
    versions, seen, current, first = [], set(), {}, {}
    ambiguous = set()
    accepted = {}
    # An event can change primary, add a source, withdraw, and later revert to
    # an earlier edition. Single-use identifiers belong to the whole history.
    polls, witnesses, replaced = set(), set(), set()
    for item in rows:
        poll = item["_poll_id"]
        if (polls and not poll) or poll in polls or not witnesses.isdisjoint(item["_witnesses"]):
            errors["STALE_EVENT_ASSESSMENT"] += 1
            continue
        primary = timeline[item["source_ref"]]
        role = item["relation"]
        origin = role, primary["channel"], primary["article_id"]
        known = current.get(origin)
        predecessor = item["_replaces"]
        if predecessor:
            # Do not let a citation to some earlier version bypass the active predecessor.
            prev = accepted.get(predecessor)
            if not prev or predecessor in replaced or known and prev != known:
                errors["INVALID_EVENT_REPLACEMENT"] += 1
                continue
            known = prev
        if not _successor_valid(known, item, timeline):
            errors["STALE_EVENT_ASSESSMENT"] += 1
            continue
        t = instant(item["available_at"])
        # Changing the primary source of the same story cannot revive old votes.
        expired = [v for v in current.values() if _retired_by(v, t)]
        if not known and any(set(v["article_refs"]) & set(item["article_refs"]) for v in expired):
            errors["INVALID_EVENT_REPLACEMENT"] += 1
            continue
        if any(
            instant(item["_voted"]) <= instant(v["_retired"]) and v["source_ref"] in item["article_refs"]
            for v in expired
        ):
            errors["STALE_EVENT_ASSESSMENT"] += 1
            continue
        if poll:
            polls.add(poll)
        witnesses.update(item["_witnesses"])
        if known:
            replaced.add(known["assessment_ref"])
        accepted[item["assessment_ref"]] = item
        first.setdefault(role, item)
        if instant(item["first_published_at"]) < instant(first[role]["first_published_at"]):
            ambiguous.add(role)
        # Genuine new votes remain part of the audit trail. Reshuffling only
        # previously accepted citations cannot restart an expired shock.
        unchanged = item.pop("_same_text", False)
        if versions and (
            unchanged or (set(item["article_refs"]) <= seen and not (known and _retired_by(known, t)))
        ):
            last = versions[-1]
            item["major_since"] = last.get("major_since", last["assessed_at"])
        seen.update(item["article_refs"])
        current[origin] = item
        available = [r for r in current.values() if not _retired_by(r, t)]
        roles = {r["relation"] for r in available}
        selected = "direct" if "direct" in roles else "transmitted"
        pool = [r for r in available if r["relation"] == selected]
        tier = min(_TIERS.index(r["source_tier"]) for r in pool)
        best = [r for r in pool if _TIERS.index(r["source_tier"]) == tier]
        lead = max(best, key=lambda r: (instant(r["available_at"]), r["assessment_ref"]))
        source = first[selected]
        event = dict(
            lead,
            revision=len(versions) + 1,
            available_at=item["available_at"],
            first_published_at=source["first_published_at"],
            first_known_at=source["first_known_at"],
            session_type=source["session_type"],
            first_day=source["first_day"],
            article_refs=sorted(seen),
            review_reasons=list(lead["review_reasons"]),
            prior_revision_ref=versions[-1]["version"] if versions else None,
        )
        if len(roles) > 1:
            event["review_reasons"].append("direct_transmission_conflict")
        if len(roles) > 1 or selected in ambiguous:
            fields = (
                "relation",
                "transmission",
                "first_published_at",
                "first_known_at",
                "session_type",
                "first_day",
                "source_tier",
                "source_ref",
                "article_refs",
                "assessment_ref",
                "available_at",
            )
            event["attributions"] = [
                {k: v[k] for k in fields}
                for v in sorted(accepted.values(), key=lambda r: (r["relation"], r["assessment_ref"]))
            ]
        if selected in ambiguous:
            event["review_reasons"].append("origin_clock_conflict")
        groups = {direction_group(r["direction"]) for r in best}
        surprises = {r["surprise"] for r in best} - {"no_baseline"}
        if len(groups) > 1 or len(surprises) > 1:
            event["review_reasons"].append("same_tier_conflict")
        live = event.pop("current")
        for key in ("_retired", "_replaces", "_voted", "_witnesses", "_poll_id"):
            event.pop(key, None)
        event["version"] = ref(event)
        versions.append(event)
    return versions, live if versions else False


def _editions(row, timeline):
    return {
        (source["channel"], source["article_id"]): source
        for source in (timeline[r] for r in row["article_refs"])
    }


def _supersedes(earlier, later, timeline):
    """A conflict clears only after the same sources publish and review changed text."""
    if (
        earlier["event_id"] != later["event_id"]
        or not _retired_by(earlier, instant(later["_voted"]))
        or instant(later["_voted"]) <= instant(earlier["_retired"])
        or (earlier["_poll_id"] and later["_poll_id"] in (None, earlier["_poll_id"]))
        or not set(earlier["_witnesses"]).isdisjoint(later["_witnesses"])
    ):
        return False
    old, new = _editions(earlier, timeline), _editions(later, timeline)
    return old.keys() == new.keys() and all(
        new[k]["revision"] > v["revision"] and new[k]["body_sha256"] != v["body_sha256"]
        for k, v in old.items()
    )


def _bodies(row, timeline):
    return {timeline[k]["body_sha256"] for k in row["article_refs"]}


def _reprint_receipts(copies, history, sources, timeline, errors):
    """Keep every receipt. An obsolete conflict never rewrites its earlier snapshot."""
    accepted = {item["assessment_ref"]: item for item in history}
    receipts, pending = [], []
    for original, copy in copies:
        # Either channel can deliver a correction first. Until the original
        # publication has reviewed the same text, the alias stays on hold.
        bodies = _bodies(copy, timeline)
        if not bodies <= _bodies(original, timeline):
            match = next(
                (
                    v
                    for v in sources
                    if v["assessment_ref"] in accepted
                    and bodies <= _bodies(v, timeline)
                    and _supersedes(original, v, timeline)
                ),
                None,
            )
            if match:
                original = match
        reviewed = accepted.get(original["assessment_ref"])
        reason = (
            _unconfirmed_reprint(reviewed or original, copy)
            if bodies <= _bodies(original, timeline)
            else "reprint_conflict"
        )
        receipt = dict(
            assessment=copy["assessment_ref"],
            proposed_event=copy["event_id"],
            article_refs=copy["article_refs"],
            available_at=copy["available_at"],
            source_tier=copy["source_tier"],
            conflict=reason,
        )
        receipts.append(receipt)
        if reason:
            pending.append((original, copy, receipt))
        elif reviewed:
            for prior, disputed, old in pending:
                if (
                    "resolved_at" not in old
                    and _supersedes(prior, original, timeline)
                    and _supersedes(disputed, copy, timeline)
                ):
                    old["resolved_at"] = max(original["available_at"], copy["available_at"], key=instant)
    active = [r["conflict"] for r in receipts if r["conflict"] and "resolved_at" not in r]
    if active:
        errors["EVENT_REPRINT_CONFLICT"] += len(active)
    return receipts, active


def _unconfirmed_reprint(original, followup):
    """An exact text match removes independence, not the need to verify identity."""
    if (
        instant(followup["first_published_at"]) < instant(original["first_published_at"])
        or instant(followup["first_known_at"]) < instant(original["first_known_at"])
        or original["window_ref"] != followup["window_ref"]
    ):
        return "origin_clock_conflict"
    if original["relation"] != followup["relation"]:
        return "direct_transmission_conflict"
    if any(
        original[k] != followup[k]
        for k in (
            "direction",
            "intensity",
            "surprise",
            "major",
            "expiration",
            "is_backfill",
            "transmission",
            "review_reasons",
        )
    ):
        return "reprint_conflict"
    return None


def _same_source_review(rows, original, event, timeline, editions):
    """Route genuine re-votes and corrections through the existing succession checks."""
    refs = {k for prior in rows for k in prior["article_refs"]}
    if set(event["article_refs"]) <= refs:
        return True
    new, old = _editions(event, timeline), _editions(original, timeline)
    if new.keys() != old.keys():
        return False
    revised = [(k, source) for k, source in new.items() if source["revision"] > old[k]["revision"]]
    if not revised:
        return False
    # A -> B -> A changes the article. A -> A changes only its edition.
    if any(
        editions.get((*k, s["revision"] - 1), s["body_sha256"]) != s["body_sha256"] for k, s in revised
    ):
        return True
    if _unconfirmed_reprint(original, event):
        return False
    event["_same_text"] = True
    return True


def events(jobs, timeline, companies, dates, target, previous, errors):
    groups, invalid, origins = defaultdict(list), set(), {}
    seen_text, copies, reprints, aliases = defaultdict(dict), defaultdict(list), {}, {}
    editions = {
        (r["channel"], r["article_id"], r["revision"]): r["body_sha256"] for r in timeline.values()
    }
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
            # register() orders reviews by their actual arrival. A new URL,
            # channel or proposed document ID must not create another event
            # from the very same evidence, or restart the ten-minute flag.
            # Do not infer equivalence from a title, opinion or shared topic.
            sources = _editions(event, timeline)
            alias = event["event_id"], frozenset(sources)
            if alias in aliases:
                first = aliases[alias]
                copies[first["event_id"]].append((first, event))
                continue
            bodies = _bodies(event, timeline)
            seen = seen_text[symbol, event["type"]]
            if bodies and bodies <= seen.keys():
                # Dropping citations, including the original primary, adds no new evidence.
                owners = {seen[b]["event_id"]: seen[b] for b in sorted(bodies)}
                original = owners.get(event["event_id"])
                if (
                    not original
                    or len(owners) != 1
                    or not _same_source_review(
                        groups[event["event_id"]], original, event, timeline, editions
                    )
                ):
                    for owner, first in owners.items():
                        copies[owner].append((first, event))
                        if len(owners) == 1 and first["source_ref"] not in event["article_refs"]:
                            aliases[alias] = first
                    continue
            for body in bodies:
                if body not in seen or seen[body]["event_id"] == event["event_id"]:
                    seen[body] = event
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
            history, live = _consolidate(items, timeline, errors)
            if not history:
                continue
            current = history[-1]
            old = prior.get(key)
            if old:
                check(old["version"] in {h["version"] for h in history}, "EVENT_HISTORY_REWRITTEN")
            sources = set(current["article_refs"])
            merged += len(sources) - 1
            backfilled += int(current["is_backfill"])
            row = members[current["symbols"][0]]
            reasons = list(current["review_reasons"])
            if key in copies:
                reprints[key], issues = _reprint_receipts(copies[key], history, items, timeline, errors)
                reasons.extend(issues)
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
        **(dict(event_reprints=dict(reprints)) if reprints else {}),
    )


def schedules(jobs, companies, target, errors, *, evidence=None, decisions=None):
    """Apply announcements by source edition and draft time, never approval order."""
    valid = {c["symbol"] for c in companies if c["status"] == "active" and not c["start"]}
    groups = defaultdict(list)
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
            if symbol not in valid:
                continue
            declared = instant(job.get("statement_at") or job["available_at"])
            edition = declared
            if job.get("current") is False:
                edition = instant(job["retired_origin"])
            elif evidence is not None:
                edition = max(
                    instant(evidence[k].get("updated_at") or evidence[k]["published_at"])
                    for k in job["article_refs"]
                )
            groups[symbol, job["schedule_ref"]].append(((edition, declared), job))
        except ERRORS:
            errors["SCHEDULE_INVALID"] += 1

    out = []
    for (symbol, key), rows in sorted(groups.items()):
        times = max(t for t, _ in rows)
        active = [v for t, v in rows if t == times]
        if max(v["scheduled_day"] for v in active) < target:
            continue
        versions = {
            (v["scheduled_day"], v["type"], v.get("major", False), v.get("cancelled", False))
            for v in active
        }
        refs = sorted({k for v in active for k in v["article_refs"]})
        when = max((v["reviewed_at"] for v in active), key=instant)
        detail = dict(
            symbol=symbol,
            schedule_ref=key,
            article_refs=refs,
            available_at=when,
            source_at=times[0].isoformat(),
            statement_at=times[1].isoformat(),
        )
        if any(v.get("current") is False for v in active):
            # An earlier plan cannot be reinstated by loss of the newer
            # document. Wait for a fresh notice on the same subject.
            errors["SCHEDULE_WITHDRAWN"] += 1
            if decisions is not None:
                clocks = [v.get("withdrawn_at") for v in active if v.get("current") is False]
                if all(clocks):
                    detail["withdrawn_at"] = min(clocks, key=instant)
                decisions.append(dict(detail, state="withdrawn"))
            continue
        if len(versions) > 1:
            errors["SCHEDULE_CONFLICT"] += 1
            if decisions is not None:
                decisions.append(dict(detail, state="conflict"))
            continue
        day, kind, major, cancelled = next(iter(versions))
        plan = dict(detail, scheduled_day=day, type=kind, expiration=kind == "expiry", major=major)
        if not cancelled:
            out.append(plan)
        if decisions is not None:
            decisions.append(dict(plan, state="cancelled" if cancelled else "scheduled"))
    return sorted(out, key=lambda r: (r["scheduled_day"], r["symbol"], r["schedule_ref"]))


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
