"""Anonymous, offline responses to the manual desk. No UI, real timing or live authorization."""
from collections import Counter, deque
from itertools import groupby
import json

from trading_system.collection import AXView
from trading_system.core import check
from trading_system.publisher_review import PublisherReview
from trading_system.screen_summary import screen_summary
from trading_system.triage import Target

if __package__:
    from .budget_probe import _ITEMS, _Scenario, _requests, evidence, task
else:
    from budget_probe import _ITEMS, _Scenario, _requests, evidence, task


CASES = ("one", "approval_timeout", "binding_timeout")
# Independent anonymous card order. The desk must use the actual local
# scopes and ticket positions, never infer their widths from the request count.
_PAGES = tuple(tuple(k for k, _ in group) for _, group in
               groupby(enumerate(_ITEMS), key=lambda pair: pair[1].screen_ref))


def _passive(info):
    check(all(info[k] is False for k in ("authorized", "coverage_verified", "delivered")), "PASSIVE")


class _Desk(_Scenario):
    def __init__(self, case):
        super().__init__(case)
        self.ticks, self.prompts = [], Counter()

    def clock(self):
        self.ticks.append((self.now, len(self.log)))
        return self.now

    def _focus(self, screen):
        self.spend("focus", screen)
        item = _ITEMS[_PAGES[screen][0]]
        return AXView("w", "tab", True, item.publisher, "search", query=item.query, query_focused=True)

    def _observe(self, screen, initial=False):
        self.spend("observe", screen)
        page = _PAGES[screen]
        first = _ITEMS[page[0]]
        view = AXView("w", "tab", True, first.publisher, "results", query=first.query,
                      screen_ref=f"old{screen}" if initial else first.screen_ref)

        def cards():
            for k in page:
                check(self.now < self.end, "ROW_AFTER_CUTOFF")
                self.log.append(("row", k))
                item = _ITEMS[k]
                yield dict(publisher=item.publisher, title=item.title, target_ref=item.target_ref,
                           version_ref=item.version_ref)
            self.log.append(("end", screen))

        return view, cards()

    def _choose(self, run, source, screens):
        order = tuple((screen, k) for screen in screens for k in _PAGES[screen])
        positions = tuple(((j, c),) for j, screen in enumerate(screens)
                          for c in range(len(_PAGES[screen])))
        proof = frozenset((r.publisher, r.title, r.target_ref, r.version_ref)
                          for r in (_ITEMS[k] for _, k in order))

        def select(groups):
            check(tuple(g.positions for g in groups) == positions, "SELECTION")
            return [(g, task(_ITEMS[k], screen_ref=None)) for g, (_, k) in zip(groups, order)]

        def approve(groups):
            self.spend("approve", screens[0], 300 if source == 3 and self.case == "approval_timeout" else 0)
            permissions = _requests()
            sheet = []
            for group, (_, k) in zip(groups, order):
                plan = permissions[k].plan
                sheet.append((group, Target(str(k), plan.publisher, plan.channel, plan.state_ref,
                                            f"t{k}", f"h{k}", "v", query=plan.query)))
            return sheet

        report = run.sequence(verified=proof, select=select, approve=approve)
        check(report["status"] in ("sequenced", "SOURCE_TIMEOUT"), "SEQUENCE")
        return order, deque(report.get("scopes", ()))

    def _inspect(self, run, source, screens, positions, order):
        screen, = {order[j][0] for j in positions}

        def bind(hits):
            check(hits == positions, "BIND_POSITIONS")
            late = self.case == "binding_timeout" and source == 3 and screen == screens[1]
            self.spend("bind", screen, 300 if late else 0)
            return [task(_ITEMS[order[j][1]]) for j in hits]

        info = run.inspect(positions, search=lambda: self._focus(screen), observe=lambda: self._observe(screen),
                           bindings=bind, reuse_first=True)
        check(info["status"] in ("inspected", "SOURCE_TIMEOUT"), "INSPECTION")

    def _reply(self, run, hint, step, order):
        check(step is not None and (hint["positions"], hint["stage"], hint["attempt"])
              == (step.positions, step.stage, step.attempt) and run.ready(step), "LIVE_TICKET")
        j, = step.positions
        screen, k = order[j]

        def detail():
            self.spend("detail", k)
            return evidence(_ITEMS[k], f"r{k}")

        answers = {"recheck": lambda: self._observe(screen), "open": detail}
        return run.advance(step, observe=answers[step.stage])

    def _respond(self, run, plan):
        step = None
        completed = 0
        while True:
            before = len(self.ticks), len(self.log)
            hint = run.prompt()
            _passive(hint)
            check(before == (len(self.ticks), len(self.log)), "PROMPT_SIDE_EFFECT")
            action, source = hint["action"], hint["source"]
            self.prompts[action] += 1
            if action == "finish":
                check(source is None and not hint.get("halted") and completed == len(plan["sources"]), "FINISH")
                return
            check(source == completed, "SOURCE_ORDER")
            if action == "begin":
                screens = hint["screens"]
                check(screens == plan["sources"][source], "BEGIN_ORDER")
                self.end = min(self.batch_end, self.now + 300)
                check(run.begin(screens)["status"] == "started", "BEGIN")
            elif action == "scan":
                i = hint["screen"]
                planned = plan["steps"][i]
                check(i in screens and hint["kind"] == planned["action"] == "search"
                      and hint["requests"] == planned["requests"], "SCAN_ORDER")
                status = run.scan(i, search_view=self._focus(i), observe=lambda: self._observe(i, True))
                check(status == "scanned", "SCAN")
            elif action == "sequence":
                order, scopes = self._choose(run, source, screens)
            elif action == "inspect":
                check(scopes and hint["positions"] == scopes.popleft(), "SCOPE_ORDER")
                self._inspect(run, source, screens, hint["positions"], order)
            elif action == "take":
                check(step is None, "EXTRA_TICKET")
                step = run.take(ax=True)
                check(step is not None, "MISSING_TICKET")
            elif action == "ticket":
                step = self._reply(run, hint, step, order)
            else:
                check(action == "finish_source" and step is None, "SOURCE_END")
                status = run.finish_source()["status"]
                check(status == "SOURCE_TIMEOUT" or status == "complete" and not scopes, "SOURCE_STATUS")
                completed += 1

    def exercise(self, desk):
        requests = _requests()
        options = dict(approved=_requests(), batch_ref="b", draft=True, untouched=True,
                       no_retries=True, independent=True, unstarted=True)
        if desk:
            self.plan = screen_summary(requests, **options)
            _passive(self.plan)
            check(self.plan["status"] == "publisher_plan", "PLAN")
        book = PublisherReview(requests, **options, batch_started=0, batch_seconds=self.batch_end,
                               source_seconds=300, retries=1, clock=self.clock)
        if desk:
            self._respond(book, self.plan)
        else:
            for screens in book.sources():
                self.source(book, screens, True)  # Original independent-publisher control.
        report, result = book.finish()
        check(report["status"] == "complete" and result is not None, "BATCH_END")
        projections = tuple(book.positions_for(k) for k in range(len(requests)))
        if desk:
            self.account = result.accounting()
        return report, result.checkpoint(), projections


