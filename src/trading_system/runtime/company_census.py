"""Agent 2 census over a reviewed, versioned mandate, independent of the desk selection.

The independently reviewed official directory article pins the full security
to issuer map. The analyst's separate directory job classifies that exact
population against one proposal. Neither record grants source permission.
"""
from collections import Counter, defaultdict
import re

from .. import symbol_status
from ..core import ET, check, digest, instant
from ..news_routes import WEB
from .book import ticker
from .research_companies import company_analysis, listing_states
from .research_evidence import ERRORS, ref, text
from .source_rules import principal


def directory_file(key, raw, observed_at):
    """Attach an already-received file to a private original before review.

    Preserve exact bytes (including the BOM and line endings). The footer
    marks generation, never publication, independent approval or receipt.
    """
    return _read_directory(key, raw, observed_at)[0]


def _read_directory(key, raw, observed_at):
    check(key in symbol_status._HEADERS and type(raw) is bytes
          and 0 < len(raw) <= symbol_status._LIMIT, "DIRECTORY_FILE")
    generated, rows = symbol_status._directory(raw, key, instant(observed_at))
    return dict(
        source_url="https://" + symbol_status._HOST + symbol_status._PATHS[key],
        body_sha256=digest(raw), body_seen_at=observed_at,
        directory_body=raw.decode("utf-8"), directory_generated_at=generated,
    ), rows


def _screen_issue(kind, symbol, row):
    if row["Test Issue"] == "Y":
        return "TEST_ISSUE"
    if row["ETF"] == "Y":
        return "ETF"
    if row.get("NextShares") == "Y":
        return "NEXTSHARES"
    if row["Test Issue"] != "N" or row["ETF"] != "N" or row.get("NextShares", "N") != "N":
        return "UNKNOWN_FLAGS"
    if kind == "listed" and row["Financial Status"] != "N":
        return "FINANCIAL_FLAG"
    if kind == "listed" and row["Market Category"] not in ("Q", "G", "S"):
        return "UNKNOWN_MARKET"
    if kind == "other" and row["Exchange"] != "N":
        return "VENUE_REVIEW"
    if re.search(r"\b(warrants?|preferred|notes?|rights?|units?|debentures?|bonds?)\b",
                 row["Security Name"], re.I):
        return "SPECIAL_TYPE_REVIEW"
    try:
        ticker(symbol)
    except ValueError:
        return "SYMBOL_REVIEW"
    return None


def _resolve_issue(review, issue, symbol, kind, file_ref, row, job, manifest, evidence):
    """An exception is a finding in the reviewed manifest AND the directory job.

    Neither the name heuristic nor an analyst's free text is evidence. The
    official, single-security original is separately admitted by register().
    A positive finding only permits normal classification and listing checks.
    """
    key = review["source_ref"]
    source = evidence[key]
    freeze = manifest["effective_at"]
    check(
        review["trend_ref"] == job["trend_ref"] and review["effective_at"] == freeze
        and review["file_ref"] == file_ref and review["issue"] == issue
        and key in job["article_refs"] and source["symbols"] == [symbol]
        and source["channel"] == WEB and source.get("method") == "reviewed_original"
        and all(re.fullmatch("[0-9a-f]{64}", source[k]) for k in ("material_ref", "source_version"))
        and source["credibility"] == "official" and source["claim_type"] == "fact"
        and "directory_body" not in source and "directory_manifest" not in source
        and source["body_sha256"] not in {
            evidence[k]["body_sha256"] for k in (*manifest["file_refs"].values(), job["manifest_ref"])
        }
        and review["reason"] in source["facts"]
        and instant(source["body_seen_at"]) <= instant(freeze)
        and instant(source["reviewed_at"]) <= instant(evidence[job["manifest_ref"]]["available_at"])
        and principal(source["source_reviewer"]) not in {
            principal(job["by"]), principal(job["source_reviewer"])
        }
        and principal(source["by"]) != principal(job["source_reviewer"]),
        "DIRECTORY_ISSUE_EVIDENCE",
    )
    decision = review["decision"]
    if decision == "OUTSIDE_VENUE":
        check(kind == "other" and row["Exchange"] != "N", "DIRECTORY_VENUE")
    elif decision != "INELIGIBLE_INSTRUMENT":
        check(
            decision in ("common", "ADR")
            and review["exchange"] == ("Nasdaq" if kind == "listed" else "NYSE")
            and (kind == "listed" or row["Exchange"] == "N")
            and review["issuer_id"] == manifest["issuers"][symbol],
            "DIRECTORY_ISSUE_SCOPE",
        )
    return dict(symbol=symbol, issue=issue, file_ref=file_ref, source_ref=key,
                decision=decision, reason=review["reason"], reviewed_at=source["reviewed_at"])


