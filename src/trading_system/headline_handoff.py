"""One final, separately authorized search batch. No screen access or persistence."""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import partial
from types import MethodType, MethodWrapperType

from .collection import _ClockFault
from .core import check
from .discovery import _InvalidClock
from .headlines import HeadlineReview, _valid_before
from .search_batch import SearchBatch
from .targets import _observation_pair
from .triage import Target


@dataclass(frozen=True, eq=False)
class ReviewGroup:
    """Position-only handle. Identity belongs to the current, live review."""

    positions: tuple


def _same_reader(left, right):
    """Reject obvious reuse without invoking application-defined equality."""
    def unwrapped(fn):
        while True:
            if type(fn) is partial and not fn.args and not fn.keywords:
                fn = fn.func
            elif type(fn) in (MethodType, MethodWrapperType) and fn.__name__ == "__call__":
                fn = fn.__self__
            else:
                return fn

    left, right = unwrapped(left), unwrapped(right)
    return (left is right or (type(left) is type(right) is MethodType
            and left.__self__ is right.__self__ and left.__func__ is right.__func__))


def _choices(reader, handles, fixed, check_time):
    """Freeze an independently supplied sheet and compare every group to the original."""
    check_time()
    try:
        answer = reader(handles)
    except Exception:
        answer = None
    check_time()
    if answer is None:
        return None
    if type(answer) not in (tuple, list):
        return False
    sheet, origins = {}, set()
    for pair in answer:
        check_time()
        if type(pair) not in (tuple, list) or len(pair) != 2:
            return False
        group, target = pair
        if (type(group) is not ReviewGroup or group not in fixed or group in sheet
                or type(target) is not Target or target.origin in origins
                or target.channel != "apple_news" or target.screen_ref is not None
                or target.fallback_for is not None):
            return False
        key = (target.publisher, target.title, target.target_ref, target.version_ref,
               target.query, target.state_ref)
        if (group.positions, key) != fixed[group]:
            return False
        sheet[group] = replace(target)
        origins.add(target.origin)
    return sheet


def _transfer(packet, *, verified, select, approve, search, observe, bindings, reuse_first):
    """The only source of a report is the completed, locked packet itself."""
    check(type(packet) is HeadlineReview, "HEADLINE_PACKET")

    def submit(report):
        guard = packet._guard

        def stop(reason):
            guard.check()
            if packet._halted:
                return dict(report, status=reason, groups=[], conflicts=[], foreground_halted=True), None
            return dict(report, status=reason), None

        if (not all(callable(f) for f in (select, approve, search, observe, bindings))
                or _same_reader(select, approve) or type(reuse_first) is not bool):
            return stop("APPROVAL_MISMATCH")
        allowed = packet._index.eligible(groups=report["groups"], verified=verified,
                                         check_time=guard.check)
        if not allowed:
            return stop("NO_VERIFIED_GROUP")
        fixed = {ReviewGroup(p): (p, key) for p, key in allowed.items()}
        handles = tuple(fixed)
        selected = _choices(select, handles, fixed, guard.check)
        if selected is False:
            return stop("APPROVAL_MISMATCH")
        if not selected:
            return stop("CANCELLED")
        approved = _choices(approve, handles, fixed, guard.check)
        if selected != approved or any(g.positions != p for g, (p, _) in fixed.items()):
            return stop("APPROVAL_MISMATCH")
        targets = tuple(selected.values())
        first = targets[0]
        if len({(t.publisher, t.query, t.state_ref) for t in targets}) != 1:
            return stop("MIXED_SCOPE")

        # A query is a new observation after selection, never the earlier field
        # or a results view from a previous screen. Recheck time before any call.
        guard.check()
        try:
            focus = search()
        except Exception:
            focus = None
        if (not _valid_before(focus, first, packet._options, None)
                or any(focus is previous for previous in packet._before)):
            packet._halted = True
            return stop("AX_MISMATCH")
        guard.check()

        def fresh():
            view, cards = _observation_pair(observe())
            check(view.screen_ref not in packet._screens, "OLD_REVIEW_SCREEN")
            return view, cards

        # A checkpoint can record a clock failure instead of throwing it.
        # Propagate either result before sampling the parent clock again.
        try:
            batch = SearchBatch.from_discovery(
                targets, approved=tuple(approved.values()), origins=tuple(t.origin for t in targets),
                search_view=focus, observe=fresh, bindings=bindings, reuse_first=reuse_first,
                source_started={first.publisher: packet._starts[first.publisher]},
                clock=guard, unique_revision=True, **packet._options)
            _, status = batch.checkpoint()
        except _ClockFault:
            raise _InvalidClock("DISCOVERY_CLOCK") from None
        if status.get("clock_failed"):
            raise _InvalidClock("DISCOVERY_CLOCK")
        initial = status["discovery"]
        packet._halted = initial["foreground_halted"]
        guard.check()
        if initial["status"] != "inspected":
            return stop(initial["status"])
        # Keep the mapping even if only some positions are confirmed. Unbound
        # requests remain explicit gaps on the original batch, never retry jobs.
        report.update(selected_groups=[fixed[g][0] for g in selected], bound=initial["bound"])
        guard.check()
        return dict(report, status="prepared" if initial["bound"] else "unbound"), batch

    return packet._seal(verified, submit)