def _reconcile(desk, report, checkpoint, projections):
    rows, summary = checkpoint
    account, plan = desk.account, desk.plan
    _passive(account)
    check(account["status"] == "reconciled" and len(account["requests"]) == len(projections)
          and len(account["sources"]) == len(plan["sources"]) == len(report["sources"]), "LEDGER")
    index = waiting = checked = 0
    for source, screens in enumerate(plan["sources"]):
        status = report["sources"][source]["status"]
        expired = source == 3 and desk.case in ("approval_timeout", "binding_timeout")
        check(status == ("SOURCE_TIMEOUT" if expired else "complete"), "TIMEOUT_SOURCE")
        start, prior = index, waiting
        for screen in screens:
            entries = []
            width = 0
            for card, k in enumerate(_PAGES[screen]):
                if status == "SOURCE_TIMEOUT" and desk.case == "approval_timeout":
                    continue
                row = rows[index]
                check(row.target.origin == _ITEMS[k].origin, "ORIGINAL_TARGET")
                if status == "complete":
                    check(row.state == "awaiting_registration" and row.record_ref == f"r{k}", "RECEIPT")
                    entries.append(dict(row=index, cards=(card,)))
                else:
                    check(row.state == "gap" and not row.record_ref and row.reason == status, "WITHHELD")
                index += 1
                width += 1
            waiting += len(entries)
            for request in plan["steps"][screen]["requests"]:
                line = account["requests"][request]
                counts = (line["conflicts"], line["unselected"])
                check(all(n is None if expired else type(n) is int and n == 0 for n in counts), "SCREEN_COUNTS")
                check(request == checked and line["request"] == request and line["screen"] == screen
                      and line["source"] == source and line["source_status"] == status
                      and line["waiting"] == tuple(entries) and line["selected"] == width
                      and line["withheld"] == width - len(entries)
                      and projections[request]["groups"] == tuple(e["cards"] for e in entries), "APPLICANT")
                checked += 1
        block = account["sources"][source]
        selected, available = index - start, waiting - prior
        check((block["source"], block["status"], block["selected"], block["awaiting_registration"],
               block["withheld"]) == (source, status, selected, available, selected - available), "SOURCE_COUNTS")
    check(index == len(rows) == account["selected"] and checked == plan["requests"]
          and waiting == account["awaiting_registration"] and index - waiting == account["withheld"]
          and summary["read_groups"] == account["read_groups"], "TOTALS")
    return dict(requests=checked, screens=plan["screens"], publishers=plan["publishers"],
                selected=index, receipts=waiting, withheld=index - waiting, read_groups=account["read_groups"],
                clocks=len(desk.ticks), actions=dict(Counter(a for a, _ in desk.log)), prompts=dict(desk.prompts))


def compare(case):
    check(case in CASES, "CASE")
    control, desk = _Desk(case), _Desk(case)
    original, guided = control.exercise(False), desk.exercise(True)
    check(control.log == desk.log and control.ticks == desk.ticks, "ACTION_CLOCK_ORDER")
    check(original == guided, "TERMINAL_RESULTS")
    return _reconcile(desk, *guided)


if __name__ == "__main__":
    print(json.dumps({case: compare(case) for case in CASES}, sort_keys=True))
