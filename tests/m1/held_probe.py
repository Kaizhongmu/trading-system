"""One fresh observation per step. Offline call counts only, no real searches or timing."""
from collections import Counter
import json

from trading_system.collection import AXView
from trading_system.core import check
from trading_system.headlines import ScreenPlan
from trading_system.publisher_review import PublisherReview
from trading_system.screen_plan import ScreenRequest
from trading_system.triage import Target

if __package__:
    from .test_query_reuse import request
    from .test_search_batch import evidence, task
else:
    from test_query_reuse import request
    from test_search_batch import evidence, task


_SOURCES = tuple((i,) for i in range(7))
_ITEMS = tuple(request(str(k), publisher=f"p{k // 2}", version_ref="v", screen_ref=f"live-{k // 2}")
               for k in range(14))


def _requests():
    return tuple(ScreenRequest(ScreenPlan(f"a{i}", "apple_news", f"p{i}", "q", "s", "w", "tab"),
                               "batch", "search") for (i,) in _SOURCES)


def _run(held, tail):
    if held:
        from trading_system.held_screen import HeldScreen, ScreenHold

    run = PublisherReview(_requests(), approved=_requests(), batch_ref="batch", draft=True,
                          untouched=True, no_retries=True, independent=True, unstarted=True,
                          batch_started=0, batch_seconds=3600, source_seconds=300, retries=1,
                          clock=lambda: 1)
    check(run.sources() == _SOURCES and run.request_groups() == _SOURCES, "PLAN")
    log, controls = [], Counter()
    for (i,) in _SOURCES:
        start = 2 * i
        pair = _ITEMS[start:start + 2]
        pub, screen = pair[0].publisher, pair[0].screen_ref
        check(run.begin((i,))["status"] == "started", "BEGIN")

        def focus():
            log.append(("focus", i))
            return AXView("w", "tab", True, pub, "search", query="q", query_focused=True)

        def hold(stage):
            controls[stage + "_hold"] += 1
            return ScreenHold("batch", f"a{i}", "s", "mode", f"session-{i}", screen, True)

        def surface(ref):
            return AXView("w", "tab", True, pub, "results", screen_ref=ref, query="q")

        def before():
            log.append(("before", i))
            return surface(screen), hold("before")

        def observe(stage):
            log.append(("observe", i, stage))
            view = surface(f"old-{i}" if stage == "scan" and not held else screen)

            def rows():
                order = (start, start + 1) if stage == "scan" else (start + 1, start)
                changed = i == 6 and stage == tail
                if changed or (i == 6 and stage == "second" and tail in ("inspect", "first")):
                    order += (0,)  # A later return to the initial version cannot clear a conflict.
                for k in order:
                    r = _ITEMS[k]
                    version = "w" if changed and k == 0 else r.version_ref
                    log.append(("row", i, stage, k, version))
                    yield dict(publisher=r.publisher, title=r.title,
                               target_ref=r.target_ref, version_ref=version)
                log.append(("end", i, stage))

            if held and stage in ("scan", "inspect"):
                return HeldScreen(view, rows(), hold(stage))
            return view, rows()

        check(run.scan(i, search_view=focus(), observe=lambda: observe("scan")) == "scanned", "SCAN")

        def record_groups(action, groups):
            positions = tuple(g.positions for g in groups)
            check(positions == (((0, 0),), ((0, 1),)), "LOCAL_POSITION")
            log.append((action, i, positions))

        def select(groups):
            record_groups("select", groups)
            return [(g, task(r, screen_ref=None)) for g, r in zip(groups, pair)]

        def approve(groups):
            record_groups("approve", groups)
            return [(g, Target(str(k), pub, "apple_news", "s", f"t{k}", f"h{k}", "v", query="q"))
                    for k, g in enumerate(groups, start)]

        def bind(positions):
            check(positions == (0, 1), "BIND_POSITIONS")
            log.append(("bind", i, positions))
            return [task(pair[k]) for k in positions]

        proof = frozenset((r.publisher, r.title, r.target_ref, r.version_ref) for r in pair)
        info = run.sequence(verified=proof, select=select, approve=approve)
        check(info["status"] == "sequenced" and info["scopes"] == ((0, 1),), "APPROVAL")
        common = dict(observe=lambda: observe("inspect"), bindings=bind, reuse_first=True)
        if held:
            approval = ScreenHold("batch", f"a{i}", "s", "mode", f"session-{i}", f"live-{i}", True)
            controls["approved_hold"] += 1
            scan = run.inspect_here((0, 1), approved_hold=approval, before=before, **common)
            check(scan.get("in_place") is True and scan["search_seconds"] is None
                  and scan["before_seconds"] == 0, "HELD_CONFIRMATION")
        else:
            scan = run.inspect((0, 1), search=focus, **common)
            check(not scan.get("in_place") and scan["search_seconds"] == 0, "SEARCH_CONFIRMATION")
        check(scan["status"] == "inspected" and scan["offered"] and scan["bound"] == 2, "BIND")
        for j, item in enumerate(pair):
            step = run.take(ax=True)
            check(step and step.positions == (j,) and step.stage == "recheck" and run.ready(step),
                  "RECHECK")
            opened = run.advance(step, observe=lambda: observe(("first", "second")[j]))
            check(opened and opened.positions == (j,) and opened.stage == "open" and run.ready(opened),
                  "OPEN")

            def detail():
                log.append(("detail", i, j))
                return evidence(item, f"r{start + j}")

            check(run.advance(opened, observe=detail) is None, "EXTRA")
        check(run.take(ax=True) is None and run.finish_source()["status"] == "complete", "SOURCE")

    report, result = run.finish()
    check(report["status"] == "complete" and result is not None, "COMPLETE")
    findings, summary = result.checkpoint()
    projections = tuple(run.positions_for(i) for (i,) in _SOURCES)
    check(all(not r["coverage_verified"] and not r["delivered"]
              for r in (report, summary, *projections)), "LOCAL_ONLY")
    check(len(findings) == len(_ITEMS) and summary["source_ranges"]
          == tuple((2 * i, 2 * i + 2) for (i,) in _SOURCES), "RANGES")
    for k, f in enumerate(findings):
        expected = (("gap", "DOCUMENT_CONFLICT", None) if tail and not k
                    else ("awaiting_registration", None, f"r{k}"))
        check(f.target == task(_ITEMS[k]) and (f.state, f.reason, f.record_ref) == expected, "FINDING")
    for i, p in enumerate(projections):
        groups, conflicts = (((1,),), (0,)) if tail and not i else (((0,), (1,)), ())
        check(p["status"] == "review" and p["groups"] == groups and p["conflicts"] == conflicts,
              "PROJECTION")
    counts = Counter(before=0, approved_hold=0)
    counts.update(e[0] for e in log)
    counts.update(controls)
    counts.update(receipts=sum(f.record_ref is not None for f in findings),
                  withdrawn=sum(len(p["conflicts"]) for p in projections))
    check(counts["receipts"] == summary["read_groups"] and not summary["fallback_requests"],
          "SUMMARY")
    comparable = [("precheck", i) if a in ("focus", "before") else (a, i, *rest)
                  for a, i, *rest in log]
    return counts, (comparable, findings, summary, projections)


def compare(tail=None):
    check(tail in (None, "inspect", "first", "second"), "TAIL")
    ordinary, expected = _run(False, tail)
    held, actual = _run(True, tail)
    check(actual == expected, "DIFFERENTIAL")
    return dict(ordinary=ordinary, held=held)


if __name__ == "__main__":
    print(json.dumps({s or "normal": compare(s) for s in (None, "inspect", "first", "second")},
                     sort_keys=True))
