"""Compare authorized requests with one hand-planned visit per physical screen.

Run PYTHONPATH=src python3 -B -S tests/m1/shared_probe.py. Anonymous controls only.
No application, contents, delivery or estimates of operator time.
"""
from dataclasses import replace
import json

from trading_system.collection import AXView
from trading_system.core import check
from trading_system.headlines import HeadlineReview, ScreenPlan
from trading_system.screen_plan import ScreenRequest

if __package__:
    from .headline_probe import A, B, OTHER_VERSION, _screens
else:
    from headline_probe import A, B, OTHER_VERSION, _screens


def mixed():
    first, scroll, query, purpose, last = _screens()
    # Independently observed rescan. The last screen changes earlier conflicts.
    rescan = ("p", "q", "s", (B, OTHER_VERSION, A))
    screens = (first, scroll, rescan, query, purpose, last)
    actions = ("search", "scroll", "rescan", "search", "search", "search")
    sheet = (
        ("p", "q", "s", "search", "a", None),
        ("p", "q", "s", "search", "a", None),
        ("p", "q", "s", "scroll", None, "r1"),
        ("p", "q", "s", "rescan", None, None),
        ("p", "other", "s", "search", "b", None),
        ("p", "other", "s", "search", "b", None),
        ("p", "other", "s", "search", "b", None),
        ("p", "q", "other", "search", None, None),
        ("r", "q", "s", "search", "c", None),
        ("r", "q", "s", "search", "c", None),
    )
    routes = ((0, 1), (2,), (3,), (4, 5, 6), (7,), (8, 9))
    return screens, actions, sheet, routes, frozenset({A, B, OTHER_VERSION})


def seven(shared):
    scopes = [(f"p{i}", f"q{j}", "s") for i in range(7) for j in range(3)]
    screens = tuple((p, q, s, tuple((p, "h", f"{p}-{k}", "v") for k in range(48)))
                    for p, q, s in scopes)
    copies = 2 if shared else 1
    sheet = tuple((*scope, "search", f"m{i}" if shared else None, None)
                  for i, scope in enumerate(scopes) for _ in range(copies))
    routes = tuple(tuple(range(i, i + copies)) for i in range(0, len(sheet), copies))
    proofs = frozenset(rows[0] for _, _, _, rows in screens)
    return screens, ("search",) * len(screens), sheet, routes, proofs


def _requests(sheet):
    return tuple(ScreenRequest(ScreenPlan(f"r{i}", "apple_news", p, q, state, "w", "tab"),
                               "batch", action, shared_ref=share, after=after)
                 for i, (p, q, state, action, share, after) in enumerate(sheet))


def _run(case, automatic, fault):
    screens, actions, sheet, routes, proofs = case
    events, samples, timing = [], [], []
    end = False

    def clock():
        value = fault if end and fault is not None else 10 + len(samples) / 256
        samples.append((len(events), value))
        return value

    options = dict(source_started={s[0]: 0 for s in screens}, batch_started=0,
                   source_seconds=300, batch_seconds=3600, retries=1, clock=clock)
    if automatic:
        packet = HeadlineReview.from_requests(
            _requests(sheet), approved=_requests(sheet), batch_ref="batch",
            draft=True, untouched=True, no_retries=True, **options)
        check(packet.request_groups() == routes, "REQUEST_ROUTE")
    else:
        plans = tuple(ScreenPlan(f"m{i}", "apple_news", p, q, s, "w", "tab")
                      for i, (p, q, s, _) in enumerate(screens))
        packet = HeadlineReview(plans, approved=tuple(map(replace, plans)), **options)

    def cards(i, rows):
        nonlocal end
        for j, (publisher, title, ref, version) in enumerate(rows):
            events.append(("card", i, j))
            yield dict(publisher=publisher, title=title, target_ref=ref, version_ref=version)
        events.append(("end", i))
        end = i == len(screens) - 1

    def observe(i, view, rows):
        events.append(("observe", i))
        return view, cards(i, rows)

    previous = None
    for i, (p, q, _, rows) in enumerate(screens):
        events.append((actions[i], i))
        before = (replace(previous) if actions[i] == "scroll" else
                  AXView("w", "tab", True, p, "search", query=q, query_focused=True))
        view = AXView("w", "tab", True, p, "results", query=q, screen_ref=f"f{i}")
        status = packet.scan(i, search_view=before, observe=lambda: observe(i, view, rows))
        events.append((status, i))
        timing.append(packet.timing())
        if status != "scanned":
            break
        previous = view
    if automatic:
        try:
            packet.positions_for(0)
        except ValueError as exc:
            check(str(exc) == "REVIEW_UNFINISHED", "UNFINISHED_STATUS")
        else:
            raise AssertionError("EARLY_RELEASE")
    events.append(("finish",))
    report = packet.finish(verified=proofs)
    timing.append(packet.timing())
    return packet, (events, samples, timing, report)


def compare(case, fault=None):
    screens, _, sheet, routes, _ = case
    _, manual = _run(case, False, fault)
    packet, actual = _run(case, True, fault)
    events, samples, timing, report = actual
    check(actual == manual, "PHYSICAL_REVIEW_DRIFT")
    check(not report["coverage_verified"] and not report["delivered"], "REVIEW_ONLY")
    visits = [e[1:] for e in events if e[0] == "card"]
    check(visits == [(i, j) for i, s in enumerate(screens) for j in range(len(s[3]))], "VISITS")
    groups, conflicts = report["groups"], report["conflicts"]
    if fault is None:
        inside = [(i, j) for i, s in enumerate(screens) for j, row in enumerate(s[3]) if s[0] == row[0]]
        check(report["status"] == "review" and
              sorted([pos for group in groups for pos in group] + conflicts) == inside, "PARTITION")
    else:
        check(not groups and not conflicts and report["status"] != "review", "PARTIAL_RELEASE")

    projected = []
    for i, originals in enumerate(routes):
        local = [tuple(j for page, j in group if page == i) for group in groups]
        expected = dict(status=report["status"], groups=tuple(g for g in local if g),
                        conflicts=tuple(j for page, j in conflicts if page == i),
                        coverage_verified=False, delivered=False)
        for index in originals:
            position = packet.positions_for(index)
            check(position == expected, "REQUEST_POSITIONS")
            projected.append(position)
    check(len(projected) == len(sheet) and actual == manual, "ROUTING_SIDE_EFFECT")
    counts = dict(requests=len(projected), physical_screens=sum(e[0] == "observe" for e in events),
                  complete_screens=timing[-1]["counts"]["complete_screens"],
                  shared_screens=sum(len(r) > 1 for r in routes), card_visits=len(visits),
                  groups=len(groups), grouped_positions=sum(map(len, groups)),
                  conflicts=len(conflicts), clock_samples=len(samples),
                  routed_positions=sum(len(g) for r in projected for g in r["groups"]),
                  routed_conflicts=sum(len(r["conflicts"]) for r in projected))
    for action in ("search", "rescan", "scroll"):
        counts[action] = sum(e[0] == action for e in events)
    return counts, report, projected


def probe():
    return dict(mixed=compare(mixed())[0], separate=compare(seven(False))[0],
                shared=compare(seven(True))[0])


if __name__ == "__main__":
    print(json.dumps(probe(), sort_keys=True))
