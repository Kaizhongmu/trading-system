"""Coordinator-only reconciliation of authorized selections against a sealed source ledger."""
from __future__ import annotations

from dataclasses import replace

from .core import check


def _verify(value):
    check(value, "SOURCE_ACCOUNTING")


def _totals(status, source, rows):
    waiting = [r for r in rows if r.state == "awaiting_registration"]
    return dict(source=source, status=status, selected=len(rows), awaiting_registration=len(waiting),
                withheld=len(rows) - len(waiting), read_groups=len({r.leader for r in waiting}))


def _by_screen(selected, *, occurrences, screens, plans, targets, rows, start, status, pins):
    """Keep every occurrence of an authorized resource within its original query and purpose."""
    wanted = {((t.publisher, t.query, t.state_ref), t.target_ref): [] for t, _ in selected}
    _verify(len(wanted) == len(selected))
    for ref, pos in occurrences:
        local, card = pos
        _verify(type(local) is int and 0 <= local < len(screens)
                and type(card) is int and card >= 0)
        path = wanted.get((plans[screens[local]].scope, ref))
        if path is not None:
            path.append(pos)
    by_screen = [[] for _ in screens]
    for n, (original, group) in enumerate(selected):
        index = start + n
        finding = rows[index]
        _verify(finding.target == targets[n] and original.channel == "apple_news"
                and replace(finding.target, screen_ref=None) == original)
        waiting = finding.state == "awaiting_registration"
        _verify(waiting == (index in pins))
        if waiting:
            pin = pins[index]
            _verify(status == "complete" and pin.position == index and pin.target == finding.target
                    and pin.record_ref == finding.record_ref and pin.leader == finding.leader
                    and pin.attempt == finding.attempt)
        key = (original.publisher, original.query, original.state_ref), original.target_ref
        _verify(group and tuple(wanted[key]) == group)
        parts = {}
        for local, card in group:
            parts.setdefault(local, []).append(card)
        for local, cards in parts.items():
            by_screen[local].append((index, tuple(cards), waiting))
    return by_screen


def _ledger(blocks, *, plans, groups, sources, views, spans, rows, pins):
    """Called inside finish, before the original final clock check. No clock or API calls."""
    _verify(len(blocks) == len(sources) == len(spans) and len(plans) == len(groups))
    reports, requests = [], []
    next_screen = next_row = 0
    for i, (status, routes, batch, targets, selected) in enumerate(blocks):
        screens = sources[i]
        start, end = spans[i]
        _verify(screens and screens == tuple(range(next_screen, next_screen + len(screens))))
        _verify(screens[-1] < len(groups) and routes.requests == tuple(groups[s] for s in screens))
        _verify(start == next_row and start <= end <= len(rows)
                and end - start == len(selected) == len(targets))
        _verify(status in ("complete", "NO_VERIFIED_GROUP", "SOURCE_TIMEOUT")
                and (batch is not None) == (status == "complete"))
        _verify(status != "NO_VERIFIED_GROUP" or not selected)
        # Each block uses source-local screen and target numbers. The offset
        # comes from the actual findings, never from a predicted visit count.
        by_screen = _by_screen(selected, occurrences=views.occurrences(i) if selected else (),
                               screens=screens, plans=plans, targets=targets, rows=rows,
                               start=start, status=status, pins=pins)
        offset = 0
        for local, physical in enumerate(screens):
            # One selected resource can occur on several screens and each
            # screen can serve several applicants. Count it once in totals.
            pieces = by_screen[local]
            projection = routes.read(offset, status)
            offset += len(groups[physical])
            visible = set(projection["groups"])
            conflicts = set(projection["conflicts"])
            pending = []
            for index, cards, waiting in pieces:
                if waiting:
                    _verify(cards in visible and conflicts.isdisjoint(cards))
                    pending.append((index, cards))
                visible.discard(cards)
            # Keep one immutable row/card projection per physical screen.
            # Expand user-facing copies only on a coordinator's explicit read.
            positions = tuple(pending)
            for request in groups[physical]:
                _verify(request == len(requests))
                requests.append(dict(
                    request=request, source=i, screen=physical, source_status=status,
                    selected=len(pieces), withheld=len(pieces) - len(pending),
                    conflicts=len(conflicts) if status == "complete" else None,
                    unselected=len(visible) if status == "complete" else None,
                    waiting=positions))
        reports.append(_totals(status, i, rows[start:end]))
        next_screen, next_row = screens[-1] + 1, end
    _verify(next_screen == len(plans) and next_row == len(rows))
    return dict(status="reconciled", selected=len(rows), awaiting_registration=len(pins),
                withheld=len(rows) - len(pins), read_groups=sum(r["read_groups"] for r in reports),
                sources=tuple(reports), requests=tuple(requests),
                authorized=False, coverage_verified=False, delivered=False)
