"""Count queue actions only. No GUI, news, network or elapsed-time measurement.

Run with PYTHONPATH=src python3 -B tests/m1/query_probe.py from the project root.
"""
from dataclasses import replace
import json

from trading_system.collection import AXView, ReadQueue, ReadRequest
from trading_system.core import check
from trading_system.targets import recheck_visible


def _routes(count):
    # Same opaque identifiers as test_collection. Each target needs its own read.
    route = ReadRequest("a", "p", "apple_news", "t", state_ref="s", query="q",
                        screen_ref="frame", title="h")
    return tuple(replace(route, origin=f"a{i}", target_ref=f"t{i}", title=f"h{i}")
                 for i in range(count))


def _results(requests, request):
    # Reconstruct a fresh complete surface, including the other targets.
    surface = AXView("w", "tab", True, request.publisher, "results",
                     screen_ref=request.screen_ref, query=request.query)
    visible = {r.target_ref: dict(publisher=r.publisher, title=r.title, target_ref=r.target_ref,
                                  version_ref=r.version_ref) for r in requests
               if (r.publisher, r.screen_ref, r.query) ==
               (request.publisher, request.screen_ref, request.query)}
    return surface, list(visible.values())


def _run(requests, reuse, *, fault=None):
    queue = ReadQueue(requests, batch_started=0, batch_seconds=3600, source_seconds=300,
                      retries=1, ax_window_ref="w", ax_tab_ref="tab", clock=lambda: 0)
    searches = cards = details = 0
    while (query := queue.take(ax=True)) is not None:
        check(query.stage == "query" and query.attempt == 1, "QUERY_STAGE")
        request = query.group.request

        def observe():
            nonlocal cards
            cards += 1
            surface, visible = _results(requests, request)
            if fault == "missing":
                visible = [r for r in visible if r["target_ref"] != request.target_ref]
            if fault == "ambiguous":
                visible.append(dict(publisher=request.publisher, title=request.title,
                                    target_ref=request.target_ref, version_ref="v"))
            return surface, visible

        recheck = reuse and queue.can_recheck(query)
        check(type(recheck) is bool, "RECHECK_DECISION")
        if recheck:
            opened = recheck_visible(queue, query, observe=observe)
            if fault:
                check(opened is None and queue.take(ax=True) is None
                      and (searches, cards, details) == (1, 2, 1)
                      and [e.status for e in queue.history] == ["read", "gap", "gap"],
                      "UNSAFE_RECHECK")
                return
        else:
            searches += 1
            search = AXView("w", "tab", True, request.publisher, "search",
                            query=request.query, query_focused=True)
            ticket = queue.confirm(query, search)
            check(ticket is not None and ticket.stage == "card", "QUERY_CONFIRM")
            cards += 1
            card = AXView("w", "tab", True, request.publisher, "card", request.target_ref,
                          request.title, request.screen_ref, request.query,
                          version_ref=request.version_ref)
            opened = queue.confirm(ticket, card)
        check(opened is not None and opened is not query and opened.stage == "open"
              and opened.reused_query is recheck and opened.group == query.group
              and cards == details + 1, "FRESH_CARD")
        article = AXView("w", "new", True, request.publisher, "article",
                         request.target_ref, request.title, opened_from="tab",
                         version_ref=request.version_ref)
        details += 1
        entry = queue.complete(opened, record_ref="r" + request.target_ref,
                               target_ref=request.target_ref, version_ref=request.version_ref,
                               state_ref=request.state_ref, view=article)
        check(entry.status == "read" and entry.ticket is opened, "DETAIL_CHECK")
    check(fault is None, "FAULT_NOT_EXERCISED")
    results = queue.outcomes()
    check(tuple(results) == tuple(r.origin for r in requests), "REQUEST_ORDER")
    for r in requests:
        item = results[r.origin]
        check(item.request is r and item.status == "read" and item.attempt == 1
              and item.record_ref == "r" + r.target_ref, "ORIGINAL_RECEIPT")
    # Keep every attempt field in the comparison except the intentional path marker.
    history = tuple(replace(e, ticket=replace(e.ticket, reused_query=False))
                    for e in queue.history)
    check(len(history) == cards == details == len({r.target_ref for r in requests}),
          "READ_COUNT")
    return searches, results, history


def _compare(requests, expected_searches):
    before, original, history = _run(requests, False)
    after, optimized, replay = _run(requests, True)
    check(before == len(history) and after == expected_searches, "SEARCH_COUNT")
    check(original == optimized and history == replay, "RECEIPT_DRIFT")
    return dict(baseline_searches=before, optimized_searches=after, rechecks=before - after,
                cards=len(history), details=len(history), receipts=len(history),
                original_requests=len(original))


def probe():
    # A failed second match must stop the lane, including its queued third target.
    for fault in ("missing", "ambiguous"):
        _run(_routes(3), True, fault=fault)
    many = _routes(8)
    rows = _routes(4)
    cases = {
        "single": (_routes(1), 1),
        "same_screen": (many, 1),
        "shared_origins": (many + tuple(replace(r, origin="b" + r.origin) for r in many), 1),
        "screen_pairs": (tuple(replace(r, screen_ref=str(i // 2)) for i, r in enumerate(rows)), 2),
        "missing_state": (tuple(replace(r, state_ref=None) for r in rows), len(rows)),
        "missing_screen": (tuple(replace(r, screen_ref=None, version_ref="v") for r in rows),
                           len(rows)),
    }
    for field in ("screen_ref", "state_ref", "publisher", "query"):
        changed = tuple(replace(r, **{field: str(i)}) for i, r in enumerate(rows))
        cases["different_" + field] = (changed, len(rows))
    return {name: _compare(*args) for name, args in cases.items()}


if __name__ == "__main__":
    print(json.dumps(probe(), sort_keys=True))
