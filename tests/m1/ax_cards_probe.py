"""Offline differential probe. Count anonymous callbacks, never GUI actions or elapsed time."""
from collections import Counter
from dataclasses import replace
import json

from trading_system.ax_cards import AXCards, Element, ScreenPin
from trading_system.ax_fields import AXNode, CardTable, Span
from trading_system.collection import AXView
from trading_system.core import check, digest
from trading_system.headlines import HeadlineReview, ScreenPlan
from trading_system.triage import Target

if __package__:
    from .test_query_reuse import request
    from .test_search_batch import evidence, task
else:
    from test_query_reuse import request
    from test_search_batch import evidence, task


PUBLISHERS = tuple((f"P{i}", f"p{i}") for i in range(7))
LINKS = tuple(("https://apple.news/" + k, "t" + k) for k in ("a", "b"))


def _run(source, fields, tail, unknown):
    pub, ref = PUBLISHERS[source][1], f"batch{source}"
    plan = ScreenPlan("i", "apple_news", pub, "q", "s", "w", "tab")
    events, samples, captures = [], [], []

    def clock():
        # Compare every clock read relative to the observations in this run.
        samples.append(len(events))
        return len(events)

    packet = HeadlineReview((plan,), approved=(replace(plan),), batch_ref=ref,
                            source_started={pub: 0}, batch_started=0, source_seconds=300,
                            batch_seconds=3600, retries=1, clock=clock)
    if fields:
        table = CardTable(batch_ref=ref, state_ref="s", publishers=PUBLISHERS, links=LINKS,
                          share_actions=("x",), save_actions=("y",))

    def focus():
        events.append(("focus",))
        return AXView("w", "tab", True, pub, "search", query="q", query_focused=True)

    def observe(stage):
        screen = "a" if stage == "initial" else "b"
        view = AXView("w", "tab", True, pub, "results", query="q", screen_ref=screen)
        events.append(("observe", stage))
        order = [(source, k, "v") for k in ("ab" if stage == "initial" else "ba")]
        if stage == tail:
            k = "a" if stage == "first" else "b"
            other = (source + 1) % len(PUBLISHERS)
            order.append((source, k, None) if unknown else (other, k, "v"))

        def rows():
            for i, (p, k, version) in enumerate(order):
                events.append(("row", stage, i, p, k, version))
                if not fields:
                    yield dict(publisher=f"p{p}", title="h"+k, target_ref="t"+k, version_ref=version)
                elif k == "a":
                    yield AXNode(str(i), False, ("x", "y"), LINKS[0][0], f"P{p}", "ha")
                else:
                    yield AXNode(str(i), False, ("y", "x"), LINKS[1][0], description=f"◇P{p}·hb!")
            events.append(("end", stage))

        if not fields:
            return view, rows()
        slots = []
        for i, (p, k, version) in enumerate(order):
            span = Span(digest(f"◇P{p}·hb!".encode()), (1, 3), (4, 6)) if k == "b" else None
            edition = (f"p{p}", "h"+k, "t"+k, version) if version else None
            slots.append(Element(str(i), span, edition))
        pin = ScreenPin(ref, "s", ref + stage, "w", "tab", pub, "q", screen, len(order), tuple(slots))
        cards = AXCards(view, rows(), approved=pin, table=table)
        captures.append(cards)
        return view, cards

    check(packet.scan(0, search_view=focus(), observe=lambda: observe("initial")) == "scanned", "SCAN")

    def item(i, bound):
        return request("ab"[i], publisher=pub, version_ref="v", screen_ref="b" if bound else None)

    def select(groups):
        events.append(("select", tuple(g.positions for g in groups)))
        return [(g, Target(k, pub, "apple_news", "s", "t"+k, "h"+k, "v", query="q"))
                for g, k in zip(groups, "ab")]

    def approve(groups):
        events.append(("approve", tuple(g.positions for g in groups)))
        return [(g, task(item(i, False))) for i, g in enumerate(groups)]

    def bindings(positions):
        events.append(("bindings", tuple(positions)))
        return [task(item(i, True)) for i in positions]

    proof = frozenset((pub, "h"+k, "t"+k, "v") for k in "ab")
    report, batch = packet.handoff(verified=proof, select=select, approve=approve, search=focus,
                                   observe=lambda: observe("fresh"), bindings=bindings, reuse_first=True)
    check(report["status"] == "prepared" and batch is not None, "HANDOFF")
    while (step := batch.take(ax=True)) is not None:
        i, = step.positions
        events.append((step.stage, i, step.attempt))
        check(step.stage == "recheck" and batch.ready(step), "RECHECK")
        opened = batch.advance(step, observe=lambda: observe(("first", "second")[i]))
        if opened is not None:
            check(opened.stage == "open" and opened.positions == (i,) and batch.ready(opened), "OPEN")

            def detail():
                events.append(("detail", i, opened.attempt))
                return evidence(item(i, True), "r"+str(i))

            check(batch.advance(opened, observe=detail) is None, "EXTRA_STEP")
    findings, summary = batch.checkpoint()
    return (events, samples, report, findings, summary, packet.timing()), [c.summary() for c in captures]


def compare(tail=None, unknown=False):
    counts = Counter()
    for source in range(len(PUBLISHERS)):
        expected, _ = _run(source, False, tail, unknown)
        actual, captures = _run(source, True, tail, unknown)
        check(actual == expected, "PATH_MISMATCH")
        events, samples, report, findings, summary, _ = actual
        actions = Counter(e[0] for e in events)
        check(all(not r["coverage_verified"] and not r["delivered"] for r in (report, summary, *captures)),
              "LOCAL_ONLY")
        check(all(c["status"] == "fields_checked" for c in captures)
              and len(captures) == actions["observe"] == actions["end"]
              and sum(c["checked"] for c in captures) == actions["row"], "VISITS")
        counts.update(actions)
        counts.update(packets=1, samples=len(samples), spans=sum(c["spans"] for c in captures),
                      editions=sum(c["editions"] for c in captures), conflicts=len(report["conflicts"]))
        for i, finding in enumerate(findings):
            counts[finding.state] += 1
            if finding.reason in ("AX_MISMATCH", "AX_HALTED"):
                counts[finding.reason] += 1
            if finding.record_ref is not None:
                check(finding.state == "awaiting_registration" and finding.record_ref == "r"+str(i)
                      and finding.target == task(request("ab"[i], publisher=PUBLISHERS[source][1],
                                                         version_ref="v", screen_ref="b")), "RECEIPT")
                counts["receipts"] += 1
    return counts


if __name__ == "__main__":
    cases = {"normal": compare()}
    for stage in ("initial", "fresh", "first", "second"):
        cases[stage + "_foreign"] = compare(stage)
        cases[stage + "_unknown"] = compare(stage, unknown=True)
    print(json.dumps(cases, sort_keys=True))
