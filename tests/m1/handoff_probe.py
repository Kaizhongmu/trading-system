"""Anonymous one-time review to read-queue comparison. No UI, content, I/O or timing.

Run PYTHONPATH=src python3 -B -S tests/m1/handoff_probe.py from the project root.
"""
from collections import Counter
from dataclasses import replace
import json

from trading_system.core import check
from trading_system.headlines import HeadlineReview
from trading_system.triage import Target

if __package__:
    from .test_headlines import FIRST, SECOND, SEARCH, VIEW, NEXT
    from .test_query_reuse import request, results, visible
    from .test_search_batch import evidence, task
else:
    from test_headlines import FIRST, SECOND, SEARCH, VIEW, NEXT
    from test_query_reuse import request, results, visible
    from test_search_batch import evidence, task


PROOFS = frozenset({("p", "h", "ta", "v"), ("p", "h", "tb", "v"),
                    ("p", "he", "te", "v"), ("p", "he", "te", "u"),
                    ("p", "hf", "tf", "v")})
POSITIONS = (((0, 0), (0, 3), (1, 2)), ((0, 2), (1, 0)))


def run(fault=None):
    now = 11
    packet = HeadlineReview((FIRST, SECOND), approved=(FIRST, SECOND),
                            source_started={"p": 10}, batch_started=0, source_seconds=300,
                            batch_seconds=3600, retries=1, clock=lambda: now)
    counts = Counter(search_calls=0, fresh_scans=0, new_screen_visits=0, binding_calls=0, bound=0,
                     rechecks=0, details=0, receipts=0, awaiting_registration=0)

    def stream(rows, field):
        for row in rows:
            counts[field] += 1
            yield dict(row)

    # Same title for a/b. c has no proof, d no version, e two versions.
    # The last row of the second screen contradicts the first screen's f.
    a, b = (visible(key, title="h", version_ref="v") for key in "ab")
    c, d = visible("c", version_ref="v"), visible("d")
    e, f = visible("e", version_ref="v"), visible("f", version_ref="v")
    scans = ((SEARCH, VIEW, (a, c, b, a, d, e, f)),
             (replace(VIEW), NEXT, (b, dict(e, version_ref="u"), a, d, dict(f, title="x"))))
    for i, (before, view, cards) in enumerate(scans):
        def inspect():
            counts["original_scans"] += 1
            return view, stream(cards, "original_positions")

        check(packet.scan(i, search_view=before, observe=inspect) == "scanned", "SCAN")

    def select(groups):
        counts["select_calls"] += 1
        check(type(groups) is tuple and tuple(g.positions for g in groups) == POSITIONS, "SCOPE")
        counts["eligible_groups"] = len(groups)
        counts["eligible_positions"] = sum(len(g.positions) for g in groups)
        return [(groups[0], Target("a", "p", "apple_news", "s", "ta", "h", "v", query="q")),
                (groups[1], Target("b", "p", "apple_news", "s", "tb", "h", "v", query="q"))]

    def approve(groups):
        nonlocal now
        counts["approve_calls"] += 1
        check(type(groups) is tuple and tuple(g.positions for g in groups) == POSITIONS, "APPROVAL")
        now = 310 if fault == "expired" else 309
        revision = "other" if fault == "wrong_version" else "v"
        return [(groups[0], task(request("a", title="h", version_ref="v", screen_ref=None))),
                (groups[1], task(request("b", title="h", version_ref=revision, screen_ref=None)))]

    def search():
        counts["search_calls"] += 1
        return replace(SEARCH)

    def observe(stage="fresh_scans"):
        counts[stage] += 1
        # Neither item occupies any of its old positions.
        rows = (visible("x"), visible("a", title="h", version_ref="v"),
                visible("y"), visible("b", title="h", version_ref="v"), visible("z"))
        if fault == "mixed_recheck" and stage == "rechecks":
            rows += (visible("a", title="h", version_ref="other"),)
        return results(screen_ref="fresh"), stream(rows, "new_screen_visits")

    def bindings(positions):
        counts["binding_calls"] += 1
        check(tuple(positions) == (0, 1), "BINDING_ORDER")
        counts["bound"] += len(positions)
        return [task(request(k, title="h", version_ref="v", screen_ref="fresh")) for k in "ab"]

    report, batch = packet.handoff(
        verified=PROOFS, select=select, approve=approve, search=search,
        observe=observe, bindings=bindings, reuse_first=True)
    check(not report["coverage_verified"] and not report["delivered"], "NO_RELEASE")
    check(counts["select_calls"] == counts["approve_calls"] == 1, "SEPARATE_DECISIONS")
    if fault in ("expired", "wrong_version"):
        reason = "SOURCE_TIMEOUT" if fault == "expired" else "APPROVAL_MISMATCH"
        check(report["status"] == reason and batch is None and not counts["search_calls"]
              and not counts["fresh_scans"] and not counts["binding_calls"], "UNSAFE_DISPATCH")
        return counts

    check(report["status"] == "prepared" and batch is not None, "NOT_PREPARED")
    check(tuple(report["selected_groups"]) == POSITIONS and report["bound"] == counts["bound"],
          "GROUP_LINEAGE")
    positions = [pos for group in report["groups"] for pos in group]
    check(report["conflicts"] == [(0, 6), (1, 4)] and sorted(positions + report["conflicts"]) ==
          [(i, j) for i, (_, _, cards) in enumerate(scans) for j in range(len(cards))],
          "ORIGINAL_PARTITION")
    check(counts["search_calls"] == counts["fresh_scans"] == counts["binding_calls"] == 1,
          "REPEATED_DISCOVERY")
    for i, key in enumerate("ab"):
        step = batch.take(ax=True)
        check(step and step.stage == "recheck" and step.positions == (i,), "FRESH_CHECK")
        if fault == "after_prepare":
            now = 310
            check(not batch.ready(step), "RESTARTED_BUDGET")
            break
        check(batch.ready(step), "EXPIRED_STEP")
        opened = batch.advance(step, observe=lambda: observe("rechecks"))
        if fault == "mixed_recheck":
            check(opened is None, "CONFLICTING_REVISION")
            break
        check(opened and opened.stage == "open" and batch.ready(opened), "MISSING_DETAIL")

        def detail():
            counts["details"] += 1
            item = request(key, title="h", version_ref="v", screen_ref="fresh")
            return evidence(item, "r" + key)

        check(batch.advance(opened, observe=detail) is None, "EXTRA_STEP")
    check(batch.take(ax=True) is None, "EXTRA_GROUP")
    rows, summary = batch.checkpoint()
    check(not summary["coverage_verified"] and not summary["delivered"], "REVIEW_ONLY")
    counts["receipts"] = len({f.record_ref for f in rows if f.record_ref})
    counts["awaiting_registration"] = summary["by_request"].get("awaiting_registration", 0)
    if fault in ("after_prepare", "mixed_recheck"):
        # A failed live foreground ticket also stops its unissued successor.
        reason = "SOURCE_TIMEOUT" if fault == "after_prepare" else "AX_MISMATCH"
        check([(f.state, f.reason, f.record_ref) for f in rows] ==
              [("gap", reason, None), ("gap", "AX_HALTED", None)], "UNSAFE_RECEIPT")
    else:
        check([(f.target.origin, f.target.screen_ref, f.attempt, f.state, f.record_ref)
               for f in rows] == [(k, "fresh", 1, "awaiting_registration", "r" + k)
                                  for k in "ab"], "ORIGIN_DRIFT")
    return counts


def probe():
    return dict(prepared=run(), wrong_version=run("wrong_version"),
                expired=run("expired"), after_prepare=run("after_prepare"),
                mixed_recheck=run("mixed_recheck"))


if __name__ == "__main__":
    print(json.dumps(probe(), sort_keys=True))
