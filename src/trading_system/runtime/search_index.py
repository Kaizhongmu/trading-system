"""Receive public Web Search index results. Do not open pages, admit facts or run a model."""
from __future__ import annotations

import re

from ..core import canonical, check, decode, digest, instant
from ..news_routes import WEB
from . import research_sources as sources
from .brief_material import read_private
from .integrity import require_environment

TOPIC = "web_search_index"
SUFFIX = ".web-search.json"
PROBLEMS = {
    "blocked": "SEARCH_BLOCKED",
    "failed": "SEARCH_FAILED",
    "empty": "NO_HITS",
    "unreadable": "SEARCH_UNREADABLE",
}


def _request(reply, at):
    check(
        type(reply) is dict
        and set(reply) == {"topic", "request", "started_at", "observed_at", "status", "hits"},
        "SEARCH_RESULT",
    )
    key = reply["topic"]
    check(key in sources.WEB_TOPICS, "PUBLIC_TOPIC")
    check(instant(reply["started_at"]) <= instant(reply["observed_at"]) <= instant(at), "SEARCH_CLOCK")
    req = reply["request"]
    check(
        type(req) is dict
        and set(req) == {"system2_search_query", "n_results", "n_tokens"}
        and type(req["system2_search_query"]) is list
        and len(req["system2_search_query"]) == 1
        and type(req["n_results"]) is int
        and 1 <= req["n_results"] <= 100
        and type(req["n_tokens"]) is int
        and 128 <= req["n_tokens"] <= 100000,
        "SEARCH_REQUEST",
    )
    (q,) = req["system2_search_query"]
    check(
        type(q) is dict
        and set(q) == {"q", "domains"}
        and type(q["q"]) is str
        and q["q"].strip()
        and len(q["q"]) <= 1500,
        "SEARCH_QUERY",
    )
    hosts = q["domains"]
    check(
        type(hosts) is list
        and hosts
        and all(
            type(h) is str and sources.reference("https://" + h + "/") and re.fullmatch("[a-z0-9.-]+", h)
            for h in hosts
        ),
        "SEARCH_SITES",
    )
    hits = reply["hits"]
    check(
        type(hits) is list
        and type(reply["status"]) is str
        and len(hits) <= req["n_results"]
        and (reply["status"] == "index" if hits else reply["status"] in PROBLEMS),
        "SEARCH_RESULT",
    )
    return hosts


def _hit(hit, hosts):
    check(
        type(hit) is dict
        and set(hit) == {"title", "url"}
        and type(hit["title"]) is str
        and 0 < len(hit["title"].strip()) <= 1500
        and type(hit["url"]) is str,
        "SEARCH_HIT",
    )
    try:
        parsed = sources._https(hit["url"])
        host = parsed.hostname
    except (TypeError, ValueError):
        return None, "SEARCH_SITE_MISMATCH"
    if (
        parsed.netloc != host
        or not sources.reference("https://" + host + "/")
        or not any(host == h or host.endswith("." + h) for h in hosts)
    ):
        return None, "SEARCH_SITE_MISMATCH"
    link = sources.reference(hit["url"])
    return link, None if link else "NO_DIRECT_LINK"


def _save(feed, record, at):
    envelope = dict(kind="news", record=record, available_at=at, upstream_at=record["available_at"])
    if feed.book.mode == "fixture":
        envelope["fixture"] = True
    feed.put(envelope, received=at)


def _identify(feed, at):
    existing = {}
    for ready, row in feed.envelopes("news", at):
        if row.get("channel") == WEB and row.get("article_id") and row.get("revision") == 1:
            existing.setdefault(row["article_id"], {})[digest(canonical(row))] = row
    return existing


