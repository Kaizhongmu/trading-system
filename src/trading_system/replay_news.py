"""Simulate intake on the existing Skill1, Skill2 and research scoring interfaces.

The caller authenticates archive exports independently. Never upgrade a
title, a later receipt or a research-only article to an event.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import timedelta

from . import intake, research_scores
from .core import ET, canonical, check, digest, instant, validate
from .replay_clock import et


def available(row):
    stop = instant(row["available_at"])
    clocks = ("published_at", "captured_at", "run_end", "as_of", "first_seen_at",
              "article_available_at", "envelope_available_at", "generated_at",
              "ingested_at", "effective_from")
    check(all(instant(row[k]) <= stop for k in clocks if row.get(k)), "RETROACTIVE_NEWS")
    return stop


class Index:
    """Two separate pools ordered by when the record first became usable."""

    def __init__(self, titles, articles, records):
        self.rows = sorted([(available(r), r) for r in (*titles, *articles)], key=lambda x: x[0])
        self.times = [v for v, _ in self.rows]
        self.records = sorted([(available(r), r) for r in records], key=lambda x: x[0])
        check(all(r["published_at"] is None and not r["eligible"] and not r["has_body"]
                  and r["evidence_level"] == "headline" for r in titles), "TITLE_SCOPE")
        check(all(not r["event_eligible"] and not r["approved_for_prediction"]
                  and not r["is_backfill"] and not r["is_shadow"] for r in articles),
              "REQUIRES_EVENT_REPLAY")
        check(len({r["article_id"] for _, r in self.rows}) == len(self.rows), "REVISION_REQUIRED")

    def window(self, start, cutoff):
        first, stop = instant(start), instant(cutoff)
        check(first <= stop, "INVERTED_NEWS_CLOCK")
        counts = Counter()
        evidence, references, eligible, seen = [], [], [], set()
        for _, row in self.rows[bisect_left(self.times, first):bisect_right(self.times, stop)]:
            exact = row["published_at"]
            if exact and instant(exact) < first:
                counts["published_before_window"] += 1
                continue
            key = row.get("stable_key_sha256") or row["article_id"]
            duplicate = bool(row.get("duplicate_of")) or key in seen
            seen.add(key)
            decision = intake.disposition(row["time_precision"], exact, row["evidence_level"],
                                          duplicate=duplicate, verified=row.get("admission") == "evidence")
            references.append(row["source_sha256"])
            counts["observations"] += 1
            if row.get("seven_publishers"):
                counts["core_titles"] += 1
            if duplicate:
                counts["duplicates"] += 1
                continue
            counts["unique"] += 1
            if not exact:
                counts["no_publication_clock"] += 1
            if row["evidence_level"] == "headline":
                counts["titles"] += 1
            if decision == "evidence":
                check(exact and first <= instant(exact) <= stop, "EVIDENCE_WINDOW")
                ref = row["article_id"]+"@"+str(row["revision"])
                evidence.append(ref)
                if row["actual_skill2_eligible"]:
                    check(row["consumer"] == "skill2" and row["coverage"] == "complete"
                          and row["status"] == "READY", "SKILL2_SCOPE")
                    eligible.append(ref)
        return dict(start=start, cutoff=cutoff, unique=counts["unique"],
                    titles=counts["titles"], core_titles=counts["core_titles"],
                    observations=counts["observations"], duplicates=counts["duplicates"],
                    no_publication_clock=counts["no_publication_clock"],
                    early_publications=counts["published_before_window"],
                    evidence=evidence, skill2=eligible, approved_events=[],
                    observed_sha256=digest(canonical(references)))

    def cycle(self, cutoff):
        # Three calendar weeks, including the ET date of the review.
        start = (instant(cutoff).astimezone(ET).date()-timedelta(days=20)).isoformat()
        batch = self.window(et(start, "00:00"), cutoff)
        return dict(at=cutoff, intake=batch,
                    agent1="RESEARCH_ONLY" if batch["skill2"] else "NO_QUALIFIED_RESEARCH",
                    agent2="NO_CONFIRMED_MEMBERSHIP", formal_scores=0,
                    list_changed=False, released=False)

    def actual_research(self, start, cutoff, *, read, selection):
        """Replay only the past changes really observed between two cutoffs."""
        new = []
        for t, row in self.records:
            if t > instant(cutoff):
                break
            if t <= instant(start) or row["message_type"] == "communicate.fault":
                continue
            check(not row["approved_for_prediction"] and not row["event_eligible"],
                  "REQUIRES_FORMAL_SOURCE")
            record = read(row)
            if row["message_type"] == "news.trend":
                validate("news.trend", record)
                at = record["analysis_as_of"]
                check(instant(at) <= t, "TREND_CLOCK")
                cycle = self.cycle(at)["intake"]
                refs = set(record["article_refs"])
                check(refs and refs <= set(cycle["evidence"])
                      and cycle["start"][:10] == record["window_start"]
                      and at[:10] == record["window_end"], "TREND_LINEAGE")
                new.append(dict(kind="trend", at=row["available_at"], pin=row["source_sha256"],
                                ref=record["trend_id"]+"@"+str(record["revision"]),
                                complete=len(refs.intersection(cycle["skill2"])), total=len(refs),
                                usable=False))
            else:
                check(row["message_type"] == "communicate.change" and record["kind"] == "direction"
                      and instant(record["submitted_at"]) <= t, "UNSUPPORTED_CHANGE")
                value, sha = selection()
                ref = value["selected"].split("/")[-1]
                check(record["proposed_ref"].endswith("#sha256="+sha) and
                      value["scope"] == "research_only" and instant(value["recorded_at"]) <= t and
                      any(x.get("ref") == ref and x["pin"] == value["snapshot_hash"] for x in new),
                      "RESEARCH_SELECTION")
                new.append(dict(kind="selection", at=row["available_at"], ref=ref, pin=sha,
                                usable=False))
        return new


def preview(*, review, evidence, version, effective, available_at, cutoff):
    """Do not read scores into an earlier cycle, even if marked effective that day."""
    if instant(available_at) > instant(cutoff):
        return None
    check(instant(review["as_of"]) <= instant(available_at) <= instant(cutoff)
          <= instant(review["valid_until"]), "PREVIEW_CLOCK")
    rows = research_scores.score_rows(review, evidence, list_version=version,
                                     effective_session=effective)
    check(all(r["provisional"] and r["rank"] is r["total"] is None and not r["precision_eligible"]
              for r in rows), "FORMAL_SCORE_REPLAY_REQUIRED")
    return dict(available_at=available_at, count=len(rows), digest=digest(canonical(rows)),
                formal_scores=0, status="PARTIAL_NON_TRADING", used_in_model=False)
