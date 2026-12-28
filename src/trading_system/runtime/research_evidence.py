"""Skill1 provenance and Skill2 assessment. No news text generation or permissions.

The importer supplies authorized, independently reviewed records from a private
Communicate ledger. Matching a receipt here verifies linkage only, not identity.
A bare newsroom observation never becomes a reviewed direction.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta
import re

from ..core import ET, canonical, check, digest, instant
from ..events import _TIERS
from ..intake import disposition, usable_claims
from ..news_routes import APPLE, WEB, _MAGAZINES, merge_routes
from .research_archive import archive_display, archive_item
from .source_rules import subjects, count_origins, principal, independent_person, origin_keys
from .research_sources import WEB_TOPICS, _https, reference

ERRORS = (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError)
_KINDS = (
    "trend",
    "company",
    "event",
    "indicator",
    "upcoming",
    "structure",
    "weak",
    "event_prior",
    "listing",
    "directory",
)
_PUBLIC = (
    "channel",
    "title",
    "published_at",
    "published_text",
    "publisher",
    "first_seen_at",
    "body_seen_at",
    "evidence_level",
    "time_precision",
    "coverage",
    "credibility",
    "claim_type",
    "domains",
    "symbols",
    "revision",
    "updated_at",
    "article_id",
    "method",
    "first_knowable_at",
)


def text(value):
    return type(value) is str and 0 < len(value.strip()) <= 4096


def number(value, low, high):
    check(type(value) in (float, int) and low <= value <= high, "NUMBER")
    return value


def ref(row):
    return digest(canonical(row))


def packet_reference(value):
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None


def _verified(row, receipts, arrivals):
    receipt = receipts.get(ref(row))
    check(
        receipt
        and receipt["decision"] == "approved"
        and text(receipt["review_ref"])
        and text(row["by"])
        and text(receipt["reviewer"])
        and independent_person(receipt["reviewer"]) != principal(row["by"])
        and not row.get("missing_original_clock")
        and instant(receipt["available_at"]) >= instant(row["available_at"]),
        "UNVERIFIED",
    )
    original = receipt["available_at"]
    effective = max((original, arrivals[ref(row)], arrivals[ref(receipt)]), key=instant)
    return original, effective


def _claims(row):
    known = instant(row["first_knowable_at"])
    check(
        row.get("coverage") == "complete"
        and not row.get("missing_fields")
        and not row.get("observation_only")
        and not row.get("is_backfill")
        and not row.get("pending_relation")
        and not row.get("duplicate_of")
        and row["credibility"] in _TIERS
        and row["admission"] == "pending"
        and instant(row["body_seen_at"]) <= known <= instant(row["available_at"])
        and re.fullmatch("[0-9a-f]{64}", row["body_sha256"]),
        "BODY_EVIDENCE",
    )
    check(
        disposition(row["time_precision"], row["published_at"], row["evidence_level"], verified=True)
        == "evidence",
        "PUBLICATION",
    )
    # Older imported receipts can bypass the draft schema. Reject just that
    # body before it can reach any cross-article calculation or scheduled job.
    origin_keys(row)
    facts, opinions = row["facts"], row["attributed_opinions"]
    check(
        type(facts) is type(opinions) is list
        and (facts or opinions)
        and row["claim_type"] == ("mixed" if facts and opinions else "fact" if facts else "opinion")
        and text(row["summary"])
        and type(row["domains"]) is list
        and row["domains"]
        and all(text(x) for x in (*facts, *row["domains"]))
        and all(
            type(x) is dict
            and x.keys() == {"speaker", "opinion"}
            and text(x["speaker"])
            and text(x["opinion"])
            for x in opinions
        )
        and usable_claims(row),
        "CLAIM_KIND",
    )


def _check_chain(chain):
    rows = sorted(chain.values(), key=lambda r: r["revision"])
    a = rows[0]
    check(
        len(rows) == max(r["revision"] for r in rows)
        and all(
            r["revision"] == i and r["publisher"] == a["publisher"] and r["channel"] == a["channel"]
            for i, r in enumerate(rows, 1)
        ),
        "ARTICLE_REVISION",
    )
    for left, right in zip(rows, rows[1:]):
        check(instant(left["available_at"]) < instant(right["available_at"]), "REVISION_ORDER")
    for row in rows:
        check(
            type(row.get("domains", [])) is list
            and all(map(text, row.get("domains", [])))
            and type(row.get("symbols", [])) is list
            and all(map(text, row.get("symbols", []))),
            "SOURCE_TAGS",
        )
        if row["channel"] == WEB:
            _https(row["source_url"])
        if row.get("started_at"):
            check(instant(row["started_at"]) <= instant(row["first_seen_at"]), "REQUEST_CLOCK")
    return rows


def _load(records, end):
    chains, reviews, receipts, jobs = defaultdict(dict), defaultdict(dict), {}, []
    failures, errors, hash_seen, duplicates = [], Counter(), set(), 0
    archived, arrivals = {}, {}
    notices = []
    for row in records:
        try:
            # Ignore future versions *before* hashing, reading claims, or counting.
            if instant(row["available_at"]) > end:
                continue
            arrival = row["available_at"]
            if row.get("kind") in ("news", "source_gap") and "record" in row:
                check(
                    instant(row["record"]["available_at"]) <= instant(row["available_at"]),
                    "TRANSPORT_CLOCK",
                )
                row = row["record"]
            if row.get("method") == "subscription_web" and row.get("topic") == "learning":
                continue  # cited learning material never counts toward a business coverage target
            if row.get("kind") == "archive_article":
                item = archive_item(row)
                archived[item["ref"]] = item
                continue
            check(not row.get("archive_only"), "ARCHIVE_ROUTE")
            key = ref(row)
            if key not in arrivals or instant(arrival) < instant(arrivals[key]):
                arrivals[key] = (
                    arrival if instant(arrival) > instant(row["available_at"]) else row["available_at"]
                )
            if key in hash_seen:
                duplicates += 1
                continue
            hash_seen.add(key)
            kind = row.get("kind", "article")
            if kind == "edition_notice":
                check(
                    row["channel"] in (APPLE, WEB)
                    and text(row["article_id"])
                    and row["article_id"].startswith("original-")
                    and type(row["retired"]) is list
                    and all(re.fullmatch("[0-9a-f]{64}", k) for k in row["retired"]),
                    "INVALID_EDITION_NOTICE",
                )
                notices.extend((row["channel"], row["article_id"], k, key) for k in row["retired"])
                if "retired_sec" in row:
                    check(re.fullmatch("[0-9a-f]{64}", row["retired_sec"]), "INVALID_EDITION_NOTICE")
                    notices.append((row["channel"], row["article_id"], row["retired_sec"], key))
            elif kind == "verification":
                check(
                    re.fullmatch("[0-9a-f]{64}", row["source_sha256"])
                    and row["decision"] in ("approved", "rejected"),
                    "REVIEW",
                )
                reviews[row["source_sha256"]][key] = row
            elif kind in _KINDS:
                # An omitted key is a legacy direct receipt. An explicit invalid
                # key cannot become a direct receipt, even with a valid review.
                if "packet_ref" in row and not packet_reference(row["packet_ref"]):
                    errors["INVALID_PACKET_REF"] += 1
                    continue
                jobs.append(row)
            elif kind == "gap":
                check(
                    row["channel"] in (APPLE, WEB)
                    and text(row["reason"])
                    and text(row["publisher"])
                    and instant(row["observed_at"]) <= instant(row["available_at"]),
                    "GAP",
                )
                failures.append(row)
            elif kind == "article":
                check(
                    row["channel"] in (APPLE, WEB)
                    and text(row["article_id"])
                    and type(row["revision"]) is int
                    and row["revision"] > 0,
                    "ARTICLE",
                )
                chains[row["channel"], row["article_id"]][key] = row
            else:
                errors["UNKNOWN_KIND"] += 1
        except ERRORS:
            errors["RECORD_INVALID"] += 1
    withdrawn = {}
    for channel, article, target, notice in notices:
        key = (channel, article, target)
        withdrawn[key] = min(instant(arrivals[notice]), withdrawn.get(key, end))
    ids = Counter(
        r["review_ref"] for rows in reviews.values() for r in rows.values() if text(r.get("review_ref"))
    )
    for key, receipts_for_key in reviews.items():
        candidate = next(iter(receipts_for_key.values()))
        if (
            len(receipts_for_key) == 1
            and text(candidate.get("review_ref"))
            and ids[candidate["review_ref"]] == 1
        ):
            receipts[key] = candidate
        else:
            errors["CONFLICTING_REVIEWS"] += 1
    failures.sort(key=lambda r: (instant(r["observed_at"]), ref(r)))
    return (
        chains,
        receipts,
        jobs,
        failures,
        errors,
        duplicates,
        archive_display(list(archived.values())),
        arrivals,
        withdrawn,
        reviews,
    )


def _previous_notice(row, records, start, end, arrivals, reviews, chains):
    """Recover a previous restriction or supersession, never fresh support."""
    refs = row["article_refs"]
    check(type(refs) is list and refs and all(type(k) is str for k in refs), "STOP_REFS")
    keys = {ref(row), *refs}
    # A later gap, damaged edition or conflicting review can invalidate the
    # entire chain today. Reapply all receipt rules when it was first usable.
    earliest = max(
        max(instant(arrivals[k]), min(instant(arrivals[key]) for key in reviews[k])) for k in keys
    )
    attempts = {earliest}
    for chain in chains.values():
        if keys.intersection(chain):
            # A preceding edition could itself have arrived out of order.
            attempts.update(instant(arrivals[k]) for k in chain if instant(arrivals[k]) > earliest)
    for t in sorted(attempts):
        if t >= end:
            break
        _, _, origin, verified, _, _ = register(
            records, at=t.isoformat(), start=start, _recover_stops=False
        )
        match = next((x for x in verified[row["kind"]] if x["ref"] == ref(row)), None)
        if match:
            if row["kind"] == "indicator":
                from .research_market import indicators

                if not indicators([match], origin, Counter()):
                    return None
                # A previously reviewed observation sets a lower bound on
                # the period only. Drop its value and its sources completely.
                return {
                    k: match[k]
                    for k in (
                        "symbol",
                        "metric",
                        "category",
                        "scope",
                        "unit",
                        "observed_on",
                        "reviewed_at",
                        "ref",
                    )
                    if k in match
                }
            if row["kind"] == "upcoming":
                published = max(
                    (origin[k].get("updated_at") or origin[k]["published_at"] for k in refs), key=instant
                )
                return dict(match, current=False, retired_origin=published)
            source = origin[match["status_ref"]]
            return dict(
                match, current=False, retired_origin=source.get("updated_at") or source["published_at"]
            )
    return None


def register(records, *, at, start, _recover_stops=True):
    """Reconstruct the as-of edition graph before addressing references."""
    end = instant(at)
    records = tuple(records)
    chains, receipts, jobs, failures, errors, duplicates, archived, arrivals, withdrawn, reviews = _load(
        records, end
    )
    streams = {APPLE: [], WEB: []}
    retired = {}
    for (channel, _), chain in sorted(chains.items()):
        try:
            rows = _check_chain(chain)
            for pos, article in enumerate(rows):
                ident = ref(article)
                t = withdrawn.get((channel, article["article_id"], ident))
                if pos + 1 < len(rows):
                    t = min(t or end, instant(arrivals[ref(rows[pos + 1])]))
                if t:
                    retired[ident] = t
            streams[channel].append(b"\n".join(map(canonical, rows)))
        except ERRORS:
            errors["ARTICLE_CHAIN_INVALID"] += 1
    # Run the existing independent route checks once per normal batch. In
    # case one chain is corrupt, isolate that chain without losing the other.
    def merged():
        return merge_routes(
            *(b"\n".join(rows) for rows in streams.values()), cutoff=at, failures=failures
        )

    try:
        batch = merged()
    except ERRORS:
        for channel, chains_for_route in streams.items():
            kept = []
            for stream in chains_for_route:
                try:
                    merge_routes(
                        stream if channel == APPLE else b"", stream if channel == WEB else b"", cutoff=at
                    )
                    kept.append(stream)
                except ERRORS:
                    errors["ARTICLE_ROUTE_INVALID"] += 1
            streams[channel] = kept
        batch = merged()
    news, evidence, timeline = [], {}, {}
    for channel, route in batch["routes"].items():
        for entry in route["records"]:
            row, key = entry["item"], entry["ref"]
            if (channel, row["article_id"], key) in withdrawn:
                entry = dict(entry, latest=False)
            public = {k: row.get(k) for k in _PUBLIC}
            link = reference(row.get("source_url"), channel)
            if link:
                public["reference"] = link
            public.update(
                domains=row.get("domains", []),
                symbols=row.get("symbols", []),
                claim_type=row.get("claim_type", "unverified"),
            )
            public.update(
                ref=key,
                latest=entry["latest"],
                usable=False,
                observed_at=row.get("body_seen_at") or row["first_seen_at"],
                registered_at=None if row.get("missing_original_clock") else row["available_at"],
                transport_at=arrivals[key],
                available_at=None,
                status="lead" if entry["observation"] == "lead" else "pending",
            )
            if entry["observation"] == "body" and row["coverage"] == "complete":
                try:
                    _claims(row)
                    original, stamp = _verified(row, receipts, arrivals)
                    timeline[key] = dict(
                        row,
                        source_reviewed_at=original,
                        reviewed_at=stamp,
                        source_reviewer=receipts[key]["reviewer"],
                    )
                    if entry["latest"]:
                        evidence[key] = timeline[key]
                    public.update(
                        status="reviewed" if entry["latest"] else "superseded",
                        available_at=stamp,
                        usable=entry["latest"],
                        summary=row["summary"],
                        facts=row["facts"],
                        attributed_opinions=row["attributed_opinions"],
                    )
                    if row.get("source_event"):
                        public.update(source_event=row["source_event"],
                                      original_publisher=row.get("original_publisher"))
                except ERRORS:
                    errors["BODY_NOT_VERIFIED"] += 1
            public["in_window"] = instant(public["observed_at"]) >= start
            news.append(public)
    news.sort(key=lambda r: (instant(r["observed_at"]), r["ref"]), reverse=True)
    ready = defaultdict(list)

    def retired_at(keys):
        return min((retired[k] for k in keys if k in retired), default=None)

    inactive_priors = []
    for row in jobs:
        try:
            original, reviewed = _verified(row, receipts, arrivals)
            refs = row["article_refs"]
            check(
                type(refs) is list
                and refs
                and len(set(refs)) == len(refs)
                and all(
                    key in timeline
                    and instant(timeline[key]["source_reviewed_at"]) <= instant(row["available_at"])
                    for key in refs
                ),
                "SUBJECT_RECEIPTS",
            )
            subjects(row, timeline)
            statement = row["available_at"]
            if row["kind"] in ("company", "listing", "upcoming") and row.get("packet_ref"):
                receipt = receipts[ref(row)]
                check(
                    row["packet_ref"] == receipt.get("packet_ref")
                    and instant(receipt["statement_at"])
                    <= instant(receipt["packet_at"])
                    <= instant(receipt["checked_at"])
                    <= instant(row["available_at"]),
                    "STATEMENT_CLOCK",
                )
                statement = receipt["statement_at"]
            current = all(key in evidence for key in refs)
            archived_prior = (
                not current and row["kind"] == "indicator" and row.get("purpose") == "consensus"
            )
            effective = max([reviewed, *(timeline[key]["reviewed_at"] for key in refs)], key=instant)
            # A previously received stop requires positive resumption evidence.
            # A correction retires the item, not the unresolved interruption.
            retired_stop = (
                not current
                and row["kind"] in ("company", "listing")
                and row.get("symbol")
                and row.get("status") in ("halted", "delisted", "unlisted", "expired")
                and (withdrawn_on := retired_at(refs)) is not None
                and instant(effective) < withdrawn_on
            )
            if retired_stop:
                errors["NOT_REVIEWED_" + row["kind"].upper()] += 1
                destination = ready["retired_stops"]
            else:
                check(current or archived_prior or row["kind"] == "event", "SUPERSEDED")
                destination = inactive_priors if archived_prior else ready[row["kind"]]
            destination.append(
                dict(
                    row,
                    **(
                        dict(statement_at=statement)
                        if row["kind"] in ("company", "listing", "upcoming")
                        else {}
                    ),
                    source_reviewed_at=original,
                    reviewed_at=effective,
                    current=current,
                    ref=ref(row),
                    source_reviewer=receipts[ref(row)]["reviewer"],
                )
            )
        except ERRORS:
            errors["NOT_REVIEWED_" + row["kind"].upper()] += 1
            plan = row.get("kind") == "upcoming"
            stop = row.get("kind") in ("company", "listing") and row.get("status") in (
                "halted",
                "delisted",
                "unlisted",
                "expired",
            )
            measure = (
                row.get("kind") == "indicator"
                and row.get("purpose", "measurement") == "measurement"
                and row.get("scope", "security") == "security"
            )
            if _recover_stops and row.get("symbol") and (plan or stop or measure):
                try:
                    accepted = _previous_notice(row, records, start, end, arrivals, reviews, chains)
                except ERRORS:
                    accepted = None
                if accepted:
                    if plan or measure:
                        when = retired_at(row["article_refs"])
                        if when and when > instant(accepted["reviewed_at"]):
                            accepted["withdrawn_at"] = when.isoformat()
                    destination = (
                        "retired_plans" if plan else "retired_metrics" if measure else "retired_stops"
                    )
                    ready[destination].append(accepted)
    for tasks in ready.values():
        tasks.sort(key=lambda r: (instant(r["reviewed_at"]), r["ref"]))
    if ready.get("event"):
        from .source_rules import check_event_comparison
        from .research_market import indicators

        priors = indicators([*ready.get("indicator", []), *inactive_priors], timeline, Counter())
        priors.sort(key=lambda r: (instant(r["reviewed_at"]), r["ref"]))
        valid = []
        for event in ready["event"]:
            try:
                delivered = instant(event["reviewed_at"])
                # Reconstruct the active set at the assessment's own receipt.
                visible = [r for r in priors if not (t := retired_at(r["article_refs"])) or delivered < t]
                matched = check_event_comparison(event, timeline, visible)
                support = event["article_refs"] + (matched["article_refs"] if matched else [])
                retirement = retired_at(support)
                for dep in event.get("disclosure", {}).get("support", []):
                    if changed := withdrawn.get((WEB, dep["article_id"], dep["edition"])):
                        retirement = min(retirement or changed, changed)
                event["support_retired_at"] = retirement.isoformat() if retirement else None
                if retirement:
                    event["current"] = False
                valid.append(event)
            except ERRORS:
                errors["EVENT_BASELINE_NOT_VERIFIED"] += 1
        ready["event"] = valid
    # Coverage counts in the nightly window and archive totals have different
    # denominators. No historical card or fallback fills a current source gap.
    daily = [r for r in news if instant(r["observed_at"]) >= start]
    quality = dict(
        archive=batch["summary"],
        origin_archive=archived,
        duplicates=duplicates,
        routes={},
        candidate_matches=len(batch["candidate_matches"]),
        publishers=dict(Counter(r["publisher"] for r in daily)),
        failures=[],
        session_start=start.astimezone(ET).isoformat(),
        session_end=at,
    )
    for route, data in batch["routes"].items():
        rows = [r for r in daily if r["channel"] == route]
        failed = [r for r in data["failures"] if instant(r["observed_at"]) >= start]
        bodies = [r for r in rows if r["evidence_level"] == "body"]
        missing = set(WEB_TOPICS) if route == WEB else set()
        if route == APPLE:
            missing.update(_MAGAZINES)
        for r in data["records"]:
            if r["latest"] and r["observation"] == "body" and instant(r["item"]["body_seen_at"]) >= start:
                missing.discard(r["item"].get("topic") or r["item"]["publisher"].replace("’", "'"))
        # Retain every dated attempt in the intake ledger. The panel groups
        # recurring outages within this window by source and failure reason.
        groups = {}
        for item in sorted(failed, key=lambda r: instant(r["observed_at"])):
            key = (item["channel"], item["publisher"], item["reason"])
            previous = groups.get(key)
            groups[key] = dict(
                channel=key[0],
                publisher=key[1],
                reason=key[2],
                started_at=previous["started_at"] if previous else item.get("started_at"),
                observed_at=item["observed_at"],
                attempts=1 + (previous or {}).get("attempts", 0),
            )
        quality["routes"][route] = dict(
            observations=len(rows),
            bodies=len(bodies),
            leads=len(rows) - len(bodies),
            usable=sum(r["usable"] for r in rows),
            failures=len(groups),
            failed_attempts=len(failed),
            without_body=sorted(missing),
            sha256=data["sha256"],
        )
        quality["failures"].extend(groups.values())
    return news, evidence, timeline, ready, quality, errors


def direction_start(at, weeks):
    """S10. Include the observation date in the New York calendar window."""
    return (instant(at).astimezone(ET) - timedelta(days=7 * weeks - 1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )


def trend_analysis(evidence, jobs, at, weeks, errors):
    """Rank explicitly assessed hypotheses; unsupported categories remain leads."""
    begin = direction_start(at, weeks)
    by_category, current = defaultdict(list), {}
    for key, row in evidence.items():
        if instant(row["published_at"]) >= begin:
            for category in row["domains"]:
                by_category[category].append(key)
    for job in jobs:
        try:
            if instant(job["available_at"]) < begin:
                continue
            cat = job["category"]
            refs = job["article_refs"]
            check(text(cat) and all(k in by_category[cat] for k in refs), "TREND_SCOPE")
            names = ("sector", "subsector", "logic", "demand_scale", "expected_window")
            proposal = {name: job[name] for name in names}
            check(
                all(map(text, proposal.values()))
                and job["duration"] in ("short_term", "structural")
                and job["topic"]
                in ("macro", "technology", "demand_gap", "emerging_hotspot", "current_hotspot", "other"),
                "TREND",
            )
            for name in ("drivers", "falsifiers"):
                check(type(job[name]) is list and job[name] and all(map(text, job[name])), "DRIVERS")
                proposal[name] = job[name]
            for name in ("impact", "probability", "confidence"):
                proposal[name] = number(job[name], 0, 1)
            distinct = count_origins(evidence[k] for k in refs)
            if distinct < 2:
                errors["TREND_CROSSCHECK"] += 1
                continue
            proposal.update(
                category=cat,
                article_refs=refs,
                duration=job["duration"],
                topic=job["topic"],
                available_at=job["reviewed_at"],
                publisher_count=distinct,
                ref=job["ref"],
                assessed=True,
            )
            current[cat, job["subsector"], job["duration"]] = proposal
        except ERRORS:
            errors["TREND_INVALID"] += 1
    rows = sorted(
        current.values(),
        key=lambda r: (-r["impact"], -r["probability"], -r["confidence"], r["category"], r["ref"]),
    )
    for i, row in enumerate(rows, 1):
        row["rank"] = i
    return rows, [
        dict(
            category=category,
            article_refs=sorted(refs),
            publisher_count=count_origins(evidence[k] for k in refs),
            status="needs_assessment",
        )
        for category, refs in sorted(by_category.items())
        if not any(r["category"] == category for r in rows)
    ]


def metric_trends(metrics, evidence, at, weeks, policy, errors):
    """Cross-checked period-over-period demand measures, not a price forecast.

    A value is usable only when independent publications corroborate that
    measurement and unit. Overlapping quotations never create extra periods.
    """
    begin = direction_start(at, weeks).date().isoformat()
    series = defaultdict(lambda: defaultdict(list))
    for row in metrics:
        if (
            row.get("purpose", "measurement") != "measurement"
            or row["observed_on"] < begin
            or row.get("metric_type")
            not in (
                "demand",
                "adoption",
                "shortage",
                "incidents",
            )
        ):
            continue
        if not all(text(row.get(k)) for k in ("sector", "subsector", "period")):
            continue
        key = tuple(
            row[k]
            for k in (
                "category",
                "sector",
                "subsector",
                "metric",
                "unit",
                "symbol",
                "period",
                "metric_type",
            )
        )
        series[key][row["observed_on"]].append(row)
    results = []
    for (cat, sector, sub, metric, unit, scope, period_name, kind), groups in sorted(series.items()):
        values, sources = [], set()
        for day, rows in sorted(groups.items()):
            refs = {r for item in rows for r in item["article_refs"]}
            if len({r["value"] for r in rows}) != 1:
                errors["INDICATOR_CONFLICT"] += 1
                continue
            if count_origins(evidence[r] for r in refs) < 2:
                continue
            values.append((day, rows[0]["value"]))
            sources.update(refs)
        if len(values) < 3 or any(v < 0 for _, v in values) or not values[0][1]:
            continue
        n = len(values) - 1
        advancing = sum(right[1] > left[1] for left, right in zip(values, values[1:]))
        probability = (advancing + policy.trend_prior) / (n + 2 * policy.trend_prior)
        change = values[-1][1] / values[0][1] - 1
        if change <= 0 or probability <= 0.5:
            continue
        item = dict(
            category=cat,
            sector=sector,
            subsector=sub,
            topic="demand_gap" if kind == "shortage" else "current_hotspot",
            duration="short_term",
            expected_window="下一个" + period_name,
            demand_scale=f"{values[-1][1]:g} {unit}",
            scope=scope,
            logic=f"{metric} 在 {n} 次可比观测中上升 {advancing} 次，首末变化 {change:.2%}。",
            drivers=[metric],
            falsifiers=[f"下一期同口径 {metric} 未高于 {values[-1][1]:g} {unit}"],
            impact=change / (1 + change),
            probability=probability,
            confidence=n / (n + policy.confidence_strength),
            observations=len(values),
            method="已核指标上升频率，经对称 Beta 先验收缩，未校准",
            assessed=True,
            article_refs=sorted(sources),
            available_at=max((r["reviewed_at"] for rr in groups.values() for r in rr), key=instant),
        )
        item["ref"] = ref(item)
        results.append(item)
    return results