def receive(feed, path, *, clock):
    """Idempotent private handoff. The first local receipt gates all later consumers."""
    b = feed.book
    check(b.mode in ("local", "fixture") and not b.job, "SEARCH_MODE")
    raw = read_private(path, limit=1024 * 1024, cutoff=clock())
    bundle = decode(raw)
    require_environment(bundle, b.mode)
    check(
        set(bundle) - {"fixture"} == {"schema", "engine", "replies"}
        and bundle["schema"] == "web-search/1"
        and bundle["engine"] == WEB,
        "SEARCH_SCHEMA",
    )
    replies = bundle["replies"]
    check(type(replies) is list and 1 <= len(replies) <= len(sources.WEB_TOPICS), "SEARCH_TOPICS")
    at = clock()
    items = {}
    for response in replies:
        hosts = _request(response, at)
        topic = response["topic"]
        check(topic not in items, "REPEATED_TOPIC")
        items[topic] = (response, [(hit, _hit(hit, hosts)) for hit in response["hits"]])
    ref = digest(canonical(bundle))
    job = "web-search/" + ref
    if b.has(job):
        return dict(batch=ref, rows=0, status="duplicate")
    rows = []

    def work():
        seen = _identify(feed, at)
        parts = []
        unique = set()
        # Prefer the earliest observation, independent of the configured topic order.
        for response, hits in sorted(items.values(), key=lambda pair: instant(pair[0]["observed_at"])):
            topic = response["topic"]
            start, end = response["started_at"], response["observed_at"]
            result = []
            for hit, (link, reason) in hits:
                if not link:
                    entry = dict(reason=reason, proof=digest(canonical(hit)))
                    if reason == "NO_DIRECT_LINK":
                        entry["title"] = hit["title"]
                    result.append(entry)
                    continue
                # A host identifies an index result, never a verified original publisher.
                candidate = sources._lead(link["host"], hit["title"], link["url"], topic, start, end)
                matches = seen.setdefault(candidate["article_id"], {})
                lead = digest(canonical(candidate))
                if matches:
                    if len(matches) != 1:
                        result.append(dict(reason="SEARCH_ID_CONFLICT", proof=lead))
                        continue
                    lead, original = next(iter(matches.items()))
                    if (
                        original.get("method") != "web_search"
                        or original.get("admission") != "lead"
                        or any(
                            original.get(k) != candidate[k]
                            for k in (
                                "publisher",
                                "source_url",
                                "title",
                                "locator",
                                "coverage",
                                "evidence_level",
                            )
                        )
                    ):
                        result.append(dict(reason="SEARCH_ID_CONFLICT", proof=lead))
                        continue
                    added = False
                else:
                    _save(feed, candidate, at)
                    matches[lead] = candidate
                    rows.append(lead)
                    added = True
                unique.add(lead)
                result.append(dict(lead=lead, added=added))
            gaps = set(x["reason"] for x in result if "reason" in x)
            if response["status"] in PROBLEMS:
                gaps.add(PROBLEMS[response["status"]])
            for code in sorted(gaps):
                _save(feed, sources.gap(WEB, topic, code, started_at=start, observed_at=end), at)
            parts.append(
                dict(
                    topic=topic,
                    requested=response["request"],
                    started_at=start,
                    observed_at=end,
                    status=response["status"],
                    links=result,
                    gaps=sorted(gaps),
                )
            )
        b.send(
            TOPIC,
            ref,
            dict(
                batch=ref,
                original=digest(raw),
                at=at,
                topics=parts,
                unique=len(unique),
                added=len(rows),
                orders=False,
                production=False,
            ),
        )

    try:
        b.once(job, at, work)
    except ValueError as exc:
        if str(exc) != "JOB_CLOCK_CONFLICT" or not b.has(job):
            raise
        return dict(batch=ref, rows=0, status="duplicate")
    return dict(batch=ref, rows=len(rows), status="received")


def display(book, at, news):
    """Resolve only matching visible headlines; unverified text stays out of model inputs."""
    receipt = book.latest(TOPIC, at)
    if not receipt or book.mode == "replay":
        return None
    visible = {
        row["ref"]: row for row in news if row.get("method") == "web_search" and row.get("channel") == WEB
    }
    by = {}
    used = set()
    for part in receipt["topics"]:
        topic = part["topic"]
        results = []
        for hit in part["links"]:
            lead = hit.get("lead")
            row = visible.get(lead)
            if (
                row
                and row.get("reference")
                and row["status"] == "lead"
                and row["latest"]
                and not row["usable"]
            ):
                results.append(
                    dict(
                        lead=lead,
                        added=hit["added"],
                        reference=row["reference"],
                        title=row["title"],
                        first_seen=row["first_seen_at"],
                        received=row["transport_at"],
                    )
                )
                used.add(lead)
        by[topic] = dict(
            topic=topic,
            status=part["status"],
            observed_at=part["observed_at"],
            started_at=part["started_at"],
            gaps=part["gaps"],
            hits=len(part["links"]),
            results=results,
            unlinked=[
                hit["title"]
                for hit in part["links"]
                if hit.get("reason") == "NO_DIRECT_LINK" and hit.get("title")
            ],
        )
    return dict(
        at=receipt["at"],
        batch=receipt["batch"],
        attempted=len(by),
        hits=sum(x["hits"] for x in by.values()),
        unique=receipt["unique"],
        added=receipt["added"],
        visible=len(used),
        topics=[by.get(t, dict(topic=t, status="not_requested")) for t in sources.WEB_TOPICS],
    )