def _verify_files(group, manifest, evidence, job):
    refs = manifest.get("file_refs")
    check(type(refs) is dict and refs.keys() == symbol_status._HEADERS.keys(), "DIRECTORY_PAIR")
    freeze = instant(manifest["effective_at"])
    # Independent manifest review pins the exact set, not just the issuer count.
    reviews = job.get("issue_reviews", [])
    check(type(reviews) is list, "DIRECTORY_ISSUE_REVIEWS")
    pending = {r["symbol"]: r for r in reviews}
    if len(pending) != len(reviews):
        group["gaps"].append("DIRECTORY_ISSUE_DUPLICATE")
        pending.clear()
    if (reviews or "issue_reviews_sha256" in manifest) and manifest.get("issue_reviews_sha256") != ref(reviews):
        group["gaps"].append("DIRECTORY_ISSUE_PIN")
        pending.clear()
    group["issue_reviews"] = {}
    seen, venues, files = set(), {}, {}
    for kind, key in refs.items():
        source = evidence[key]
        check(
            key in job["article_refs"] and key != job["manifest_ref"]
            and source["channel"] == WEB and source["credibility"] == "official"
            and source["claim_type"] == "fact"
            and principal(source["source_reviewer"]) != principal(job["by"])
            and instant(source["reviewed_at"]) <= instant(job["available_at"])
            and instant(source["body_seen_at"]) <= freeze,
            "DIRECTORY_SOURCE",
        )
        raw = source["directory_body"].encode("utf-8")
        observed = source["body_seen_at"]
        pin, rows = _read_directory(kind, raw, observed)
        check(all(source[k] == v for k, v in pin.items()), "DIRECTORY_SOURCE_PIN")
        generated = pin["directory_generated_at"]
        check(instant(generated).astimezone(ET).date() == freeze.astimezone(ET).date(),
              "DIRECTORY_FREEZE_DAY")
        files[kind] = dict(ref=key, sha256=source["body_sha256"], generated_at=generated,
                           received_at=observed, reviewed_at=source["reviewed_at"], count=len(rows))
        for symbol, row in rows.items():
            check(symbol not in seen, "DIRECTORY_DUPLICATE")
            seen.add(symbol)
            issue = _screen_issue(kind, symbol, row)
            if issue in ("TEST_ISSUE", "ETF", "NEXTSHARES"):
                group["excluded"].append(dict(symbol=symbol, reason=issue, source_ref=key))
                continue
            if issue:
                if symbol not in pending:
                    group["gaps"].append(f"{symbol}:{issue}")
                    continue
                try:
                    result = _resolve_issue(pending.pop(symbol), issue, symbol, kind, key, row,
                                            job, manifest, evidence)
                except ERRORS:
                    group["gaps"].append(f"{symbol}:{issue}:UNVERIFIED")
                    continue
                group["issue_reviews"][symbol] = result
                if result["decision"] in ("INELIGIBLE_INSTRUMENT", "OUTSIDE_VENUE"):
                    group["excluded"].append(result)
                    continue
            venues[symbol] = "Nasdaq" if kind == "listed" else "NYSE"
    group.update(denominator=len(seen), directory_files=files)
    check(not pending, "DIRECTORY_ISSUE_NOT_REVIEWABLE")
    for symbol in sorted(venues.keys() - manifest["issuers"].keys()):
        group["gaps"].append(f"{symbol}:ISSUER_UNKNOWN")
    check(manifest["issuers"].keys() <= venues.keys(), "DIRECTORY_ISSUER_OUTSIDE_FILES")
    return venues


