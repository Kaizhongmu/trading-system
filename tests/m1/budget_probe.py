"""Hypothetical action costs on anonymous requests. No sleeping, GUI or real timings."""
from collections import Counter
import json

from trading_system.collection import AXView
from trading_system.core import check
from trading_system.headlines import HeadlineReview, ScreenPlan
from trading_system.screen_plan import ScreenRequest
from trading_system.triage import Target

if __package__:
    from .test_query_reuse import request
    from .test_search_batch import evidence, task
else:
    from test_query_reuse import request
    from test_search_batch import evidence, task


_SOURCES = tuple((i, i + 1, i + 2) for i in range(0, 21, 3))
_SCREENS = tuple(range(21))
_ITEMS = tuple(request(str(k), publisher=f"p{k // 6}", query=f"q{k // 2 % 3}",
                       screen_ref=f"new{k // 2}", version_ref="v") for k in range(42))
CASES = ("one", "two", "review", "approval_timeout", "binding_timeout", "batch_timeout")


def _requests():
    return tuple(ScreenRequest(ScreenPlan(f"o{k}", "apple_news", r.publisher, r.query,
                                          "s", "w", "tab"), "b", "search", f"shared{k // 2}")
                 for k, r in enumerate(_ITEMS))


class _Scenario:
    def __init__(self, case):
        check(case in CASES, "UNKNOWN_CASE")
        self.case = case
        self.cost = 2 if case == "two" else 1
        self.batch_end = 100 if case == "batch_timeout" else 3600
        self.now = self.waited = 0
        self.log = []

    def spend(self, action, index, wait=None):
        check(self.now < self.end, "START_AFTER_CUTOFF")
        self.log.append((action, index))
        if wait is not None:
            delay = min(wait, self.end - self.now)
            self.waited += delay
            self.now += delay
        else:
            self.now += self.cost

    def focus(self, i):
        self.spend("focus", i)
        r = _ITEMS[2 * i]
        return AXView("w", "tab", True, r.publisher, "search", query=r.query, query_focused=True)

    def observe(self, i, initial=False):
        self.spend("observe", i)
        r = _ITEMS[2 * i]
        view = AXView("w", "tab", True, r.publisher, "results", query=r.query,
                      screen_ref=f"old{i}" if initial else r.screen_ref)

        def rows():
            for k in (2 * i, 2 * i + 1):
                check(self.now < self.end, "ROW_AFTER_CUTOFF")
                self.log.append(("row", k))
                t = _ITEMS[k]
                yield dict(publisher=t.publisher, title=t.title,
                           target_ref=t.target_ref, version_ref=t.version_ref)
            self.log.append(("end", i))

        return view, rows()

    def source(self, run, screens, separate):
        self.end = min(self.now + 300, self.batch_end)
        if separate:
            check(run.begin(screens)["status"] == "started", "BEGIN")
        for i in screens:
            status = run.scan(i, search_view=self.focus(i), observe=lambda: self.observe(i, True))
            if status != "scanned":
                check(separate, "JOINT_SCAN")
                return run.finish_source()
        base = 2 * screens[0]
        selected = _ITEMS[base:base + 2 * len(screens)]

        def select(handles):
            check(tuple(g.positions for g in handles) == tuple(((j // 2, j % 2),)
                  for j in range(len(selected))), "LOCAL_POSITION")
            return [(g, task(r, screen_ref=None)) for g, r in zip(handles, selected)]

        def approve(handles):
            delay = 10 if self.case == "review" else 0
            if self.case == "approval_timeout" and 9 in screens:
                delay = 300
            self.spend("approve", screens[0], delay)
            return [(g, Target(str(k), f"p{k // 6}", "apple_news", "s", f"t{k}", f"h{k}",
                               "v", query=f"q{k // 2 % 3}")) for k, g in enumerate(handles, base)]

        proof = frozenset((r.publisher, r.title, r.target_ref, r.version_ref) for r in selected)
        output = run.sequence(verified=proof, select=select, approve=approve)
        entry, series = (output, run) if separate else output
        if entry["status"] != "sequenced":
            return run.finish_source() if separate else entry
        pairs = tuple((j, j + 1) for j in range(0, len(selected), 2))
        check(entry["scopes"] == pairs, "LOCAL_SCOPES")
        for i, pair in zip(screens, pairs):
            def bindings(positions):
                check(positions == pair, "BIND_POSITIONS")
                self.spend("bind", i, 300 if self.case == "binding_timeout" and i == 10 else 0)
                return [task(selected[j]) for j in positions]

            info = series.inspect(pair, search=lambda: self.focus(i), observe=lambda: self.observe(i),
                                  bindings=bindings, reuse_first=True)
            if info["status"] != "inspected":
                break
            while (step := series.take(ax=True)) is not None:
                j, = step.positions
                check(j in pair and step.stage == "recheck" and series.ready(step), "SCOPE")
                opened = series.advance(step, observe=lambda: self.observe(i))
                check(opened is not None and opened.positions == (j,) and opened.stage == "open"
                      and series.ready(opened), "OPEN")

                def detail():
                    self.spend("detail", base + j)
                    return evidence(selected[j], f"r{base + j}")

                check(series.advance(opened, observe=detail) is None, "EXTRA_STEP")
        if separate:
            return run.finish_source()
        report, self.batch = series.finish()
        return report

    def run(self, separate):
        options = dict(approved=_requests(), batch_ref="b", draft=True, untouched=True,
                       no_retries=True, batch_started=0, batch_seconds=self.batch_end,
                       source_seconds=300, retries=1, clock=lambda: self.now)
        self.batch = None
        failed = set()
        if separate:
            from trading_system.publisher_review import PublisherReview
            run = PublisherReview(_requests(), independent=True, unstarted=True, **options)
            check(run.sources() == _SOURCES, "BLOCKS")
            spans = []
            for screens in _SOURCES:
                start = self.now
                terminal = self.source(run, screens, True)
                status = terminal["status"]
                spans.append(self.now - start)
                check(terminal["seconds"] == spans[-1] <= 300, "SOURCE_SECONDS")
                if status == "SOURCE_TIMEOUT":
                    failed.update(screens)
                elif status != "complete":
                    check(status == "BATCH_TIMEOUT", "SOURCE_FAILED")
                    break
            report, self.batch = run.finish()
            check(report["seconds"] == self.now == sum(spans), "BATCH_SECONDS")
        else:
            starts = {r.publisher: 0 for r in _ITEMS}
            run = HeadlineReview.from_requests(_requests(), source_started=starts, **options)
            report = self.source(run, _SCREENS, False)
        check(run.request_groups() == tuple((2 * i, 2 * i + 1) for i in _SCREENS), "ROUTES")
        check(not report["coverage_verified"] and not report["delivered"], "FINAL_SCOPE")
        counts = dict(Counter(a for a, _ in self.log), status=report["status"], elapsed=self.now,
                      waited=self.waited, receipts=0, projected=0, withheld=42, selected_gaps=0)
        if separate:
            counts["source_seconds"] = spans
        if self.batch is None:
            check(report["status"] in ("SOURCE_TIMEOUT", "BATCH_TIMEOUT"), "NO_BATCH")
            if separate:
                for k in range(len(_ITEMS)):
                    try:
                        run.positions_for(k)
                    except ValueError as exc:
                        check(str(exc) == "PUBLISHER_UNFINISHED", "PROJECTION_FAILURE")
                    else:
                        raise AssertionError("PROJECTION_AFTER_FAILURE")
            return counts
        check(report["status"] == "complete", "UNSAFE_PREFIX")
        if separate:
            check([s["status"] for s in report["sources"]] ==
                  ["SOURCE_TIMEOUT" if g[0] in failed else "complete" for g in _SOURCES], "SOURCES")
        findings, summary = self.batch.checkpoint()
        check(not summary["coverage_verified"] and not summary["delivered"], "LOCAL_ONLY")
        if separate:
            first = 0
            for screens, span in zip(_SOURCES, summary["source_ranges"]):
                width = 0 if screens[0] in failed and self.case == "approval_timeout" else 6
                check(span == (first, first + width), "RANGE")
                first += width
            check(len(summary["source_ranges"]) == len(_SOURCES) and first == len(findings), "RANGES")
        rows = iter(findings)
        for k, item in enumerate(_ITEMS):
            projection = run.positions_for(k)
            check(not projection["conflicts"] and not projection["coverage_verified"]
                  and not projection["delivered"], "PROJECTION")
            if k // 2 in failed:
                check(projection["status"] == "SOURCE_TIMEOUT" and not projection["groups"], "ISOLATE")
                if self.case == "approval_timeout":
                    continue
                f = next(rows)
                check(f.target.origin == item.origin and f.state == "gap" and not f.record_ref
                      and f.reason == "SOURCE_TIMEOUT", "TIMEOUT")
                counts["selected_gaps"] += 1
            else:
                check(projection["groups"] == ((0,), (1,)), "POSITION")
                f = next(rows)
                check(f.target == task(item) and f.state == "awaiting_registration"
                      and f.record_ref == f"r{k}" and f.attempt == 1, "READ")
                counts["receipts"] += 1
                counts["projected"] += 1
                counts["withheld"] -= 1
        check(next(rows, None) is None, "EXTRA_ROW")
        return counts


def compare(case):
    joint, blocks = _Scenario(case), _Scenario(case)
    before, after = joint.run(False), blocks.run(True)
    if case in ("one", "review"):
        # Compare one publisher at a time. Only the joint ordering across
        # publishers and the number of independent approvals should change.
        def visits(data, action):
            return [i for a, i in data.log if a == action]
        for action in ("bind", "detail"):
            check(visits(joint, action) == visits(blocks, action), "ORDER")
        for p in range(len(_SOURCES)):
            def trace(data):
                return [(a, i) for a, i in data.log if a != "approve"
                        and i // (6 if a in ("row", "detail") else 3) == p]
            check(trace(joint) == trace(blocks), "VISITS")
    return dict(joint=before, independent=after)


if __name__ == "__main__":
    print(json.dumps({case: compare(case) for case in CASES}, sort_keys=True))
