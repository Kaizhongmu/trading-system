"""Local QA projection of pinned route bytes. No transport, inference or admission."""
from __future__ import annotations

from collections import Counter
import re
from unicodedata import normalize

from .core import ET, canonical, check, decode, digest, instant
from .intake import audit_article, disposition
from .live_policy import live_settings
from .news_routes import APPLE, WEB, merge_routes
from .shadow_exchange import timestamp
from .trading_clock import calendar_rows


def _sources(apple, web, report, pin, relations, relations_sha256):
    check(relations is None and relations_sha256 is None, "RELATION_NOT_SUPPORTED")
    check(type(report) is bytes and digest(report) == pin, "ROUTE_REPORT_PIN")
    observed = decode(report)
    check(observed.get("verified_digest") is None, "ROUTE_GROUPS_UNSUPPORTED")
    try:
        failures = [failure for channel in (APPLE, WEB)
                    for failure in observed["routes"][channel]["failures"]]
        rebuilt = merge_routes(apple, web, cutoff=observed["cutoff"], failures=failures)
    except (KeyError, TypeError) as exc:
        raise ValueError("ROUTE_REPORT_FORMAT") from exc
    check(canonical(observed) == canonical(rebuilt), "ROUTE_REPORT_MISMATCH")
    return rebuilt


def _name(entry):
    item = entry["item"]
    return f'{item["article_id"]}@{item["revision"]}'


def _identity(entry):
    # Avoid two source rows resolving to the same local path on a Mac.
    return normalize("NFD", _name(entry)).casefold()


def _article(entry, stamp):
    raw = entry["item"]
    identity = raw["article_id"]
    check(identity == identity.strip() and identity not in (".", "..")
          and not re.search(r"[/\\:\x00-\x1f\x7f]", identity)
          and len((_name(entry) + ".json").encode()) <= 255, "UNSAFE_ARTICLE_ID")
    check(entry["tier"] != "trade_press", "UNRESOLVED_TIER")
    check(type(raw.get("domains")) is list and raw["domains"], "MISSING_DOMAINS")
    level = raw["evidence_level"]
    if level == "title_or_snippet":
        level = "lead"
    precision = raw.get("time_precision", "unknown")
    if precision not in ("exact", "approximate"):
        precision = "unknown"
    published = raw.get("published_at")
    # The original claim and summary stay at the controlled source. No generated
    # text, inferred claim, attributed statement or reconstructed release time.
    missing = raw.get("missing_fields", [])
    check(type(missing) is list and all(type(v) is str and v.strip() for v in missing),
          "INVALID_MISSING_FIELDS")
    gaps = list(missing) + ["claim_verification"]
    for field in ("published_at", "translated_title", "source_url", "first_knowable_at"):
        if raw.get(field) is None:
            gaps.append(field)
    if raw.get("available_at") is None:
        gaps.append("source_available_at")
    if level != "body":
        gaps.append("body")
    return dict(article_id=identity, revision=raw["revision"], title=raw["title"],
                translated_title=raw.get("translated_title"), publisher=raw["publisher"],
                channel=raw["channel"], source_url=raw.get("source_url"),
                source_record_ref="sha256:" + entry["ref"], credibility=entry["tier"],
                published_at=published, published_text=raw.get("published_text"),
                time_precision=precision, first_seen_at=raw["first_seen_at"],
                available_at=stamp, domains=raw["domains"], evidence_level=level,
                claim_type="unverified", summary=None, facts=[], attributed_opinions=[],
                duplicate_of=None, admission=disposition(precision, published, level),
                coverage=raw["coverage"], missing_fields=list(dict.fromkeys(gaps)))


def _message(entry, *, route_pin, report_pin, run_id, code, version, calendar, stamp):
    payload = _article(entry, stamp)
    key = _name(entry)
    ref = f"records/{key}.json"
    versions = dict(data=key, code=code, prompt=None, model=None, factor=None,
                    parameter=version, rules=version)
    env = dict(run_id=run_id, message_id=f"{run_id}/{key}", parent_run_id=None,
               producer="skill1", consumer="qa", message_type="news.article",
               schema_version="0.1.0", payload_ref=ref, snapshot_hash=digest(canonical(payload)),
               as_of=stamp, ingested_at=stamp, available_at=stamp, generated_at=stamp,
               effective_from=stamp, valid_until=None, time_zone=ET.key, calendar_version=calendar,
               versions=versions, input_snapshot_refs=["report:" + report_pin, "route:" + route_pin,
                                                       payload["source_record_ref"]],
               status="REVIEW_REQUIRED", reason_codes=["SOURCE_REVIEW_REQUIRED", "QA_CLOCK_ONLY"],
               missing_fields=payload["missing_fields"].copy(), depends_on=[], quality_ref=None,
               is_backfill=False, is_shadow=False, approval_ref=None, review_ref=None)
    audited = audit_article(canonical(env), canonical(payload), expected_ref=ref, route="qa",
                            cutoff=stamp, frozen_at=stamp)
    return dict(expected_ref=ref, envelope=env, payload=audited)


