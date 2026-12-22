"""Skill1 checks, with separate audit and preflight entry points. No publication."""
from __future__ import annotations

from collections import defaultdict

from .core import check, decode, digest, instant, validate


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


def audit_article(envelope: bytes, payload: bytes, *, expected_ref: str, route: str,
                  cutoff: str, frozen_at: str) -> dict:
    """QA of an *already routed* object. A caller cannot relabel an archive for Agent 3."""
    env = decode(envelope)
    validate("communicate.envelope", env)
    check(route in ("qa", "skill2", "agent3") and env["consumer"] == route
          and env["producer"] == "skill1" and env["message_type"] == "news.article",
          "ARTICLE_ROUTE")
    check(env["payload_ref"] == expected_ref and digest(payload) == env["snapshot_hash"],
          "ARTICLE_BYTES")
    check(not env["is_backfill"] and not env["is_shadow"] and not env["approval_ref"]
          and not env["review_ref"], "ARTICLE_MODE")
    article = decode(payload)
    validate("news.article", article)
    key = "{}@{}".format(article["article_id"], article["revision"])
    check(all(s.strip() for s in (article["title"], article["source_record_ref"],
              article["publisher"], article["channel"], article["article_id"], env["run_id"])),
          "BLANK_REFERENCE")
    check(not any(c in key for c in "/\\\0") and expected_ref == "records/" + key + ".json"
          and env["versions"]["data"] == key and env["message_id"] == env["run_id"] + "/" + key,
          "ARTICLE_ID")
    check(env["missing_fields"] == article["missing_fields"], "MISSING_MISMATCH")
    seen, ready = instant(article["first_seen_at"]), instant(article["available_at"])
    end, frozen = instant(cutoff), instant(frozen_at)
    check(seen <= ready <= instant(env["as_of"]) <= end <= frozen, "ARTICLE_CUTOFF")
    check(ready <= instant(env["ingested_at"]) <= instant(env["generated_at"])
          <= instant(env["available_at"]) <= instant(env["effective_from"]) <= frozen,
          "ARTICLE_CLOCK")
    check(env["valid_until"] is None or frozen < instant(env["valid_until"]), "EXPIRED")
    if article["published_at"] is not None:
        check(instant(article["published_at"]) <= seen, "FUTURE_PUBLICATION")
    if route == "qa":
        check(env["status"] == "REVIEW_REQUIRED", "RESEARCH_ROUTE")
    else:
        check(env["status"] in ("READY", "PARTIAL"), "RECEIVER_STATUS")
        if env["status"] == "READY":
            check(article["coverage"] == "complete" and not article["missing_fields"],
                  "INCOMPLETE_READY")
    return article


class EvidenceIndex:
    """Ephemeral latest verified inputs, bound to one cutoff. Never an approval."""

    def __init__(self, items, *, cutoff: str, frozen_at: str, verified_bodies,
                 conflicts, authorized_sources):
        self._cutoff = instant(cutoff)
        self._frozen = instant(frozen_at)
        self._payloads = {}
        self._registrations = {}
        self.report = _preflight(items, cutoff=cutoff, frozen_at=frozen_at,
                                 verified_bodies=frozenset(verified_bodies),
                                 conflicts=frozenset(conflicts),
                                 authorized_sources=frozenset(authorized_sources),
                                 cache=self._payloads, registrations=self._registrations)

    def _entry(self, ref, as_of):
        check(instant(as_of) == self._cutoff and ref in self._payloads, "NO_BOUND_EVIDENCE")
        sha, payload, available, effective, state = self._payloads[ref]
        check(digest(payload) == sha, "EVIDENCE_CHANGED")
        return decode(payload), max(available, effective, self._frozen), state

    def freeze(self, as_of: str) -> str:
        check(instant(as_of) == self._cutoff, "INDEX_CUTOFF")
        return self._frozen.isoformat()

    def registration(self, ref: str, as_of: str) -> dict:
        """Historical QA counts only. Do not reopen old evidence for event scoring."""
        check(instant(as_of) == self._cutoff and ref in self._registrations,
              "NO_BOUND_REGISTRATION")
        return dict(self._registrations[ref])

    def ready_at(self, ref: str, as_of: str):
        return self._entry(ref, as_of)[1]

    def preview(self, ref: str, as_of: str) -> dict:
        row, _, state = self._entry(ref, as_of)
        return {"article_ref": ref, "credibility": row["credibility"], "state": state}

    def require(self, ref: str, as_of: str) -> dict:
        row, _, state = self._entry(ref, as_of)
        check(state == "evidence", "LEAD_ONLY")
        return row


def _preflight(items, *, cutoff: str, frozen_at: str, verified_bodies, conflicts,
               authorized_sources, cache, registrations):
    """Input tuples (envelope bytes, record bytes, expected ref). No delivery token.

    verified_bodies and conflicts are checked snapshot hashes from the caller's
    independent source review. Counts and holds are returned, never raw bodies.
    """
    check(instant(cutoff) <= instant(frozen_at), "INVALID_FREEZE")
    seen, versions, result, raw = {}, {}, {}, {}
    history = []
    for envelope, payload, ref in items:
        row = audit_article(envelope, payload, expected_ref=ref, route="agent3",
                            cutoff=cutoff, frozen_at=frozen_at)
        msg = decode(envelope)
        mid, sha = msg["message_id"], msg["snapshot_hash"]
        # Pins must be supplied by a separate source review, never derived
        # from the incoming task by the consumer. Archive roles are ineligible.
        check(("agent3", row["publisher"], row["channel"], row["source_record_ref"],
               digest(envelope), sha) in authorized_sources, "SOURCE_NOT_APPROVED")
        check(not msg["run_id"].startswith("Q02-") and not msg["depends_on"]
              and not msg["input_snapshot_refs"] and msg["quality_ref"] is None,
              "ARCHIVE_OR_UNRESOLVED_INPUT")
        if mid in seen:
            check(seen[mid] == digest(envelope), "REUSED_MESSAGE")
            continue
        seen[mid] = digest(envelope)
        identity = row["article_id"]
        previous = versions.get(identity)
        if previous:
            check(row["revision"] == previous["revision"] + 1 and
                  instant(row["available_at"]) > instant(previous["available_at"])
                  and row["publisher"] == previous["publisher"], "REVISION_CHAIN")
        else:
            check(row["revision"] == 1, "PREDECESSOR_REQUIRED")
        versions[identity] = row
        state = disposition(row["time_precision"], row["published_at"], row["evidence_level"],
                            related="pending_relation" in row, duplicate=row["duplicate_of"] is not None,
                            verified=sha in verified_bodies and row["admission"] == "evidence",
                            conflict=sha in conflicts)
        raw[identity] = (sha, payload, instant(msg["available_at"]), instant(msg["effective_from"]), state)
        result[identity] = (ref, state)
        article_ref = "{}@{}".format(identity, row["revision"])
        check(article_ref not in registrations, "DUPLICATE_REGISTRATION")
        registrations[article_ref] = {
            "article_ref": article_ref, "run_id": msg["run_id"],
            "publisher": row["publisher"], "channel": row["channel"],
            "source_record_ref": row["source_record_ref"], "coverage": row["coverage"],
            "admission": state, "snapshot_hash": sha, "envelope_hash": seen[mid],
        }
        history.append(row)
    relations(history)
    for identity, (ref, state) in result.items():
        cache[ref[len("records/"):-len(".json")]] = raw[identity]
    return {"checked_messages": len(seen), "latest": tuple(result.values()), "delivery": False}


def preflight(items, **context):
    return EvidenceIndex(items, **context).report