def _manifest(job, evidence, at):
    source = evidence[job["manifest_ref"]]
    check(
        job["manifest_ref"] in job["article_refs"]
        and source["credibility"] == "official"
        and source["claim_type"] == "fact"
        and principal(source["source_reviewer"]) != principal(job["source_reviewer"])
        and principal(source["source_reviewer"]) != principal(job["by"])
        and principal(source["by"]) != principal(job["source_reviewer"])
        and instant(source["reviewed_at"]) <= instant(job["available_at"])
        and instant(job["reviewed_at"]) <= instant(at),
        "DIRECTORY_INDEPENDENCE",
    )
    manifest = source.get("directory_manifest")
    check(
        type(manifest) is dict and manifest.get("scope") == "US_LISTED_COMPANIES",
        "DIRECTORY_SCOPE",
    )
    check(
        instant(manifest["effective_at"]) <= instant(source["reviewed_at"])
        and instant(at) < instant(manifest["valid_until"]),
        "DIRECTORY_CLOCK",
    )
    issuers = manifest["issuers"]
    check(
        type(issuers) is dict and issuers
        and type(manifest["count"]) is int
        and manifest["count"] == len(issuers) == len(source["symbols"])
        and set(issuers) == set(source["symbols"])
        and all(ticker(symbol) and text(owner) for symbol, owner in issuers.items())
        and manifest["roster_sha256"] == ref(issuers),
        "DIRECTORY_ROSTER",
    )
    return manifest


def _classifications(group, job, evidence, issuers):
    members = job["members"]
    check(type(members) is list, "DIRECTORY_MEMBERS")
    rows = defaultdict(list)
    article_refs = set(job["article_refs"])
    directory_bodies = {item["sha256"] for item in group.get("directory_files", {}).values()}
    directory_bodies.add(evidence[job["manifest_ref"]]["body_sha256"])
    for row in members:
        symbol = ticker(row["symbol"])
        check(symbol in issuers, "DIRECTORY_OUTSIDE_ROSTER")
        rows[symbol].append(row)
    for symbol in sorted(issuers):
        if len(rows[symbol]) != 1:
            code = "DUPLICATE" if rows[symbol] else "MISSING"
            group["gaps"].append(f"{symbol}:CLASSIFICATION_{code}")
            continue
        row = rows[symbol][0]
        key = row.get("source_ref")
        source = evidence.get(key)
        if not (
            source and key in article_refs and source["body_sha256"] not in directory_bodies
            and "directory_body" not in source and "directory_manifest" not in source
            and symbol in source.get("symbols", ())
            and group["category"] in source["domains"]
            and type(row.get("matches")) is bool
            and text(row.get("reason")) and row["reason"] in source["facts"]
        ):
            group["gaps"].append(f"{symbol}:CLASSIFICATION_EVIDENCE")
            continue
        group["classification"][symbol] = dict(
            issuer_id=issuers[symbol], source_ref=key, reason=row["reason"], matches=row["matches"]
        )


