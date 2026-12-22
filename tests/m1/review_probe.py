"""Compare two checkouts on the same anonymous, in-memory workload.

Set PYTHONPATH=src:tests/m1 in each checkout and use the same script for both.
Time includes the local callbacks, fresh queues and final reconciliation.
Exclude fixture generation, verification, fingerprinting and memory tracing.
No GUI, network, business data or absolute clock readings leave the process.
"""
from argparse import ArgumentParser
from collections import Counter
from dataclasses import asdict, is_dataclass, replace
import gc
from hashlib import sha256
import json
from statistics import median
import sys
from time import monotonic, perf_counter_ns
import tracemalloc

if __package__:
    from .test_query_reuse import request
    from .test_search_batch import evidence, task
else:
    from test_query_reuse import request
    from test_search_batch import evidence, task
from trading_system.collection import AXView
from trading_system.core import check
from trading_system.headlines import HeadlineReview, ScreenPlan
from trading_system.triage import Target


def stable(x):
    # Elapsed times are reported separately. Keep all discrete outcomes.
    if is_dataclass(x):
        return stable(asdict(x))
    if isinstance(x, dict):
        return {k: stable(v) for k, v in x.items() if not k.endswith("_seconds")}
    if isinstance(x, (list, tuple)):
        return [stable(v) for v in x]
    if isinstance(x, frozenset):
        return sorted(x)
    return x


