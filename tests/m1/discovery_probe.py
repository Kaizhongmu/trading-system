"""Count anonymous route actions, including the initial search on both paths.

Run PYTHONPATH=src python3 -B -S tests/m1/discovery_probe.py from the project root.
No UI, network, news, real receipts, or elapsed-time claims.
"""
from collections import Counter
import json

from trading_system.collection import AXView
from trading_system.core import check
from trading_system.search_batch import Receipt, SearchBatch
from trading_system.targets import locate
from trading_system.triage import Target


def _cases():
    # Independent work order and visible (resource, version) pairs.
    a, b = ("a", None), ("b", "v")
    a1, a2, absent = ("a", "v1"), ("a", "v2"), ("m", None)
    many = tuple((str(i), None) for i in range(8))
    yield (a,), (a,)
    yield (b,), (b,)
    yield (a, b), (b, a)
    yield many, many[::-1]
    yield (a, a, a, a), (a,)
    yield (b, a, b, a, b), (a, b)
    yield (a2, a1), (a1, a2)
    yield (absent,), ()
    yield (a,), (a1, a2)
    yield (absent, a, b, b), (a1, b, a2)


def _run(order, visible, reuse):
    targets = tuple(Target(str(i), "p", "apple_news", "s", "t" + key, "h" + key,
                           version, query="q", screen_ref="frame")
                    for i, (key, version) in enumerate(order))
    options = dict(approved=targets, source_started={"p": 0}, batch_started=0,
                   source_seconds=300, batch_seconds=3600, retries=1, ax_window_ref="w",
                   ax_tab_ref="tab", clock=lambda: 1)
    actions = Counter(card_scans=0, rechecks=0)
    # A nonmatching last card detects early termination even in the one-hit case.
    surface = (*visible, ("z", None))

    def search():
        actions["queries"] += 1
        return AXView("w", "tab", True, "p", "search", query="q", query_focused=True)

    def cards(stage):
        for key, version in surface:
            actions["card_visits"] += 1
            actions["first_card_visits" if stage == "first_scans" else "fresh_card_visits"] += 1
            yield dict(publisher="p", title="h" + key, target_ref="t" + key, version_ref=version)
        actions["finished_scans"] += 1

    def scan(stage):
        actions[stage] += 1
        view = AXView("w", "tab", True, "p", "results", screen_ref="frame", query="q")
        return view, cards(stage)

    def detail(item):
        actions["details"] += 1
        key, version = item
        view = AXView("w", "detail", True, "p", "article", "t" + key, "h" + key,
                      opened_from="tab", version_ref=version)
        return Receipt("r" + str(visible.index(item)), view.target_ref, "s", version, view)

    if reuse:
        batch = SearchBatch.from_discovery(
            targets, origins=tuple(t.origin for t in targets), search_view=search(),
            observe=lambda: scan("first_scans"), reuse_first=True, **options)
    else:
        search_view = search()
        results, observed = scan("first_scans")
        check(search_view.query == results.query, "SEARCH_ECHO")
        rows = (dict(origin=t.origin, publisher=t.publisher, state_ref=t.state_ref,
                     title=t.title, target_ref=t.target_ref, version_ref=t.version_ref)
                for t in targets)
        first = locate(screen_ref=results.screen_ref, query=results.query,
                       cards=observed, targets=rows)
        check(all(r == targets[int(r.origin)].request()
                  for g in first.groups for r in g.requests), "SHEET_BINDING")
        batch = SearchBatch.from_sheet(targets, missing=first.missing, ambiguous=first.ambiguous,
                                       **options)

    groups, unresolved = {}, {}
    for i, (key, version) in enumerate(order):
        matches = [item for item in visible if item[0] == key and version in (None, item[1])]
        if len(matches) == 1:
            check(matches[0] == order[i], "UNBOUND_VERSION")
            groups.setdefault(matches[0], []).append(i)
        else:
            unresolved[i] = "ambiguous" if matches else "missing"
    for item, positions in groups.items():
        step = batch.take(ax=True)
        check(step and step.positions == tuple(positions) and step.attempt == 1
              and batch.ready(step), "GROUP")
        if step.stage == "query":
            step = batch.advance(step, observe=search)
        check(step and step.stage in ("card", "recheck") and batch.ready(step), "INSPECTION")
        stage = "rechecks" if step.stage == "recheck" else "card_scans"
        opened = batch.advance(step, observe=lambda: scan(stage))
        check(opened and opened.stage == "open" and opened.positions == tuple(positions)
              and batch.ready(opened), "DETAIL")
        check(batch.advance(opened, observe=lambda: detail(item)) is None, "EXTRA_STEP")
    check(batch.take(ax=True) is None, "EXTRA_GROUP")
    findings, report = batch.checkpoint()
    check(tuple(f.target for f in findings) == targets and not report["coverage_verified"]
          and not report["delivered"], "SCOPE")
    if reuse:
        first = report["discovery"]
        check(first["status"] == "inspected" and not first["held"]
              and first["cards_fetched"] == actions["first_card_visits"]
              and first["offered"] is bool(groups) and first["requested"] == len(targets)
              and first["bound"] == len(order) - len(unresolved), "DISCOVERY_COUNT")
    for i, result in enumerate(findings):
        if i in unresolved:
            expected = (unresolved[i], 0, None, None)
        else:
            item = order[i]
            expected = ("awaiting_registration", 1, str(groups[item][0]),
                        "r" + str(visible.index(item)))
        check((result.state, result.attempt, result.leader, result.record_ref) == expected,
              "OUTCOME")
    actions["receipts"] = len({f.record_ref for f in findings if f.record_ref is not None})
    timing = report["timing"]
    actions["initial_rechecks"] = sum(row["attempts"] for row in timing["groups"]
                                      if row["route"] == "initial_recheck")
    fresh = actions["card_scans"] + actions["rechecks"]
    actions["fresh_scans"] = fresh
    check(fresh == actions["receipts"] == actions["details"] == len(groups)
          == timing["attempts"], "READ_COUNT")
    check(actions["first_scans"] == 1 and actions["finished_scans"] == fresh + 1 and
          actions["card_visits"] == len(surface) * actions["finished_scans"], "PARTIAL_SCAN")
    return findings, actions


def probe():
    totals, baseline, reuse = Counter(), Counter(), Counter()
    for order, visible in _cases():
        original, before = _run(order, visible, False)
        revised, after = _run(order, visible, True)
        check(original == revised, "POSITION_DRIFT")
        check(before["queries"] - after["queries"] == after["rechecks"] - before["rechecks"]
              == after["initial_rechecks"] - before["initial_rechecks"]
              == int(bool(before["receipts"])), "FIRST_QUERY")
        totals["cases"] += 1
        totals["requests"] += len(original)
        totals.update(f.state for f in original)
        baseline.update(before)
        reuse.update(after)
    return dict(totals, baseline=baseline, reuse=reuse)


if __name__ == "__main__":
    print(json.dumps(probe(), sort_keys=True))
