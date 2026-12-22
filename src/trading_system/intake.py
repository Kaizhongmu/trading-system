"""Skill1 checks, with separate audit and preflight entry points. No publication."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from types import MappingProxyType
from typing import NamedTuple

from .core import canonical, check, decode, digest, instant, validate


def disposition(precision, published, level, *, related=False, duplicate=False,
                verified=False, conflict=False):
    """Only verified body evidence with an exact source timestamp can advance."""
    check(precision in ("exact", "approximate", "unknown"), "TIME_PRECISION")
    check(level in ("headline", "lead", "body"), "EVIDENCE_LEVEL")
    check((published is not None) == (precision == "exact"), "PUBLICATION_TIME")
    if published is not None:
        instant(published)
    check(not (related and duplicate), "RELATION_IS_NOT_DUPLICATE")
    if related or precision != "exact":
        return "pending"
    if level != "body":
        return "lead"
    return "evidence" if verified and not conflict and not duplicate else "pending"


def relations(rows):
    groups = defaultdict(dict)
    for row in rows:
        rel = row.get("pending_relation")
        if rel is None:
            continue
        check(row["admission"] == "pending" and row["duplicate_of"] is None, "RELATION_STATE")
        entries = (row["article_id"], rel["actor_ref"], rel["action_ref"], rel["group_ref"])
        check(all(isinstance(v, str) and v.strip() for v in entries), "RELATION_REFERENCE")
        prior = groups[entries[-1]].setdefault(row["article_id"], entries[:-1])
        check(prior == entries[:-1], "RELATION_CHANGED")
    for group in groups.values():
        check(len(group) >= 2 and all(len(set(col)) == len(group) for col in zip(*group.values())),
              "INCOMPLETE_RELATION")
    return len(groups)


def usable_claims(row) -> bool:
    """After schema checks, require nonblank text wherever a value was supplied.

    Partial control projections may omit metadata. Never fill or trim the
    original registration, including a legitimately untranslated title.
    """
    return ((row["summary"] is None or bool(row["summary"].strip()))
            and all(row.get(key) is None or row[key].strip()
                    for key in ("translated_title", "published_text", "duplicate_of"))
            and all(v.strip() for v in row.get("domains") or ())
            and all(v.strip() for v in row.get("missing_fields") or ())
            and all(v.strip() for v in row["facts"])
            and all(v["speaker"].strip() and v["opinion"].strip()
                    for v in row["attributed_opinions"]))


def complete_article(env, row) -> bool:
    """A complete receipt can still be a headline, duplicate or pending item."""
    return (env["status"] == "READY" and not env["missing_fields"]
            and row["coverage"] == "complete" and not row["missing_fields"])


def invalidation_sources(checks, *, all_articles, snapshots, external, as_of):
    """Resolve opaque references against independently checked, disjoint source sets.

    The caller verifies every returned news reference against *latest* usable
    evidence. all_articles includes older registrations, including hidden ones.
    Only independent, time-checked non-news sources belong in external.
    """
    required = set()
    cutoff = instant(as_of)
    for item in checks:
        for ref in item["evidence_refs"]:
            news = ref in all_articles
            check(ref.strip() and sum((news, ref in snapshots, ref in external)) == 1,
                  "INVALIDATION_SOURCE")
            if news:
                required.add(ref)
            elif ref in external:
                check(instant(external[ref]) <= cutoff, "INVALIDATION_CLOCK")
    return frozenset(required)


def _binding(env, *, expected_ref, route, snapshot_hash):
    check(route in ("qa", "skill2", "agent3") and env["consumer"] == route
          and env["producer"] == "skill1" and env["message_type"] == "news.article",
          "ARTICLE_ROUTE")
    check(env["payload_ref"] == expected_ref and snapshot_hash == env["snapshot_hash"],
          "ARTICLE_BYTES")
    check(not env["is_backfill"] and not env["is_shadow"] and not env["approval_ref"]
          and not env["review_ref"], "ARTICLE_MODE")


def check_original(env, row, *, expected_ref, route, cutoff, frozen_at, snapshot_hash):
    """Original, schema-checked Skill1 objects only. The pin is over unmodified bytes."""
    _binding(env, expected_ref=expected_ref, route=route, snapshot_hash=snapshot_hash)
    _original_fields(env, row, expected_ref, route, cutoff, frozen_at)


def publication_order(row):
    """Shared by ingestion and read-only projection. Missing publication stays unknown."""
    seen = instant(row["first_seen_at"])
    check(seen <= instant(row["available_at"]), "ARTICLE_CUTOFF")
    if row["published_at"] is not None:
        check(instant(row["published_at"]) <= seen, "FUTURE_PUBLICATION")


def _original_fields(env, row, expected_ref, route, cutoff, frozen_at):
    check(type(row["revision"]) is int, "ARTICLE_ID")
    key = "{}@{}".format(row["article_id"], row["revision"])
    check(all(s.strip() for s in (row["title"], row["source_record_ref"],
              row["publisher"], row["channel"], row["article_id"], env["run_id"])),
          "BLANK_REFERENCE")
    check(usable_claims(row), "BLANK_CLAIM")
    check(not any(c in key for c in "/\\\0") and expected_ref == "records/" + key + ".json"
          and env["versions"]["data"] == key and env["message_id"] == env["run_id"] + "/" + key,
          "ARTICLE_ID")
    check(env["missing_fields"] == row["missing_fields"], "MISSING_MISMATCH")
    seen, ready = instant(row["first_seen_at"]), instant(row["available_at"])
    as_of, ingested = instant(env["as_of"]), instant(env["ingested_at"])
    end, frozen = instant(cutoff), instant(frozen_at)
    check(seen <= ready <= as_of <= end <= frozen, "ARTICLE_CUTOFF")
    check(ready <= ingested and max(ingested, as_of) <= instant(env["generated_at"])
          <= instant(env["available_at"]) <= instant(env["effective_from"]) <= frozen,
          "ARTICLE_CLOCK")
    check(env["valid_until"] is None or frozen < instant(env["valid_until"]), "EXPIRED")
    publication_order(row)
    if route == "qa":
        check(env["status"] == "REVIEW_REQUIRED", "RESEARCH_ROUTE")
    else:
        check(env["status"] in ("READY", "PARTIAL"), "RECEIVER_STATUS")
        if env["status"] == "READY":
            check(complete_article(env, row), "INCOMPLETE_READY")


def _audit(envelope, payload, *, expected_ref, route, cutoff, frozen_at):
    env = decode(envelope)
    validate("communicate.envelope", env)
    sha = digest(payload)
    # Reject a wrong route or a bad binding before parsing the submitted record.
    _binding(env, expected_ref=expected_ref, route=route, snapshot_hash=sha)
    row = decode(payload)
    validate("news.article", row)
    _original_fields(env, row, expected_ref, route, cutoff, frozen_at)
    return env, row


def audit_article(envelope: bytes, payload: bytes, *, expected_ref: str, route: str,
                  cutoff: str, frozen_at: str) -> dict:
    """QA of an *already routed* object. A caller cannot relabel an archive for Agent 3."""
    return _audit(envelope, payload, expected_ref=expected_ref, route=route,
                  cutoff=cutoff, frozen_at=frozen_at)[1]


class _Item(NamedTuple):
    sha: str
    payload: bytes
    ready: datetime
    state: str
    credibility: str


class EvidenceIndex:
    """Ephemeral latest verified inputs, bound to one cutoff. Never an approval."""

    def __init__(self, items, *, cutoff: str, frozen_at: str, verified_bodies,
                 conflicts, authorized_sources):
        self._cutoff = instant(cutoff)
        self._frozen = instant(frozen_at)
        payloads, registrations = {}, {}
        self.report = _preflight(items, cutoff=cutoff, frozen_at=frozen_at,
                                 verified_bodies=frozenset(verified_bodies),
                                 conflicts=frozenset(conflicts),
                                 authorized_sources=frozenset(authorized_sources),
                                 cache=payloads, registrations=registrations)
        self._fingerprint = digest(canonical([cutoff, frozen_at, registrations]))
        self._payloads = MappingProxyType(payloads)
        self._registrations = MappingProxyType({
            ref: MappingProxyType(row) for ref, row in registrations.items()
        })
        self._history = frozenset(registrations)

    def _entry(self, ref, as_of):
        check(instant(as_of) == self._cutoff and ref in self._payloads, "NO_BOUND_EVIDENCE")
        entry = self._payloads[ref]
        check(digest(entry.payload) == entry.sha, "EVIDENCE_CHANGED")
        return entry

    def freeze(self, as_of: str) -> str:
        check(instant(as_of) == self._cutoff, "INDEX_CUTOFF")
        return self._frozen.isoformat()

    def history(self, as_of: str):
        self.freeze(as_of)
        return self._history

    def fingerprint(self, as_of: str):
        self.freeze(as_of)
        return self._fingerprint

    def registration(self, ref: str, as_of: str) -> dict:
        """Historical QA counts only. Do not reopen old evidence for event scoring."""
        check(instant(as_of) == self._cutoff and ref in self._registrations,
              "NO_BOUND_REGISTRATION")
        return dict(self._registrations[ref])

    def ready_at(self, ref: str, as_of: str):
        return self._entry(ref, as_of).ready

    def preview(self, ref: str, as_of: str) -> dict:
        entry = self._entry(ref, as_of)
        return {"article_ref": ref, "credibility": entry.credibility, "state": entry.state}

    def require(self, ref: str, as_of: str) -> dict:
        entry = self._entry(ref, as_of)
        check(entry.state == "evidence", "LEAD_ONLY")
        return decode(entry.payload)


def _revision(row, previous):
    if previous is None:
        check(row["revision"] == 1, "PREDECESSOR_REQUIRED")
    else:
        check(row["revision"] == previous["revision"] + 1
              and instant(row["available_at"]) > instant(previous["available_at"])
              and instant(row["first_seen_at"]) == instant(previous["first_seen_at"])
              and row["publisher"] == previous["publisher"], "REVISION_CHAIN")


def _registered_state(row, *, complete, verified, conflict):
    return disposition(row["time_precision"], row["published_at"], row["evidence_level"],
                       related="pending_relation" in row, duplicate=row["duplicate_of"] is not None,
                       verified=complete and verified and row["admission"] == "evidence",
                       conflict=conflict)


def _preflight(items, *, cutoff: str, frozen_at: str, verified_bodies, conflicts,
               authorized_sources, cache, registrations):
    """Input tuples (envelope bytes, record bytes, expected ref). No delivery token.

    verified_bodies and conflicts are checked snapshot hashes from the caller's
    independent source review. Counts and holds are returned, never raw bodies.
    """
    frozen = instant(frozen_at)
    check(instant(cutoff) <= frozen, "INVALID_FREEZE")
    checked = set()
    seen, versions, result, raw = set(), {}, {}, {}
    history = []
    for envelope, payload, ref in items:
        check(type(envelope) is bytes and type(payload) is bytes and type(ref) is str,
              "ARTICLE_INPUT")
        key = (envelope, payload, ref)
        if key in checked:
            continue
        msg, row = _audit(envelope, payload, expected_ref=ref, route="agent3",
                          cutoff=cutoff, frozen_at=frozen_at)
        env_hash = digest(envelope)
        mid, sha = msg["message_id"], msg["snapshot_hash"]
        # Pins must be supplied by a separate source review, never derived
        # from the incoming task by the consumer. Archive roles are ineligible.
        check(("agent3", row["publisher"], row["channel"], row["source_record_ref"],
               env_hash, sha) in authorized_sources, "SOURCE_NOT_APPROVED")
        check(not msg["run_id"].startswith("Q02-") and not msg["depends_on"]
              and not msg["input_snapshot_refs"] and msg["quality_ref"] is None,
              "ARCHIVE_OR_UNRESOLVED_INPUT")
        check(mid not in seen, "REUSED_MESSAGE")
        checked.add(key)
        seen.add(mid)
        identity = row["article_id"]
        _revision(row, versions.get(identity))
        versions[identity] = row
        complete = complete_article(msg, row)
        state = _registered_state(row, complete=complete, verified=sha in verified_bodies,
                                  conflict=sha in conflicts)
        raw[identity] = _Item(sha, payload, frozen, state, row["credibility"])
        result[identity] = (ref, state)
        article_ref = "{}@{}".format(identity, row["revision"])
        check(article_ref not in registrations, "DUPLICATE_REGISTRATION")
        registrations[article_ref] = {
            "article_ref": article_ref, "run_id": msg["run_id"],
            "publisher": row["publisher"], "channel": row["channel"],
            "source_record_ref": row["source_record_ref"], "coverage": row["coverage"],
            "complete": complete, "admission": state, "snapshot_hash": sha, "envelope_hash": env_hash,
        }
        if "pending_relation" in row:
            history.append(row)
    relations(history)
    for identity, (ref, state) in result.items():
        cache[ref[len("records/"):-len(".json")]] = raw[identity]
    return {"checked_messages": len(seen), "latest": tuple(result.values()), "delivery": False}


def preflight(items, **context):
    return EvidenceIndex(items, **context).report