def fingerprint(x):
    return sha256(json.dumps(stable(x), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def fixtures(args):
    screens = []
    for i in range(args.sources):
        for j in range(args.queries):
            p, q, code = f"p{i}", f"q{j}", f"{i}-{j}"
            plan = ScreenPlan(code, "apple_news", p, q, "s", "w", "tab")
            rows = [dict(publisher=p, title=f"h{k}", target_ref=f"t{code}-{k}", version_ref="v")
                    for k in range(args.cards)]
            if args.case == "repeat":
                rows[-1] = dict(rows[0])
            proofs = frozenset((p, h["title"], h["target_ref"], "v")
                               for h in rows[:args.selected])
            screens.append((plan, tuple(rows), proofs))
    return (tuple(screens),) if args.joint else tuple((s,) for s in screens)


def packet(screens, args, start):
    plans = tuple(s[0] for s in screens)
    proofs = frozenset().union(*(s[2] for s in screens))
    packet = HeadlineReview(plans, approved=tuple(replace(x) for x in plans),
                            source_started={x.publisher: start for x in plans}, batch_started=start,
                            source_seconds=300, batch_seconds=3600, retries=1, clock=monotonic)
    log = []

    def focus(plan):
        return AXView("w", "tab", True, plan.publisher, "search", query=plan.query,
                      query_focused=True)

    def observe(plan, screen, rows, action):
        def cards():
            count = 0
            for row in rows:
                count += 1
                yield dict(row)
            log.append(("visited", action, count))
        log.append((action, screen))
        view = AXView("w", "tab", True, plan.publisher, "results", query=plan.query,
                      screen_ref=screen)
        return view, cards()

    for i, (plan, cards, _) in enumerate(screens):
        log.append(("original_focus", plan.origin))
        status = packet.scan(i, search_view=focus(plan),
                             observe=lambda: observe(plan, "a"+plan.origin, cards, "original"))
        check(status == "scanned", status)

    # A single handoff must stay in one approved publisher / query / purpose.
    first, rows, _ = screens[0]
    screen = "b" + first.origin
    fresh = rows[1:] + rows[:1]
    bad = fresh[:-2] + (dict(rows[1], version_ref="u"), fresh[-1])
    origins = tuple(f"{first.origin}-{k}" for k in range(args.selected))

    def select(groups):
        log.append(("select", tuple(g.positions for g in groups)))
        return [(groups[k], Target(key, first.publisher, "apple_news", "s", "t"+key, f"h{k}",
                                  "v", query=first.query)) for k, key in enumerate(origins)]

    def item(i, bound):
        return request(origins[i], publisher=first.publisher, query=first.query, title=f"h{i}",
                       version_ref="v", screen_ref=screen if bound else None)

    def approve(groups):
        log.append(("approve", tuple(g.positions for g in groups)))
        return [(groups[k], task(item(k, False))) for k in range(args.selected)]

    def search():
        log.append(("fresh_focus", first.origin))
        return focus(first)

    def bindings(positions):
        log.append(("bindings", tuple(positions)))
        return [task(item(k, True)) for k in positions]

    report, batch = packet.handoff(
        verified=proofs, select=select, approve=approve, search=search,
        observe=lambda: observe(first, screen, bad if args.case == "fresh" else fresh, "fresh"),
        bindings=bindings, reuse_first=True)
    check(report["status"] == "prepared" and batch is not None, report["status"])
    while (step := batch.take(ax=True)) is not None:
        i, = step.positions
        log.append((step.stage, i, step.attempt))
        check(step.stage == "recheck" and batch.ready(step), "RECHECK")
        now_rows = bad if args.case == "fresh" or (args.case == "conflict" and i == 1) else fresh
        opened = batch.advance(step, observe=lambda: observe(first, screen, now_rows, "live"))
        if opened is None:
            continue
        check(opened.stage == "open" and opened.positions == (i,) and batch.ready(opened), "OPEN")

        def detail():
            log.append(("detail", i, opened.attempt))
            return evidence(item(i, True), "r" + origins[i])
        check(batch.advance(opened, observe=detail) is None, "EXTRA_STEP")
    findings, summary = batch.checkpoint()
    return log, (report, findings, summary)


def execute(inputs, args):
    start = monotonic()
    return [packet(group, args, start) for group in inputs]


def verify(output, args):
    counts = Counter(packets=len(output))
    for log, (report, findings, summary) in output:
        check(all(not r["coverage_verified"] and not r["delivered"] for r in (report, summary)),
              "REVIEW_ONLY")
        check(len(findings) == args.selected, "COUNT")
        for i, f in enumerate(findings):
            if args.case == "fresh" and i == 1:
                check(f.state == "ambiguous" and f.record_ref is None and not f.attempt, "MIXED")
            elif args.case == "conflict" and i >= 1:
                reason = "AX_MISMATCH" if i == 1 else "AX_HALTED"
                check((f.state, f.reason, f.record_ref) == ("gap", reason, None), "HOLD")
            else:
                check(f.state == "awaiting_registration" and f.record_ref == "r"+f.target.origin
                      and f.attempt == 1, "RECEIPT")
        counts.update(summary["by_request"])
        counts["receipts"] += len({f.record_ref for f in findings if f.record_ref})
        for entry in log:
            if entry[0] == "visited":
                check(entry[2] == args.cards, "PARTIAL_SCREEN")
                counts[entry[1]+"_cards"] += entry[2]
            else:
                counts[entry[0]] += 1
    check(counts["original"] == args.sources * args.queries and
          counts["fresh"] == len(output) == counts["select"] == counts["approve"] and
          counts["recheck"] == counts["live"] and counts["detail"] == counts["receipts"],
          "ACTIONS")
    for surface in ("original", "fresh", "live"):
        check(counts[surface + "_cards"] == args.cards * counts[surface], "MISSING_VISITS")
    return dict(actions_sha256=fingerprint([row[0] for row in output]),
                results_sha256=fingerprint([row[1] for row in output]), counts=dict(counts))


def main():
    cli = ArgumentParser(description=__doc__)
    for name, default in (("sources", 7), ("queries", 3), ("cards", 48), ("selected", 4),
                          ("warmup", 2), ("repeat", 7), ("trace", 1)):
        cli.add_argument("--"+name, type=int, default=default)
    cli.add_argument("--case", choices=("normal", "repeat", "fresh", "conflict"), default="normal")
    cli.add_argument("--joint", action="store_true", help="all screens in one review, one scoped transfer")
    args = cli.parse_args()
    check(1 <= args.sources <= 7 and 1 <= args.queries <= 8 and
          2 <= args.selected <= 8 and args.selected + 2 <= args.cards <= 256, "SHAPE")
    check(0 <= args.warmup <= 8 and 1 <= args.repeat <= 50 and 0 <= args.trace <= 5, "RUNS")
    inputs = fixtures(args)
    baseline = verify(execute(inputs, args), args)
    for _ in range(args.warmup):
        check(verify(execute(inputs, args), args) == baseline, "WARMUP_DRIFT")
    times, peaks = [], []
    check(not tracemalloc.is_tracing(), "TRACE_ALREADY_ON")
    for _ in range(args.repeat):
        gc.collect()
        t = perf_counter_ns()
        result = execute(inputs, args)
        times.append(perf_counter_ns()-t)
        check(verify(result, args) == baseline, "TIME_DRIFT")
        del result
    for _ in range(args.trace):
        gc.collect()
        tracemalloc.start()
        result = execute(inputs, args)
        peaks.append(tracemalloc.get_traced_memory()[1])
        tracemalloc.stop()
        check(verify(result, args) == baseline, "TRACE_DRIFT")
        del result
    print(json.dumps(dict(python=sys.version.split()[0], config=vars(args),
                          inputs_sha256=fingerprint((args.case, args.selected, inputs)), **baseline,
                          ns=times, median_ns=median(times), sum_ns=sum(times), peak_bytes=peaks),
                     sort_keys=True))


if __name__ == "__main__":
    main()
