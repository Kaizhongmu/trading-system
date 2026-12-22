"""Nightly Learning preflight. Input proposals only, no fitting or publication."""
from __future__ import annotations

from datetime import timedelta

from .core import canonical, check, digest, instant, validate
from .sessions import trading_days

_GROUPS = ("new_factors", "threshold_changes", "combination_changes")
_PINS = ("session", "part1_receipt_ref", "current_rules_version", "rejection_history_ref")


def empty_list(*, session, part1_receipt_ref, current_rules_version, rejection_history_ref):
    """No eligible proposal is a versioned, empty nightly list. Never invent a card."""
    payload = dict(session=session, part1_receipt_ref=part1_receipt_ref,
                   current_rules_version=current_rules_version,
                   rejection_history_ref=rejection_history_ref,
                   new_factors=[], threshold_changes=[], combination_changes=[],
                   failure_warnings=[])
    validate("predictions.candidates", payload)
    return payload


def _clock(close, opening, audit, as_of):
    done, start, finish = (instant(audit[k]) for k in
                           ("part1_completed_at", "started_at", "finished_at"))
    check(audit["part1_complete"] is True and instant(close) <= done <= start <= finish
          <= instant(as_of), "LEARNING_SEQUENCE")
    check(finish - start <= timedelta(minutes=30) and
          finish < instant(opening) - timedelta(minutes=30), "LEARNING_DEADLINE")
    return start, finish


def _thresholds(group, thresholds, qualitative):
    if thresholds["status"] != "DEFINED":
        check(group != "threshold_changes" and not qualitative, "REQUIRE_LEVELS")
        return
    levels = {" ".join(thresholds[key].split()) for key in ("loose", "central", "strict")}
    check(len(levels) == 3 and all(any(c.isdecimal() for c in s) for s in levels),
          "NUMERIC_LEVELS")


def _rule_key(card):
    """Additional literal duplicate check. Semantic identity is independently resolved."""
    levels = card["thresholds"]
    settings = ([" ".join(levels[k].split()) for k in ("loose", "central", "strict")]
                if levels["status"] == "DEFINED" else [])
    return digest(canonical([" ".join(card["formula"].split()), settings]))


def _sources(citations, evidence, finish):
    """One canonical evidence key per verified passage, independent of citation wording."""
    known, qualitative = {}, False
    for citation in citations:
        item = evidence.get(digest(canonical(citation)))
        check(item and item["verified_ref"].strip() and item["applicability_checked"] is True
              and type(item["qualitative"]) is bool, "EVIDENCE_UNVERIFIED")
        key = item["evidence_key"]
        first = instant(item["first_known_at"])
        check(key.strip() and key not in known and first <= instant(item["verified_at"]) <= finish,
              "EVIDENCE_TIME_OR_DUPLICATE")
        known[key] = first
        qualitative |= item["qualitative"]
    return known, qualitative


def _cooldown(records, positions, today, identity, rule, known, history_cutoff):
    for old in records:
        if old["identity"] != identity and old["rule_key"] != rule:
            continue
        day, at = old["session"], instant(old["rejected_at"])
        check(day in positions and positions[day] <= positions[today] and at <= history_cutoff,
              "REJECTION_HISTORY")
        if positions[today] - positions[day] <= 20:
            check(any(key not in old["evidence_keys"] and first > at
                      for key, first in known.items()), "REPROPOSAL_WITHOUT_NEW_EVIDENCE")


def inspect_learning(payload, *, sessions, manifest, verified_digest, as_of):
    """Check one whole day's candidate list from a previously verified input bundle.

    The independent caller pins the entire nightly list, its calendar and audit
    manifest. It verifies the Part 1 receipt, rule version, complete rejection
    history, stable identity across renames, formula semantics, numeric tiers,
    full passages, period applicability and Training's actual review reports.
    The original batch start includes any retry. Digests are never approvals.
    """
    validate("predictions.candidates", payload)
    sessions = tuple(sessions)
    check(digest(canonical([payload, sessions, manifest])) == verified_digest,
          "LEARNING_BINDING")
    check(all(payload[k] == manifest[k] for k in _PINS), "LEARNING_VERSION")
    start = manifest["started_at"]
    days = trading_days(sessions, start)
    calendar = {row["session_date"]: row for row in sessions}
    positions = {day: n for n, day in enumerate(days)}
    today = payload["session"]
    check(today in positions and positions[today] + 1 < len(days), "LEARNING_CALENDAR")
    started, finish = _clock(calendar[today]["close_at"],
                             calendar[days[positions[today] + 1]]["open_at"], manifest, as_of)
    history_cutoff = instant(manifest["history_available_at"])
    check(history_cutoff <= started, "REJECTION_HISTORY")
    attempt = manifest["attempt"]
    payload_hash = digest(canonical(payload))
    check(type(attempt) is int and (attempt == 1 or
          (attempt == 2 and manifest["original_payload_hash"] == payload_hash)), "LEARNING_RETRY")

    ids, keys, rules = set(), set(), set()
    for group in _GROUPS:
        for card in payload[group]:
            candidate = card["candidate_id"]
            identity = manifest["identities"].get(candidate)
            rule = _rule_key(card)
            check(candidate not in ids and identity and identity.strip() and
                  identity not in keys and rule not in rules, "DUPLICATE_OR_UNKNOWN_PROPOSAL")
            ids.add(candidate)
            keys.add(identity)
            rules.add(rule)
            known, qualitative = _sources(card["evidence"], manifest["evidence"], finish)
            _thresholds(group, card["thresholds"], qualitative)
            _cooldown(manifest["rejections"], positions, today, identity, rule, known, history_cutoff)
    check(ids == set(manifest["identities"]), "PROPOSAL_SET")
    warnings = set()
    for row in payload["failure_warnings"]:
        pair = row["factor_id"], row["review_ref"]
        report = manifest["reviews"].get(pair[1])
        check(pair not in warnings and report and pair[0] in report["factor_ids"]
              and instant(report["available_at"]) <= finish, "TRAINING_REVIEW")
        warnings.add(pair)
    return dict(session=today, payload_hash=payload_hash, candidates=len(ids),
                warnings=len(warnings), empty=not ids and not warnings,
                production_changed=False, delivered=False)
