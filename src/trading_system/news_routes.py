"""Local review of two raw JSONL streams. No publication, clocks or network I/O."""
from __future__ import annotations

from collections import defaultdict
from urllib.parse import urlsplit

from .core import canonical, check, decode, digest, instant
from .events import _TIERS
from .intake import disposition, publication_order


APPLE, WEB = "Apple News", "Web Search"
_MAGAZINES = ("Forbes", "Barron's", "Bloomberg", "Yahoo Finance", "Reuters",
              "MarketWatch", "The Wall Street Journal")
_SECONDARY = ("syndication", "syndication_unverified")


def _text(s):
    return type(s) is str and bool(s.strip())


def _observe(raw, channel, end, line):
    item = decode(raw)
    check(item.get("channel") == channel and all(_text(item.get(k)) for k in
          ("article_id", "publisher", "title", "locator", "credibility")), "ROUTE_ID")
    publisher = item["publisher"].replace("’", "'")
    if channel == APPLE:
        check(publisher in _MAGAZINES, "ROUTE_MAGAZINE")
    else:
        url = item.get("source_url")
        check(_text(url) and urlsplit(url).scheme == "https" and urlsplit(url).hostname,
              "ROUTE_URL")
    rev = item.get("revision")
    check(type(rev) is int and rev > 0 and item.get("coverage") in ("partial", "complete")
          and item.get("admission", "pending") in ("pending", "lead"), "ROUTE_STATE")
    tier = item["credibility"]
    if tier in _SECONDARY:
        tier = "secondary"
    # A trade publication is not necessarily a mainstream outlet.
    check(tier in (*_TIERS, "trade_press"), "ROUTE_CREDIBILITY")
    level = item.get("evidence_level")
    check(level in ("body", "title_or_snippet", "headline", "lead"), "ROUTE_LEVEL")
    has_body = level == "body"
    body = item.get("body_seen_at")
    check((body is not None) == has_body, "ROUTE_BODY")
    first = instant(item.get("first_seen_at"))
    last = instant(body) if has_body else first
    check(first <= last <= end, "ROUTE_TIME")
    published = item.get("published_at")
    precision = item.get("time_precision", "unknown")
    check(_text(precision), "ROUTE_PRECISION")
    if published is not None:
        check(instant(published) <= first, "FUTURE_PUBLICATION")
    if item.get("updated_at") is not None:
        revised = instant(item["updated_at"])
        check((published is None or instant(published) <= revised)
              and revised <= last, "ROUTE_UPDATE")
    if item.get("available_at") is not None:
        publication_order(dict(item, published_at=published))
        check(last <= instant(item["available_at"]) <= end, "ROUTE_AVAILABLE")
    if item.get("first_knowable_at") is not None:
        known = instant(item["first_knowable_at"])
        check(first <= known <= end and (published is None or instant(published) <= known)
              and (item.get("updated_at") is None or instant(item["updated_at"]) <= known)
              and (item.get("available_at") is None or known <= instant(item["available_at"])),
              "ROUTE_KNOWN")
    # A display label, local date, signature or indexed minute is never a first release.
    status = disposition("exact" if precision == "exact" else "unknown", published,
                         "body" if has_body else "headline")
    return dict(ref=digest(raw), line=line, item=item, tier=tier, status=status,
                observation="body" if has_body else "lead", latest=False)


def _register(raw, channel, end):
    check(type(raw) is bytes, "ROUTE_BYTES")
    records, chains = [], defaultdict(list)
    for number, data in enumerate(raw.splitlines(), 1):
        observed = _observe(data, channel, end, number)
        records.append(observed)
        chains[observed["item"]["article_id"]].append(observed)
    for chain in chains.values():
        chain.sort(key=lambda rec: rec["item"]["revision"])
        for previous, current in zip(chain, chain[1:]):
            a, b = previous["item"], current["item"]
            check(a["revision"] < b["revision"] and a["publisher"] == b["publisher"]
                  and instant(a["first_seen_at"]) <= instant(b["first_seen_at"]),
                  "ROUTE_REVISION")
        chain[-1]["latest"] = True
    return dict(sha256=digest(raw), records=records, failures=[])