def _project(report, pin, run_id, code, stamp):
    check(type(run_id) is str and re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]*", run_id)
          and type(code) is str and code.strip(), "INTAKE_VERSION")
    check(instant(report["cutoff"]) <= instant(stamp), "INTAKE_CLOCK")
    day = instant(stamp).astimezone(ET).date()
    calendar, = calendar_rows(day, day, available_at=stamp)
    version = live_settings()["version"]
    routes = report["routes"]
    records = [entry for channel in (APPLE, WEB) for entry in routes[channel]["records"]]
    counts = Counter(map(_identity, records))
    items, quarantine, sources = [], [], {}
    for entry in records:
        raw = entry["item"]
        channel, ref = raw["channel"], entry["ref"]
        route_pin = routes[channel]["sha256"]
        source = dict(channel=channel, line=entry["line"], route_sha256=route_pin,
                      article_id=raw["article_id"], revision=raw["revision"], latest=entry["latest"],
                      body_seen_at=raw.get("body_seen_at"), source_available_at=raw.get("available_at"),
                      first_knowable_at=raw.get("first_knowable_at"),
                      time_precision=raw.get("time_precision"), updated_at=raw.get("updated_at"),
                      pending_relation=raw.get("pending_relation"))
        sources[ref] = source
        try:
            check(counts[_identity(entry)] == 1, "ARTICLE_PATH_COLLISION")
            message = _message(entry, route_pin=route_pin, report_pin=pin, run_id=run_id,
                               code=code, version=version, calendar=calendar["calendar_version"],
                               stamp=stamp)
        except ValueError as exc:
            if str(exc) == "VALIDATOR_REQUIRED":
                raise
            reason = str(exc)
            quarantine.append(dict(ref=ref, reason=reason if re.fullmatch(
                "[A-Z_]+|SCHEMA_news.article", reason) else "INVALID_QA_ARTICLE"))
            continue
        source.update(expected_ref=message["expected_ref"],
                      envelope_sha256=digest(canonical(message["envelope"])),
                      payload_sha256=message["envelope"]["snapshot_hash"])
        items.append(message)
    return dict(run_id=run_id, code_version=code, report_sha256=pin,
                source_cutoff=report["cutoff"], cutoff=stamp, sources=sources,
                candidate_matches=report["candidate_matches"], items=items, quarantine=quarantine,
                failures={channel: len(routes[channel]["failures"]) for channel in (APPLE, WEB)},
                admitted=0, business_use=False)


def build_route_intake(apple, web, report, *, report_sha256, run_id, code_version,
                       relations=None, relations_sha256=None):
    """New QA clock only. Caller preserves canonical bytes and independent batch pin."""
    rebuilt = _sources(apple, web, report, report_sha256, relations, relations_sha256)
    packet = _project(rebuilt, report_sha256, run_id, code_version, timestamp())
    packet["frozen_at"] = timestamp()
    check(instant(packet["cutoff"]) <= instant(packet["frozen_at"]), "INTAKE_CLOCK")
    return packet


def audit_route_intake(packet, apple, web, report, *, packet_sha256, report_sha256, run_id,
                       code_version, relations=None, relations_sha256=None):
    """Replay both raw streams and every message against separately preserved pins."""
    check(type(packet) is dict and digest(canonical(packet)) == packet_sha256, "INTAKE_PIN")
    rebuilt = _sources(apple, web, report, report_sha256, relations, relations_sha256)
    stamp, frozen = packet.get("cutoff"), packet.get("frozen_at")
    check(instant(stamp) <= instant(frozen) <= instant(timestamp()), "INTAKE_CLOCK")
    expected = _project(rebuilt, report_sha256, run_id, code_version, stamp)
    expected["frozen_at"] = frozen
    check(canonical(expected) == canonical(packet), "INTAKE_REPLAY")
    return dict(checked=len(expected["items"]), quarantined=len(expected["quarantine"]),
                source_rows=len(expected["sources"]), admitted=0, business_use=False)