def _analyze(settings, jobs, evidence, timeline, group, issuers, at, venues, profile_packets):
    # Keep all stop/resumption receipts, even if the research category changes.
    roster = sorted(issuers)
    scope = dict(settings, symbol=roster[0], peers=roster[1:], category=group["category"])
    errors = Counter()
    states = listing_states(scope, jobs, at, errors, timeline)
    listings = {j["ref"]: j for k in ("company", "listing") for j in jobs[k]}
    eligible = defaultdict(list)
    for symbol, classification in group["classification"].items():
        state = states.get(symbol, {})
        status = state.get("status", "unknown")
        if not classification["matches"]:
            reason = classification["reason"]
        elif status in ("halted", "delisted"):
            reason = status
        elif status != "active" or state.get("awaiting_resumption") or state.get("start"):
            group["gaps"].append(f"{symbol}:LISTING_{'LINKED' if state.get('start') else status.upper()}")
            continue
        else:
            listing = listings.get(state["status_version"], {})
            finding = group.get("issue_reviews", {}).get(symbol)
            if venues and (listing.get("exchange") != venues[symbol]
                           or (finding and listing.get("instrument") != finding["decision"])
                           or "directory_body" in evidence[state["status_ref"]]
                           or "directory_manifest" in evidence[state["status_ref"]]):
                group["gaps"].append(f"{symbol}:LISTING_EVIDENCE")
                continue
            eligible[issuers[symbol]].append(symbol)
            continue
        group["excluded"].append(dict(symbol=symbol, reason=reason, status_ref=state.get("status_ref")))

    # Multiple active classes from one issuer need a reviewed representative
    # before computing peer quantiles. Never pick one by desk order.
    for symbols in eligible.values():
        if len(symbols) == 1:
            group["included"].extend(symbols)
        else:
            group["gaps"].extend(f"{s}:MULTIPLE_SHARE_CLASSES" for s in symbols)
    names = sorted(group["included"])
    selected = set(names)
    profiles = [
        job for job in jobs["company"]
        if job.get("category") == group["category"]
        and (job.get("packet_ref") is None
             or isinstance(job["packet_ref"], str)
             and group["trend_ref"] in profile_packets.get(job["packet_ref"], ()))
        and (job.get("symbol") is None or job["symbol"] in selected)
        and not job.get("start")
    ]
    if not names and not profiles:
        return
    scope.update(symbol=names[0] if names else min(issuers), peers=names[1:])
    analyzed = company_analysis(scope, profiles, evidence, at, errors, states=states, pins={})
    for row in analyzed:
        symbol = row["symbol"]
        if symbol is None:
            group["benchmarks"].append(row)
        elif symbol in selected:
            group["companies"].append(dict(row, issuer_id=issuers[symbol]))


def _group(settings, selected, evidence, jobs, timeline, at, mode, profile_packets):
    group = dict(
        category=selected["category"], trend_ref=selected["ref"], criteria=None,
        denominator=None, included=[], excluded=[], classification={}, gaps=[],
        companies=[], benchmarks=[],
    )
    matches = [
        job for job in jobs.get("directory", ())
        if job.get("category") == selected["category"] and job.get("trend_ref") == selected["ref"]
    ]
    if len(matches) != 1:
        group["gaps"].append("DIRECTORY_CONFLICT" if matches else "REVIEWED_DIRECTORY_MISSING")
        return group
    job = matches[0]
    try:
        check(text(job.get("criteria")), "DIRECTORY_CRITERIA")
        group.update(criteria=job["criteria"], directory_ref=job["ref"], reviewed_at=job["reviewed_at"])
        manifest = _manifest(job, evidence, at)
        group.update(
            denominator=manifest["count"], roster_sha256=manifest["roster_sha256"],
            manifest_ref=job["manifest_ref"], effective_at=manifest["effective_at"],
            valid_until=manifest["valid_until"],
        )
        venues = None
        if mode != "fixture" or "file_refs" in manifest or "issue_reviews" in job:
            venues = _verify_files(group, manifest, evidence, job)
        _classifications(group, job, evidence, manifest["issuers"])
    except ERRORS as exc:
        reason = str(exc)
        group["gaps"].append(reason if reason.startswith("DIRECTORY_") else "DIRECTORY_INVALID")
        return group
    _analyze(settings, jobs, evidence, timeline, group, manifest["issuers"], at, venues, profile_packets)
    return group


def build(settings, selected, evidence, jobs, timeline, at, *, mode="local", profile_packets=None):
    """Consume only confirmed trends and as-of register() outputs. Coverage != scoring."""
    groups = [
        _group(settings, trend, evidence, jobs, timeline, at, mode, profile_packets or {})
        for trend in selected
    ]
    gaps = [f"{group['category']}:{gap}" for group in groups for gap in group["gaps"]]
    if not groups:
        gaps.append("OWNER_SELECTION_REQUIRED")
    if len({ref([g["roster_sha256"], g.get("directory_files")])
            for g in groups if "roster_sha256" in g}) > 1:
        gaps.append("DIRECTORY_ROSTER_CONFLICT")
    symbols = sorted({s for group in groups for s in group["included"]})
    return dict(complete=not gaps, groups=groups, symbols=symbols, gaps=gaps)