def _groups(routes, bindings, verified_digest):
    # Only an independently checked original-document mapping can join routes.
    refs, sources, buckets, hints = {}, {}, defaultdict(list), defaultdict(list)
    for route in routes.values():
        for row in route["records"]:
            refs[row["ref"]] = row
            key = row["item"].get("dedup_key")
            if _text(key):
                hints[key].append(row["ref"])
    check(type(bindings) is tuple, "ROUTE_MAP")
    if bindings or verified_digest is not None:
        check(type(verified_digest) is str and verified_digest ==
              binding_digest(routes[APPLE]["sha256"], routes[WEB]["sha256"], bindings),
              "ROUTE_PIN")
    origins, editions = {}, set()
    for link in bindings:
        check(type(link) is tuple and len(link) == 3 and all(map(_text, link)), "ROUTE_LINK")
        ref, original, version = link
        check(ref in refs and ref not in sources and not refs[ref]["item"].get("pending_relation"),
              "ROUTE_REFERENCE")
        item = refs[ref]["item"]
        chain = item["channel"], item["article_id"]
        check(origins.setdefault(chain, original) == original
              and (chain, version) not in editions, "ROUTE_EDITION")
        editions.add((chain, version))
        sources[ref] = ("document", original, version)
    for ref, row in refs.items():
        buckets[sources.get(ref, ("observation", ref))].append(row)
    groups = []
    for key, rows in sorted(buckets.items()):
        # The review order is not permission to use a report. Older versions
        # and headlines cannot substitute for a current body.
        pool = [r for r in rows if r["latest"] and r["observation"] == "body"
                and r["tier"] in _TIERS]
        pool.sort(key=lambda r: (_TIERS.index(r["tier"]),
                                 instant(r["item"]["body_seen_at"]), r["ref"]))
        groups.append(dict(key=list(key), refs=sorted(r["ref"] for r in rows),
                           review_first=pool[0]["ref"] if pool else None,
                           admission="pending"))
    candidates = {k: sorted(rows) for k, rows in hints.items() if len(rows) > 1}
    return groups, candidates


def binding_digest(apple_sha256, web_sha256, bindings):
    """Preimage for the reviewer of exact source and edition equivalence."""
    return digest(canonical(["news-routes-v1", apple_sha256, web_sha256, bindings]))


def merge_routes(apple, web, *, cutoff, failures=(), bindings=(), verified_digest=None):
    """Local review packet. Retain raw channels separately. Never a business envelope."""
    end = instant(cutoff)
    routes = {APPLE: _register(apple, APPLE, end), WEB: _register(web, WEB, end)}
    check(type(failures) in (tuple, list), "ROUTE_FAILURES")
    for failure in failures:
        check(type(failure) is dict and failure.get("channel") in (APPLE, WEB)
              and all(_text(failure.get(k)) for k in ("publisher", "reason"))
              and instant(failure.get("observed_at")) <= end, "ROUTE_FAILURE")
        routes[failure["channel"]]["failures"].append(decode(canonical(failure)))
    groups, candidates = _groups(routes, bindings, verified_digest)
    summary = {}
    for channel, route in routes.items():
        rows = route["records"]
        bodies = [r for r in rows if r["observation"] == "body"]
        summary[channel] = dict(observations=len(rows), bodies=len(bodies),
                                leads=len(rows) - len(bodies), failures=len(route["failures"]),
                                partial=sum(r["item"]["coverage"] == "partial" for r in rows),
                                revisions=sum(not r["latest"] for r in rows),
                                coverage="partial" if rows else "gap")
    seen = {r["item"]["publisher"].replace("’", "'") for r in routes[APPLE]["records"]
            if r["observation"] == "body" and r["latest"]}
    summary["apple_without_body"] = sorted(set(_MAGAZINES) - seen)
    return dict(cutoff=cutoff, summary=summary, routes=routes, groups=groups,
                candidate_matches=candidates, verified_digest=verified_digest, admitted=0)
