"""Anonymous review positions only. No searches, articles or elapsed-time estimates.

Run PYTHONPATH=src python3 -B -S tests/m1/headline_probe.py from the project root.
"""
import json

from trading_system.collection import AXView
from trading_system.core import check
from trading_system.headlines import HeadlineReview, ScreenPlan


# A screen supplies publisher, query, purpose and the complete visible sequence.
# Each card supplies publisher, title, resource and optional revision, in that order.
A = ("p", "h", "a", "v")
B = ("p", "h", "b", "v")
OTHER_VERSION = ("p", "h", "a", "u")
NO_VERSION = ("p", "h", "a", None)


def _screens():
    c, d, e = ("p", "c", "c", "v"), ("p", "d", "d", None), ("p", "e", "e", "v")
    r = ("r", "i", "i", "v")
    v, n = OTHER_VERSION, NO_VERSION
    return (
        ("p", "q", "s", (A, B, A, n, v, c, d, e, r)),
        ("p", "q", "s", (n, A, v, B, d, e, B, n)),
        ("p", "other", "s", (A, B, v, n, c, e)),
        ("p", "q", "other", (A, v, n, B, d)),
        # Late contradictions include an alternate title and two publisher changes.
        ("r", "q", "s", (r, r, ("r", "d", "d", None), ("p", "x", "c", "v"),
                         A, ("z", "e", "e", "v"))),
    )


def _reference(screens, verified):
    """Exhaustively compare each eligible occurrence to all cards, including later ones."""
    rows = [((i, j), row) for i, screen in enumerate(screens) for j, row in enumerate(screen[3])]
    groups, conflicts = [], []
    for pos, row in rows:
        i, _ = pos
        if row[0] != screens[i][0]:
            continue
        if any(other[2:] == row[2:] and other[:2] != row[:2] for _, other in rows):
            conflicts.append(pos)
            continue
        for group in groups:
            page, slot = group[0]
            if screens[page][:3] != screens[i][:3] or screens[page][3][slot] != row:
                continue
            if page == i or (row[3] and row in verified):
                group.append(pos)
                break
        else:
            groups.append([pos])
    return groups, conflicts


def compare(screens, verified):
    # The original plan has no titles, resources, versions or card positions.
    plans = tuple(ScreenPlan(str(i), "apple_news", publisher, query, purpose, "w", "tab")
                  for i, (publisher, query, purpose, _) in enumerate(screens))
    review = HeadlineReview(plans, approved=plans, source_started={s[0]: 0 for s in screens},
                            batch_started=0, source_seconds=300, batch_seconds=3600,
                            retries=1, clock=lambda: 1)
    observed, completed, visits, in_scope = [], [], [], []

    def cards(i):
        publisher, _, _, rows = screens[i]
        for j, (source, title, resource, version) in enumerate(rows):
            visits.append((i, j))
            if source == publisher:
                in_scope.append((i, j))
            row = dict(publisher=source, title=title, target_ref=resource)
            if version is not None or j % 2:
                row["version_ref"] = version
            yield row
        completed.append(i)

    def observe(i):
        observed.append(i)
        publisher, query, _, _ = screens[i]
        view = AXView("w", "tab", True, publisher, "results", query=query, screen_ref=f"f{i}")
        return view, cards(i)

    for i, (publisher, query, _, _) in enumerate(screens):
        view = AXView("w", "tab", True, publisher, "search", query=query, query_focused=True)
        status = review.scan(i, search_view=view, observe=lambda index=i: observe(index))
        check(status == "scanned", "SCREEN_STATUS")
    result = review.finish(verified=verified)
    check(result["status"] == "review" and not result["coverage_verified"]
          and not result["delivered"], "REVIEW_ONLY")
    groups, conflicts = result["groups"], result["conflicts"]
    check(observed == completed == list(range(len(screens))), "SCREEN_TRAVERSAL")
    check(visits == [(i, j) for i, s in enumerate(screens) for j in range(len(s[3]))],
          "CARD_TRAVERSAL")
    check((groups, conflicts) == _reference(screens, verified), "POSITION_DRIFT")
    reviewable = [pos for group in groups for pos in group]
    check(sorted(reviewable + conflicts) == in_scope, "MISSING_OR_EXTRA_POSITION")
    counts = dict(verified_versions=len(verified), screens=len(screens), complete_scans=len(completed),
                  card_visits=len(visits), outside_positions=len(visits) - len(in_scope),
                  in_scope_positions=len(in_scope), conflict_positions=len(conflicts),
                  reviewable_positions=len(reviewable), review_groups=len(groups))
    return counts, groups, conflicts


def probe():
    # Three alternative checks of the same batch. Do not sum their position counts.
    return [compare(_screens(), frozenset(keys))[0] for keys in ((), (A,), (A, B, OTHER_VERSION))]


if __name__ == "__main__":
    print(json.dumps(probe(), sort_keys=True))
