"""Agent 3 local assembly only. Never publish, approve, or read the label store.

Pins come from the independent batch manifest after upstream checks. Each key
is (Batch, kind, ref). The digest covers the exact supplied bytes. Delta rows
are grouped in local {"rows": [...]} containers, not a new wire schema.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from .core import ET, canonical, check, decode, digest, instant, validate
from .intake import EvidenceIndex, invalidation_sources
from .events import verify_point
from .fiscal import check_batch, check_company
from .sessions import validate_session


@dataclass(frozen=True)
class Batch:
    run_id: str
    list_version: str
    target_session: str
    as_of: str


@dataclass(frozen=True)
class Snapshot:
    ref: str
    raw: bytes

    def open(self, batch, kind, pins):
        check(self.ref.strip() and pins.get((batch, kind, self.ref)) == digest(self.raw),
              "SNAPSHOT_BINDING")
        return decode(self.raw)


def _rows(source, batch, kind, pins):
    group = source.open(batch, kind, pins)
    check(set(group) == {"rows"} and type(group["rows"]) is list, "DELTA_ROWS")
    for row in group["rows"]:
        validate(kind, row)
        check(row["list_version"] == batch.list_version, "DELTA_LIST")
    return group["rows"]


def _clock(as_of, previous, target, frozen_at):
    cutoff = instant(as_of)
    local = cutoff.astimezone(ET)
    day = date.fromisoformat(target)
    if day.year >= 2025:
        from .trading_clock import check_batch_clock
        return check_batch_clock(as_of, previous, target, frozen_at)
    # Historic, pre-calendar regression fixtures. No new business sessions here.
    check(day == date.fromisoformat(previous) + timedelta(days=1)
          and day.weekday() in (1, 2, 3, 4), "R05_UNRESOLVED")
    check(local.date().isoformat() == previous
          and (local.hour, local.minute, local.second, local.microsecond) == (23, 59, 0, 0)
          and cutoff <= instant(frozen_at), "BATCH_CLOCK")


def _news_scope(preview, evidence, links, structural, *, instrument, membership, changes):
    shown = set()
    for ref, event_ref, direction in links:
        check(ref in preview and direction is None, "OBSERVATION_NEWS")
        if event_ref is not None:
            check(ref in evidence, "EVENT_SOURCE")
            check(event_ref in changes, "UNRESOLVED_EVENT")
            security, member, sources = changes[event_ref]
            check((security, member) == (instrument, membership) and ref in sources,
                  "EVENT_LINK")
        shown.add(ref)
    check(set(structural) <= shown & evidence, "STRUCTURE_SOURCE")


def _invalidation_scope(row, *, history, eligible, other_evidence):
    required = invalidation_sources(
        row["invalidation_checks"], all_articles=history,
        snapshots={item["snapshot_ref"] for item in row["observations"]},
        external=other_evidence.get(row["instrument_id"], {}), as_of=row["as_of"])
    check(required <= eligible, "INVALIDATION_NEWS")


def _point_pins(points):
    result = {}
    for ref, pair in points.items():
        check(type(ref) is str and ref.strip() and type(pair) is tuple and len(pair) == 2
              and digest(pair[0]) == pair[1], "POINT_RECEIPT")
        result[ref] = pair[1]
    return result


def _counts(keys, empty_verified):
    seen = set()
    new = 0
    for event, instrument, revision in keys:
        key = event, instrument, revision
        check(event.strip() and instrument.strip() and type(revision) is int and revision >= 1,
              "EVENT_KEY")
        check(key not in seen, "REPEATED_EVENT")
        seen.add(key)
        new += revision == 1
    check(empty_verified is (not seen), "EMPTY_UNVERIFIED")
    return new, len(seen) - new


def _membership(expected, observed):
    check(expected and len(expected) == len(observed) and dict(observed) == expected,
          "OBSERVATION_ROSTER")
    check(all(key.strip() and membership in ("regular", "start")
              for key, membership in expected.items()), "ROSTER_MEMBER")


def _company_roster(batch, members, snapshots, reviews, pins, reserved):
    """Recheck the entire local roster before making a delivery candidate.

    A single observation cannot establish completeness or cross-company
    consistency. Bind original snapshot bytes and fiscal checks together.
    """
    check(type(snapshots) is dict and members and snapshots.keys() == members.keys()
          and type(reviews) is dict and reviews.keys() <= members.keys(), "COMPANY_ROSTER")
    checked, bindings, refs = [], {}, set(reserved)
    cutoff = instant(batch.as_of)
    for instrument, snap in snapshots.items():
        check(type(snap) is Snapshot and snap.ref not in refs, "SHARED_REFERENCE")
        refs.add(snap.ref)
        obj = snap.open(batch, "news.company", pins)
        validate("news.company", obj)
        check(obj["instrument_id"] == instrument and obj["membership"] == members[instrument]
              and obj["list_version"] == batch.list_version
              and obj["primary_category_id"] in obj["category_ids"], "COMPANY_ROSTER")
        inspected = check_company(obj, cutoff, proof=reviews.get(instrument))
        checked.append(inspected)
        bindings[instrument] = [snap.ref, pins[batch, "news.company", snap.ref],
                                inspected.pin, obj["primary_category_id"]]
    check_batch(checked)
    return bindings


def _crosscheck(batch, coverage, windows, quality, counts):
    from .coverage import Result

    check(type(coverage) is Result and coverage.intact() and coverage.complete is True
          and not coverage.blockers and coverage.delivery, "COVERAGE_INCOMPLETE")
    check(Batch(coverage.run_id, coverage.list_version, coverage.target_session,
                coverage.as_of) == batch, "CROSS_BATCH")
    check(coverage.windows_hash == digest(canonical(windows)) and windows, "WINDOW_BINDING")
    for row in windows:
        check(instant(row["start_at"]) <= instant(row["end_at"]) <= instant(batch.as_of)
              and row["scope"].strip(), "COVERAGE_WINDOW")
    check(all(s["status"] == "complete" for s in coverage.delivery)
          and sum(s["article_count"] for s in coverage.delivery) == len(coverage.article_refs),
          "REGISTRATION_COUNT")
    validate("communicate.quality", quality)
    check(quality["session_date"] == batch.target_session and not quality["missing_fields"]
          and quality["source_coverage"] == list(coverage.quality), "QUALITY_COVERAGE")
    for key in ("deduplicated", "merged", "backfilled"):
        check(type(counts.get(key)) is int and quality[key] == counts[key], "QUALITY_LEDGER")


def assemble(*, batch: Batch, frozen_at, page2: Snapshot, events: Snapshot, quality: Snapshot,
             calendar: Snapshot, pins, coverage, windows, members, verified_counts,
             review_request_id, empty_verified=False, articles=None, points=None,
             other_evidence=None, company_snapshots=None, company_reviews=None):
    """Build a candidate only from independently checked versions of all inputs.

    members maps each approved instrument to its membership. verified_counts
    is the independent aggregate ledger, never read-ticket statistics. Both
    are bound by a separate pin for the local reconciliation receipt. Only
    its counts may cross the offline label boundary. The receipt also binds
    the independent local point pins (one per event) and the permitted as-of
    non-news references by instrument. The last component binds the complete
    company snapshots and fiscal pins by instrument. No local pin goes on wire.
    """
    check(batch.run_id.strip() and not batch.run_id.startswith("Q02-")
          and batch.list_version.strip() and review_request_id.strip(), "BATCH_SCOPE")
    refs = (page2.ref, events.ref, quality.ref, calendar.ref)
    check(len(set(refs)) == len(refs), "SHARED_REFERENCE")
    windows = list(windows)
    points = {} if points is None else dict(points)
    other_evidence = {} if other_evidence is None else decode(canonical(other_evidence))
    point_pins = _point_pins(points)
    companies = _company_roster(batch, members, company_snapshots,
                                {} if company_reviews is None else company_reviews, pins, refs)
    receipt = canonical([members, verified_counts, empty_verified, review_request_id,
                         windows, frozen_at, coverage.fingerprint, [(s.ref, digest(s.raw)) for s in
                                     (page2, events, quality, calendar)], point_pins, other_evidence,
                         companies])
    check(pins.get((batch, "reconciliation", review_request_id)) == digest(receipt),
          "RECONCILIATION_PIN")
    day = calendar.open(batch, "markets.session", pins)
    validate_session(day, batch.as_of)
    check(day["session_date"] == batch.target_session and day["session_type"] != "closed",
          "TARGET_SESSION")
    _clock(batch.as_of, day["previous_session"], batch.target_session, frozen_at)

    report = quality.open(batch, "communicate.quality", pins)
    _crosscheck(batch, coverage, windows, report, verified_counts)
    observations = _rows(page2, batch, "news.observation", pins)
    changes = _rows(events, batch, "news.event", pins)
    _membership(members, [(v["instrument_id"], v["membership"]) for v in observations])
    check(set(other_evidence) <= members.keys(), "INVALIDATION_SCOPE")
    check(len(points) == len(changes) and
          set(points) == {row["point_in_time_evidence_ref"] for row in changes}, "POINT_SET")
    if changes:
        check(type(articles) is EvidenceIndex and
              articles.fingerprint(batch.as_of) == coverage.evidence_hash, "EVENT_INDEX")
    cutoff, freeze = instant(batch.as_of), instant(frozen_at)
    sources_ready = instant(coverage.frozen_at)
    check(cutoff <= sources_ready <= freeze, "COVERAGE_FREEZE")
    # _rows has already checked batch, list and raw delta pins. No unpinned
    # historical event is an admissible substitute for a missing revision.
    revisions = {digest(canonical(x)): (x["instrument_id"], x["membership"], x["article_refs"])
                 for x in changes}
    for row in observations:
        check(row["category_id"] == companies[row["instrument_id"]][3], "COMPANY_CATEGORY")
        check(instant(row["as_of"]) == cutoff and not row["missing_fields"], "OBSERVATION_GAP")
        _news_scope(coverage.preview_refs, coverage.evidence_refs,
                    ((x["article_ref"], x["event_revision_ref"], x["direction"]) for x in row["news"]),
                    (row["market_structure"] or {}).get("evidence_refs", ()),
                    instrument=row["instrument_id"], membership=row["membership"], changes=revisions)
        _invalidation_scope(row, history=coverage.history_refs, eligible=coverage.evidence_refs,
                            other_evidence=other_evidence)
    for row in changes:
        check(members.get(row["instrument_id"]) == row["membership"]
              and row["review_status"] == "pending" and not row["model_eligible"]
              and not row["is_backfill"], "EVENT_SCOPE")
        check(set(row["article_refs"]) <= coverage.evidence_refs, "EVENT_SOURCE")
        verify_point(row, articles=articles, as_of=batch.as_of, points=points)
        known = instant(row["first_known_at"])
        revised = instant(row["revised_at"]) if row["revised_at"] else known
        check(instant(row["first_published_at"]) <= known <= revised <= cutoff
              <= sources_ready <= instant(row["available_at"]) <= instant(row["effective_from"]) <= freeze,
              "EVENT_CLOCK")
    new, revised = _counts(((v["event_id"], v["instrument_id"], v["revision"])
                            for v in changes), empty_verified)
    check(report["revisions"] == revised, "REVISION_COUNT")
    candidate = dict(list_version=batch.list_version, target_session=batch.target_session,
                     as_of=batch.as_of, coverage_windows=windows, page2_delta_ref=page2.ref,
                     event_delta_ref=events.ref, quality_ref=quality.ref,
                     review_request_id=review_request_id, source_coverage=list(coverage.delivery),
                     merged_count=report["merged"], backfill_count=report["backfilled"],
                     new_event_count=new, revised_event_count=revised,
                     missing_fields=[], coverage="complete")
    validate("news.delivery", candidate)
    return decode(canonical(candidate))


def preflight(**inputs):
    """No normal empty result on a missing, ineligible or mismatched dependency."""
    try:
        candidate = assemble(**inputs)
    except ValueError as error:
        reason = str(error)
        safe = {"R05_UNRESOLVED", "BATCH_CLOCK", "SNAPSHOT_BINDING", "RECONCILIATION_PIN",
                "CROSS_BATCH", "COVERAGE_INCOMPLETE", "REGISTRATION_COUNT", "QUALITY_COVERAGE",
                "QUALITY_LEDGER", "EMPTY_UNVERIFIED", "OBSERVATION_ROSTER", "EVENT_SCOPE",
                "TARGET_SESSION", "REVISION_COUNT", "SHARED_REFERENCE", "REPEATED_EVENT",
                "UNRESOLVED_EVENT", "EVENT_LINK", "EVENT_SOURCE", "COVERAGE_FREEZE",
                "INVALIDATION_NEWS", "INVALIDATION_SOURCE", "INVALIDATION_CLOCK",
                "POINT_RECEIPT", "POINT_SET", "EVENT_INDEX", "POINT_SOURCE", "POINT_CLOCK",
                "COMPANY_ROSTER", "COMPANY_CATEGORY", "DOCUMENT_CONFLICT", "FISCAL_BINDING",
                "MISSING_FISCAL_PROOF", "NO_QUARTER_EVIDENCE", "DUPLICATE_FISCAL_PERIOD",
                "FISCAL_WINDOW", "FISCAL_RELEASE", "QUARTER_SOURCE", "FISCAL_FIELDS"}
        return {"blockers": (reason if reason in safe else "INVALID_INPUT",),
                "candidate": None, "delivered": False}
    except (TypeError, AttributeError, LookupError, OverflowError):
        return {"blockers": ("INCOMPLETE_OR_INVALID_INPUT",), "candidate": None, "delivered": False}
    return {"blockers": (), "candidate": candidate, "delivered": False}
