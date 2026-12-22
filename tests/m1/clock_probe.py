"""Replay the pre-diagnostic public handoff, including every call to the supplied clock.
From either checkout use PYTHONPATH=src:tests/m1 python3 -B -S path/to/clock_probe.py.
No application, files, provider calls or business records. Only anonymous digests and counts.
"""
from collections import Counter
from dataclasses import asdict, replace
from hashlib import sha256
import json

from trading_system.core import check
from trading_system.headlines import HeadlineReview
if __package__:
    from .test_headlines import FIRST, SECOND, SEARCH, VIEW, NEXT, CARD, PROOF
    from .test_headline_handoff import INTENT, FRESH, choose, authorize
    from .test_query_reuse import request
    from .test_search_batch import evidence
else:
    from test_headlines import FIRST, SECOND, SEARCH, VIEW, NEXT, CARD, PROOF
    from test_headline_handoff import INTENT, FRESH, choose, authorize
    from test_query_reuse import request
    from test_search_batch import evidence


def digest(obj):
    return sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def replay(retry, fault=None, at=0):
    events, output = [], []
    ticks = 0
    batch = None

    def clock():
        nonlocal ticks
        ticks += 1
        kind = fault if ticks == at or (ticks > at and fault in ("source", "batch")) else None
        events.append(("tick", ticks, kind))
        if kind == "exception":
            raise RuntimeError
        if kind == "invalid":
            return float("nan")
        if kind == "reverse":
            return -1 if ticks == 1 else 20 + (ticks - 2) / 256
        if kind in ("source", "batch"):
            return 310 if kind == "source" else 3600
        return 20 + ticks / 256

    def action(name, result):
        events.append(name)
        return result

    def observe(name, view, count=1):
        def stream():
            for i in range(count):
                events.append(("card", name, i))
                yield dict(CARD)
            events.append(("end", name))
        return action(name, (replace(view), stream()))

    def select(groups):
        events.append(("select", [g.positions for g in groups]))
        return choose(groups)

    def approve(groups):
        events.append(("approve", [g.positions for g in groups]))
        return authorize(groups)

    def detail():
        item = request("a", target_ref="r", title=CARD["title"], version_ref="v", screen_ref="fresh")
        return action("detail", evidence(item, "record"))

    def take():
        events.append("take")
        return batch.take(ax=True)

    try:
        events.append("start")
        packet = HeadlineReview((FIRST, SECOND), approved=(FIRST, SECOND), source_started={"p": 10},
                                batch_started=0, source_seconds=300, batch_seconds=3600,
                                retries=1, clock=clock)
        for i, (before, view) in enumerate(((SEARCH, VIEW), (replace(VIEW), NEXT))):
            events.append(("scan", i))
            status = packet.scan(i, search_view=before, observe=lambda: observe(f"screen{i}", view, 2-i))
            output.append(status)
            if status != "scanned":
                events.append("finish")
                report = packet.finish(verified=PROOF)
                break
        else:
            events.append("handoff")
            report, batch = packet.handoff(
                verified=PROOF, select=select, approve=approve, reuse_first=True,
                search=lambda: action("focus", replace(SEARCH)), observe=lambda: observe("fresh", FRESH),
                bindings=lambda p: action(("bind", p), [replace(INTENT, screen_ref="fresh")]))
        check(CARD["title"] not in json.dumps(report), "PRIVATE_REPORT")
        output.append(report)
        reason = report["status"]
        if batch is not None:
            step = take()
            while step:
                events.append(("ready", step.stage, step.attempt, step.positions))
                ready = batch.ready(step)
                output.append(ready)
                if not ready:
                    break
                if retry and step.attempt == 1:
                    check(step.stage == "recheck", "FIRST_ROUTE")
                    events.append("fail")
                    batch.fail(step, "LOADING", observe=lambda: action("loading", replace(FRESH)))
                    step = take()
                    continue
                events.append(("advance", step.stage))
                observers = dict(query=lambda: action("query", replace(SEARCH)),
                                 card=lambda: observe("retry_card", FRESH),
                                 recheck=lambda: observe("recheck", FRESH), open=detail)
                step = batch.advance(step, observe=observers[step.stage])
            events.append("finished")
    except ValueError as exc:
        reason = str(exc)
        check(reason in ("INVALID_CLOCK", "DISCOVERY_CLOCK"), "UNEXPECTED_ERROR")
        output.append(("raised", reason))
    if batch is not None:
        events.append("checkpoint")
        rows, summary = batch.checkpoint()
        check(len(rows) == 1 and CARD["title"] not in json.dumps(summary), "CHECKPOINT")
        output.append(([asdict(r) for r in rows], summary))
        reason = "INVALID_CLOCK" if summary.get("clock_failed") else rows[0].reason or rows[0].state
        if not fault:
            check(rows[0].record_ref == "record" and rows[0].attempt == 1 + retry, "RECEIPT")
    if not fault:
        check(reason == "awaiting_registration" and events.count("detail") == 1, "NOT_READY")
    check(ticks >= at, "UNREACHED_SAMPLE")
    return ticks, reason, digest(events), digest(output)


def probe(retry):
    normal = replay(retry)
    runs, counts = [normal], {}
    for kind in ("reverse", "invalid", "exception", "source", "batch"):
        cases = [replay(retry, kind, i) for i in range(1, normal[0] + 1)]
        counts[kind] = Counter(r[1] for r in cases)
        runs.extend(cases)
    return dict(samples=normal[0], cases=len(runs), stop_counts=counts,
                actions_sha256=digest([(r[0], r[2]) for r in runs]),
                outputs_sha256=digest([(r[1], r[3]) for r in runs]))


if __name__ == "__main__":
    print(json.dumps(dict(first=probe(False), retry=probe(True)), sort_keys=True))
