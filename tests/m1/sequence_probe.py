"""Anonymous, offline control paths. Count observations, not real searches or savings."""
from collections import Counter
from dataclasses import replace
import json

from trading_system.ax_cards import AXCards, Element, ScreenPin
from trading_system.ax_fields import AXNode, CardTable
from trading_system.collection import AXView
from trading_system.core import check
from trading_system.headlines import HeadlineReview, ScreenPlan
from trading_system.triage import Target

if __package__:
    from .ax_cards_probe import PUBLISHERS
    from .test_query_reuse import request
    from .test_search_batch import evidence, task
else:
    from ax_cards_probe import PUBLISHERS
    from test_query_reuse import request
    from test_search_batch import evidence, task


_SCOPES = tuple((pub, word) for word in "abc" for _, pub in PUBLISHERS)
_TAIL = {"version": {"version_ref": "w"}, "unknown": {"version_ref": None},
         "foreign": {"publisher": "p5"}, "title": {"title": "x"}}


def _run(case, fields, reuse):
    scopes = _SCOPES
    if case == "return":
        scopes = scopes[:2] + scopes[:1] + scopes[2:]  # A -> B -> A with a different pair.
    plans = tuple(ScreenPlan(str(i), "apple_news", p, q, "s", "w", "tab")
                  for i, (p, q) in enumerate(scopes))
    groups = tuple((2 * i, 2 * i + 1) for i in range(len(plans)))
    items = tuple(request(str(k), publisher=p, query=q, screen_ref=f"new{i}", version_ref="v")
                  for i, (p, q) in enumerate(scopes) for k in groups[i])
    events, samples, captures = [], [], []

    def clock():
        samples.append(len(events))
        return len(events) / 10

    packet = HeadlineReview(plans, approved=tuple(map(replace, plans)), batch_ref="b",
                            source_started={p: 0 for _, p in PUBLISHERS}, batch_started=0,
                            source_seconds=300, batch_seconds=3600, retries=1, clock=clock)
    links = tuple(("https://apple.news/" + r.origin, r.target_ref) for r in items)
    if fields:
        table = CardTable(batch_ref="b", state_ref="s", publishers=PUBLISHERS, links=links,
                          share_actions=("x",), save_actions=("y",))

    def focus(i, stage):
        events.append(("focus", i, stage))
        return AXView("w", "tab", True, plans[i].publisher, "search",
                      query=plans[i].query, query_focused=True)

    def surface(i, initial=False):
        return AXView("w", "tab", True, plans[i].publisher, "results", query=plans[i].query,
                      screen_ref=f"old{i}" if initial else f"new{i}")

    def observe(i, stage):
        events.append(("observe", i, stage))
        view = surface(i, stage == "initial")
        a, b = groups[i]
        order = (a, b) if stage == "initial" else (b, a)
        key, _, fault = case.partition("_")
        tail = i == len(plans) - 1 and stage == key and fault in _TAIL
        slots, rows = [], []
        for j, k in enumerate(order + ((0,) if tail else ())):
            r = replace(items[k], **_TAIL[fault]) if j == 2 else items[k]
            if fields:
                rows.append(AXNode(str(j), False, ("x", "y"), links[k][0], r.publisher.upper(), r.title))
                edition = (r.publisher, r.title, r.target_ref, r.version_ref) if r.version_ref else None
                slots.append(Element(str(j), edition=edition))
            else:
                rows.append(dict(publisher=r.publisher, title=r.title, target_ref=r.target_ref,
                                 version_ref=r.version_ref))

        def stream():
            for j, row in enumerate(rows):
                events.append(("row", i, stage, j))
                yield row
            events.append(("end", i, stage))

        if not fields:
            return view, stream()
        pin = ScreenPin("b", "s", f"{i}-{stage}", "w", "tab", view.publisher, view.query,
                        view.screen_ref, len(slots), tuple(slots))
        cards = AXCards(view, stream(), approved=pin, table=table)
        captures.append(cards)
        return view, cards

    for i in range(len(plans)):
        check(packet.scan(i, search_view=focus(i, "initial"), observe=lambda: observe(i, "initial"))
              == "scanned", "SCAN")

    def select(handles):
        events.append(("select", tuple(g.positions for g in handles)))
        return [(g, task(r, screen_ref=None)) for g, r in zip(handles, items)]

    def approve(handles):
        events.append(("approve", tuple(g.positions for g in handles)))
        return [(handles[k], Target(str(k), p, "apple_news", "s", f"t{k}", f"h{k}", "v", query=q))
                for (p, q), pair in zip(scopes, groups) for k in pair]

    proof = frozenset((r.publisher, r.title, r.target_ref, r.version_ref) for r in items)
    args = dict(verified=proof, select=select, approve=approve)
    if case == "single":
        def unexpected(*_):
            events.append(("unexpected",))
        entry, batch = packet.handoff(**args, search=unexpected, observe=unexpected, bindings=unexpected)
        check(entry["status"] == "MIXED_SCOPE" and batch is None, "SINGLE_SCOPE")
        return (events, samples, entry, (), {}, packet.timing(), [], {}), captures

    entry, series = packet.sequence(**args)
    check(entry["status"] == "sequenced" and entry["scopes"] == groups, "SEQUENCE")
    scans = []
    for i, pair in enumerate(groups):
        def bindings(positions):
            events.append(("bind", positions))
            check(positions == pair, "POSITIONS")
            return [task(items[k]) for k in positions]

        scan = series.inspect(pair, search=lambda: focus(i, "fresh"),
                              observe=lambda: observe(i, "fresh"), bindings=bindings, reuse_first=reuse)
        check(scan["status"] == "inspected" and scan["offered"] is reuse, "INSPECT")
        scans.append(scan)
        while (step := series.take(ax=True)) is not None:
            k, = step.positions
            events.append((step.stage, k, step.attempt))
            check(k in pair and series.ready(step), "SCOPE")
            if case == "retry" and k in (0, 14, 28) and step.attempt == 1:
                series.fail(step, "LOADING", observe=lambda: surface(i))
                continue
            if step.stage == "query":
                step = series.advance(step, observe=lambda: focus(i, "ticket"))
                check(step is not None and step.stage == "card" and series.ready(step), "CARD")
            else:
                check(step.stage == "recheck", "RECHECK")
            stage = "first" if k == pair[0] else "second"
            opened = series.advance(step, observe=lambda: observe(i, stage))
            check(opened is not None and opened.stage == "open"
                  and opened.positions == (k,) and series.ready(opened), "OPEN")
            ref = "r0" if case == "duplicate" and k == len(items) - 1 else f"r{k}"

            def detail():
                events.append(("detail", k, opened.attempt))
                return evidence(items[k], ref)

            check(series.advance(opened, observe=detail) is None, "EXTRA")
    end, batch = series.finish()
    if case == "duplicate":
        check(end["status"] == "AX_HALTED" and batch is None, "DUPLICATE")
        findings, result = (), {}
    else:
        check(end["status"] == "complete" and batch is not None, "COMPLETE")
        findings, result = batch.checkpoint()
        check(len(findings) == len(items), "MISSING_POSITION")
        for k, f in enumerate(findings):
            check(f.target == task(items[k]), "TARGET")
            if k == 0 and case.partition("_")[2] in _TAIL:
                expected = ("gap", "DOCUMENT_CONFLICT", None)
            elif case == "retry" and k in (14, 28):
                expected = ("gap", "LOADING", None)
            else:
                expected = ("awaiting_registration", None, f"r{k}")
            check((f.state, f.reason, f.record_ref) == expected, "RECEIPT")
    return (events, samples, entry, findings, end, packet.timing(), scans, result), captures


