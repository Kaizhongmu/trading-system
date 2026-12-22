"""Pure comparisons with a locally approved news.article proposal. Never builds one."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .core import check, instant


@dataclass(frozen=True, repr=False)
class Metadata:
    """Additional facts taken from the independent registration review, not from a draft."""

    first_seen_at: str
    available_at: str
    source_url: Optional[str]
    published_text: Optional[str]
    credibility: str
    duplicate_of: Optional[str]
    pending_relation: Optional[tuple[str, str, str]]
    admission: str
    coverage: str
    missing_fields: tuple[str, ...]


def _differences(pairs):
    return tuple(name for name, actual, expected in pairs
                 if type(actual) is not type(expected) or actual != expected)


def _material(row, source):
    published = row["published_at"]
    expected = source.published_at
    return _differences((
        ("source_record_ref", row["source_record_ref"], source.record_ref),
        ("publisher", row["publisher"], source.publisher),
        ("channel", row["channel"], source.channel),
        ("title", row["title"], source.title),
        ("time_precision", row["time_precision"], source.time_precision),
        ("published_at", instant(published) if published is not None else None,
         instant(expected) if expected is not None else None),
        ("evidence_level", row["evidence_level"], source.level),
    ))


def _metadata(row, meta):
    rel = row.get("pending_relation")
    relation = None if rel is None else (rel["group_ref"], rel["actor_ref"], rel["action_ref"])
    return _differences((
        ("first_seen_at", instant(row["first_seen_at"]), instant(meta.first_seen_at)),
        ("available_at", instant(row["available_at"]), instant(meta.available_at)),
        ("source_url", row["source_url"], meta.source_url),
        ("published_text", row["published_text"], meta.published_text),
        ("credibility", row["credibility"], meta.credibility),
        ("duplicate_of", row["duplicate_of"], meta.duplicate_of),
        ("pending_relation", relation, meta.pending_relation),
        ("admission", row["admission"], meta.admission),
        ("coverage", row["coverage"], meta.coverage),
        ("missing_fields", tuple(row["missing_fields"]), meta.missing_fields),
    ))


def _fields(row, request, values):
    # Do not read siblings, even for an identical article and method.
    check(set(values) == set(request.fields), "DRAFT_FIELDS")
    body = values.get("body")
    return _differences((
        ("translated_title", row["translated_title"], values.get("translated_title")),
        ("domains", tuple(row["domains"]), values.get("domains")),
        ("summary", row["summary"], None if body is None else body.summary),
        ("facts", tuple(row["facts"]), () if body is None else body.facts),
        ("attributed_opinions",
         tuple((p["speaker"], p["opinion"]) for p in row["attributed_opinions"]),
         () if body is None else body.attributed_opinions),
        ("claim_type", row["claim_type"], "unverified" if body is None else body.claim_type),
    ))


def _timing(row, source, reviews, content_cutoff, registration_cutoff, checked, *, reviewed_ready=None):
    """No new facts after source cutoff, even when organization ends later."""
    ready, seen = instant(row["available_at"]), instant(row["first_seen_at"])
    source_ready, observed = instant(source.available_at), instant(source.first_seen_at)
    if source_ready > content_cutoff:
        return "LATE_SOURCE"
    if seen > observed or (row["revision"] == 1 and seen != observed):
        return "FIRST_SEEN"
    if (ready < source_ready or any(instant(p.reviewed_at) > ready for p in reviews)
            or (reviewed_ready is not None and ready < instant(reviewed_ready))):
        return "BACKDATED"
    if ready > registration_cutoff:
        return "LATE_DRAFT"
    if ready > checked:
        return "UNCHECKED_VERSION"
    return None
