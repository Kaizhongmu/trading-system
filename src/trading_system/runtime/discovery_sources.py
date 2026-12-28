"""Read-only Agent 1 coverage. Search attempts, cards and checked claims are separate units."""
from __future__ import annotations

from collections import defaultdict

from ..core import check, instant
from ..news_routes import APPLE, WEB, _MAGAZINES
from .inputs import Feed
from .research_evidence import direction_start, ref, register
from .research_sources import WEB_TOPICS
from .search_index import TOPIC


def coverage(book, at, weeks, *, registered=None):
    """Use the same register result as discovery, if supplied. Never dispatch a search.

    Web status is the last observed index request, not an assessment of its contents.
    Apple cards do not attest to a search start or to the number of desktop actions.
    Counts of reviewed versions and claims are not counts of independent events.
    """
    check(type(weeks) is int and 1 <= weeks <= 52, "FREQUENCY")
    start = direction_start(at, weeks)
    since = start.isoformat()
    records = None
    if registered is None:
        records = Feed(book).records("news", at)
        registered = register(records, at=at, start=start)
    news, evidence, _, _, quality, _ = registered
    check(instant(quality["session_start"]) == start and instant(quality["session_end"]) == instant(at),
          "DISCOVERY_WINDOW")
    current = {r["ref"]: r for r in news if r["latest"] and r["in_window"]}
    # Public register rows omit topic. Only look up that one field for already validated refs.
    topics = {key: r.get("topic") for key, r in evidence.items()}
    missing = {key for key, r in current.items() if r["channel"] == WEB and key not in topics}
    if missing:
        for item in records if records is not None else Feed(book).records("news", at):
            row = item.get("record", item)
            if isinstance(row, dict) and row.get("channel") == WEB and (key := ref(row)) in missing:
                topics[key] = row.get("topic")

    sources = defaultdict(list)
    leads = defaultdict(set)
    # A raw receipt is not an editorially reviewed article. Count its current
    # edition once, including receipt without a verified publication clock.
    from .brief_build import material_sources

    _, heads = material_sources(book, at)
    received = {r["lead"]: r for r in heads.values()
                if r["lead"] in current and start <= instant(r["body_seen_at"]) <= instant(at)
                and (not r.get("valid_until") or instant(at) < instant(r["valid_until"]))}
    for key, row in current.items():
        source = row["publisher"].replace("’", "'") if row["channel"] == APPLE else topics.get(key)
        if source not in (_MAGAZINES if row["channel"] == APPLE else WEB_TOPICS):
            continue
        sources[source].append(row)
        if not row["body_seen_at"]:
            leads[source].add(key)

    attempts = defaultdict(list)
    batches = 0
    for _, batch, _ in book.rows(TOPIC, at, after=since):
        visible = [p for p in batch["topics"] if start <= instant(p["observed_at"]) <= instant(at)]
        batches += bool(visible)
        for part in visible:
            source = part["topic"]
            attempts[source].append(part)
            for hit in part["links"]:
                row = current.get(hit.get("lead"))
                if row and row["channel"] == WEB and row["status"] == "lead":
                    leads[source].add(row["ref"])

    def summary(source):
        rows = sources[source]
        reviewed = [r for r in rows if r["usable"] and r["ref"] in evidence]
        bodies = sum(bool(r["body_seen_at"]) for r in rows)
        originals = [received[k] for k in leads[source] if k in received]
        gaps = []
        if not bodies and not originals:
            gaps.append("NO_BODY")
        elif not reviewed:
            gaps.append("NO_REVIEWED_BODY")
        if any(not r["published_at"] for r in originals):
            gaps.append("PUBLICATION_REQUIRED")
        result = dict(
            source=source, leads=len(leads[source]), bodies=bodies, reviewed=len(reviewed),
            originals=len(originals),
            facts=sum(len(r["facts"]) for r in reviewed),
            opinions=sum(len(r["attributed_opinions"]) for r in reviewed), gaps=gaps,
            last_seen_at=max((r["observed_at"] for r in rows), key=instant, default=None),
        )
        if source in WEB_TOPICS:
            parts = sorted(attempts[source], key=lambda x: instant(x["observed_at"]))
            last = parts[-1] if parts else {}
            gaps.extend(sorted({g for part in parts for g in part["gaps"]}))
            result.update(
                attempts=len(parts), status=last.get("status", "not_requested"),
                started_at=last.get("started_at"), observed_at=last.get("observed_at"),
                linked=sum("lead" in hit for hit in last.get("links", [])),
            )
        else:
            failures = [x for x in quality["failures"] if x["channel"] == APPLE
                        and x["publisher"].replace("’", "'") == source]
            if failures:
                gaps.append("APPLE_READING_FAILED")
            status = ("reviewed" if reviewed else "body" if bodies else "lead" if rows
                      else "failed" if failures else "unobserved")
            result.update(attempts=None, status=status, started_at=None, observed_at=result["last_seen_at"],
                          failed_attempts=sum(x["attempts"] for x in failures))
        return result

    web = [summary(name) for name in WEB_TOPICS]
    apple = [summary(name) for name in _MAGAZINES]
    # Try untouched topics first, then the least recently failed. Empty is a real response.
    due = [r for r in web if r["status"] not in ("index", "empty")
           or (r["status"] == "index" and not r["linked"])]
    due.sort(key=lambda r: instant(r["observed_at"]) if r["observed_at"] else start)
    return dict(
        start=since, at=at, web=web, apple=apple, batches=batches,
        received_originals=len(received), registered=len(current),
        agent1_notes=sum(row.get("role") == "agent1"
                         for _, row, _ in book.rows("research_notes", at, after=since)),
        next_topics=[r["source"] for r in due[:4]],
        unique_leads=len(set().union(*leads.values())),
        reviewed=sum(r["reviewed"] for r in web + apple),
    )