def _pair(case, reuse):
    expected, _ = _run(case, False, reuse)
    actual, captures = _run(case, True, reuse)
    check(actual == expected, "PATH_MISMATCH")
    events, samples, entry, findings, end, review, scans, result = actual
    c = Counter(query=0, ticket_focus=0)
    c.update(e[0] for e in events)
    c.update(e[2] + "_" + e[0] for e in events if e[0] in ("focus", "observe"))
    check(c["ticket_focus"] == c["query"] and c["initial_focus"] == c["initial_observe"]
          and c["fresh_focus"] == c["fresh_observe"] == c["bind"], "FOCUS")
    raw = [a.summary() for a in captures]
    check(not c["unexpected"] and all(not r["coverage_verified"] and not r["delivered"]
          for r in (entry, end, review, *scans, result, *raw) if r), "LOCAL_ONLY")
    check(all(r["status"] == "fields_checked" for r in raw)
          and len(raw) == c["observe"] == c["end"] and sum(r["checked"] for r in raw) == c["row"],
          "INCOMPLETE")
    c.update(f.state for f in findings)
    c.update(samples=len(samples), receipts=sum(f.record_ref is not None for f in findings),
             retried=sum(f.attempt == 2 for f in findings))
    if case != "single":
        routes = Counter()
        for row in end["timing"]["groups"]:
            routes[row["route"]] += row["attempts"]
        check(routes["query"] == c["query"]
              and routes["initial_recheck"] + routes["recheck"] == c["recheck"], "ATTEMPTS")
        c["initial_recheck"] = routes["initial_recheck"]
        c["adjacent_recheck"] = routes["recheck"]
    # The first ticket may switch routes, but it must not skip any observation.
    comparable = [e for e in events if e[0] not in ("query", "recheck")
                  and not (e[0] == "focus" and e[2] == "ticket")]
    return c, (comparable, entry, findings)


def compare(case):
    return _pair(case, True)[0]


def contrast():
    ordinary, before = _pair("normal", False)
    normal, after = _pair("normal", True)
    check(before == after, "CHANGED_WORK")
    return ordinary, normal


if __name__ == "__main__":
    ordinary, normal = contrast()
    cases = ["return", "single", "retry", "duplicate"]
    cases.extend(stage + "_" + fault for stage in ("fresh", "first", "second") for fault in _TAIL)
    print(json.dumps(dict({case: compare(case) for case in cases}, ordinary=ordinary, normal=normal),
                     sort_keys=True))
