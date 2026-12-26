"""Receive public Web Search index results. Do not open pages, admit facts or run a model."""
from __future__ import annotations

import re
from collections import defaultdict
from urllib.parse import unquote

from ..core import canonical, check, decode, digest, instant
from ..news_routes import WEB
from . import research_sources as sources
from .brief_material import read_private
from .integrity import require_environment
from .source_rules import publisher

LEADS = ("web_search", "subscription_web", "sec_submissions", "issuer_feed")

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
    # Never downgrade credential, unsafe path or external-host failures to
    # unlinked headlines. Ordinary result parameters and translated paths
    # may leave a title, but the original link is never reassembled for display.
    try:
        path = unquote(parsed.path, errors="strict")
        query = unquote(parsed.query, errors="strict")
    except UnicodeError:
        return None, "SEARCH_SITE_MISMATCH"
    simple = "".join("x" if not c.isascii() and c.isprintable() else c for c in path)
    if not sources.reference("https://" + host + simple) or re.search(
        r"(?:^|[&;])[^&;=]*(?:token|auth|password|session|secret|signature|key|cookie|credential|email|login)[^&;=]*=",
        query,
        re.I,
    ):
        return None, "SEARCH_SITE_MISMATCH"
    link = sources.reference(hit["url"])
    return link, None if link else "NO_DIRECT_LINK"


def _save(feed, record, at):
    envelope = dict(kind="news", record=record, available_at=at, upstream_at=record["available_at"])
    if feed.book.mode == "fixture":
        envelope["fixture"] = True
    feed.put(envelope, received=at)


class _WebLeads:
    """Resolve the original handoff by URL and title. A host alone is not a publisher."""

    def __init__(self, feed, at):
        self.ids = defaultdict(set)
        self.pages = defaultdict(dict)
        for _, row in feed.envelopes("news", at):
            if row.get("channel") == WEB and row.get("kind", "article") == "article":
                self.note(digest(canonical(row)), row)

    def note(self, key, row):
        if isinstance(row.get("article_id"), str):
            self.ids[row["article_id"]].add(key)
        if isinstance(row.get("source_url"), str):
            self.pages[row["source_url"]][key] = row

    def find(self, candidate):
        """Return the unique prior reference, None for a new lead, or reject a conflict."""
        page = self.pages[candidate["source_url"]]
        found = [
            (key, r)
            for key, r in page.items()
            if r.get("title") == candidate["title"] and r.get("method") != "reviewed_original"
        ]
        if len(found) > 1:
            raise ValueError("SEARCH_ID_CONFLICT")
        key, original = found[0] if found else (None, candidate)
        check(
            original.get("method") in LEADS
            and original.get("admission") == "lead"
            and not original.get("archive_only")
            and not original.get("is_backfill")
            and not original.get("body_seen_at")
            and type(original.get("revision")) is int
            and original["revision"] == 1
            and isinstance(original.get("article_id"), str)
            and self.ids[original["article_id"]] == ({key} if key else set())
            and self.ids[candidate["article_id"]] <= ({key} if key else set())
            and all(
                original.get(k) == candidate[k]
                for k in ("source_url", "title", "locator", "coverage", "evidence_level")
            ),
            "SEARCH_ID_CONFLICT",
        )
        who = publisher(original.get("publisher"))
        for other in page.values():
            if other.get("method") == "reviewed_original" or (
                not found and other.get("admission") == "lead"
            ):
                check(publisher(other.get("publisher")) == who, "SEARCH_ID_CONFLICT")
        return key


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
        seen = _WebLeads(feed, at)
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
                key = digest(canonical(candidate))
                try:
                    lead = seen.find(candidate)
                except ValueError:
                    result.append(dict(reason="SEARCH_ID_CONFLICT", proof=key))
                    continue
                added = lead is None
                if added:
                    _save(feed, candidate, at)
                    lead = key
                    seen.note(lead, candidate)
                    rows.append(lead)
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
                path_rules=2,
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


def _legacy_titles(book, receipt):
    """Old receipts included no URL for unlinked headlines. Check the matching
    original private bytes or leave these headlines undisclosed.
    """
    folder = book.root.parent / "inbox"
    if folder.is_symlink() or not folder.is_dir():
        return set()
    try:
        for path in folder.glob("*" + SUFFIX):
            try:
                raw = read_private(path, limit=1024 * 1024, cutoff=receipt["at"])
                if digest(raw) != receipt.get("original"):
                    continue
                batch = decode(raw)
                if digest(canonical(batch)) != receipt["batch"]:
                    continue
                allowed = set()
                for reply in batch["replies"]:
                    hosts = _request(reply, receipt["at"])
                    for hit in reply["hits"]:
                        if _hit(hit, hosts)[1] == "NO_DIRECT_LINK":
                            allowed.add((reply["topic"], digest(canonical(hit)), hit["title"]))
                return allowed
            except (KeyError, TypeError, ValueError, OverflowError, OSError, RecursionError):
                continue
    except OSError:
        pass
    return set()


def visible_news(news):
    """Suppress protected paths when serving snapshots written before path checks."""
    for row in news:
        if row.get("method") in LEADS and row.get("channel") == WEB and row.get("status") == "lead":
            existing = row.get("reference")
            if not existing or sources.reference(existing.get("url")) != existing:
                row = dict(row, title="受限网址，未展示索引标题")
                for field in ("reference", "source_url", "locator"):
                    row.pop(field, None)
        yield row


def visible_notes(notes):
    """Keep the original item numbers without copying notes on restricted URLs."""
    for note in notes:
        items = note.get("items", [])
        hidden = {i for i, item in enumerate(items) if not sources.reference(item.get("url"))}
        if not hidden:
            yield note
            continue
        visible = {k: note[k] for k in ("at", "role", "usable", "status", "drafts") if k in note}
        for name in ("items", "checks"):
            visible[name] = [
                dict(status="restricted") if i in hidden else x for i, x in enumerate(note.get(name, []))
            ]
        visible["restricted_count"] = len(hidden)
        yield visible


def display(book, at, news):
    """Resolve only matching visible headlines; unverified text stays out of model inputs."""
    receipt = book.latest(TOPIC, at)
    if not receipt or book.mode == "replay":
        return None
    visible = {
        row["ref"]: row for row in news if row.get("method") in LEADS and row.get("channel") == WEB
    }
    legacy = receipt.get("path_rules") != 2
    allowed = (
        _legacy_titles(book, receipt)
        if legacy
        and any(h.get("reason") == "NO_DIRECT_LINK" for p in receipt["topics"] for h in p["links"])
        else set()
    )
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
                and sources.reference(row["reference"].get("url")) == row["reference"]
                and row["status"] == "lead"
                and row["latest"]
                and not row["usable"]
            ):
                results.append(
                    dict(
                        lead=lead,
                        added=hit["added"],
                        reference=row["reference"],
                        in_window=row.get("in_window") is True,
                        method=row.get("method"),
                        publisher=row["publisher"],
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
                if hit.get("reason") == "NO_DIRECT_LINK"
                and hit.get("title")
                and (not legacy or (topic, hit.get("proof"), hit["title"]) in allowed)
            ],
        )
    return dict(
        at=receipt["at"],
        path_rules=2,
        batch=receipt["batch"],
        attempted=len(by),
        hits=sum(x["hits"] for x in by.values()),
        unique=receipt["unique"],
        added=receipt["added"],
        visible=len(used),
        current=sum(visible[k].get("in_window") is True for k in used),
        topics=[by.get(t, dict(topic=t, status="not_requested")) for t in sources.WEB_TOPICS],
    )
