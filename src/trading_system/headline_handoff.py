"""One final, separately authorized search batch. No screen access or persistence."""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import partial
from types import MethodType, MethodWrapperType

from .collection import _ClockFault
from .core import check
from .discovery import _Expired, _InvalidClock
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


def _source_error(sheet, fixed, expected, views):
    """Check accepted positions and occupied origins before asking the next reader."""
    if (not sheet or tuple(sheet) != tuple(g for g in fixed if g in sheet)
            or any(g.positions != p for g, (p, _) in fixed.items())
            or (expected is not None and (tuple(sheet) != tuple(expected) or sheet != expected))):
        return "APPROVAL_MISMATCH"
    if any(t.origin in views.reserved_origins for t in sheet.values()):
        return "DUPLICATE_ORIGIN"
    return None


def _choices(reader, handles, fixed, packet, stage, expected=None):
    """Freeze an independently supplied sheet and compare every group to the original."""
    guard = packet._guard
    interrupted = False
    guard.check()
    packet._metrics.start(stage, guard.last)
    try:
        answer = reader(handles)
    except Exception:
        answer = None
        interrupted = True
    try:
        guard.check()
        packet._metrics.end(guard.last, interrupted=interrupted)
        return _sheet(answer, fixed, guard.check)
    except _Expired:
        # No new provider call or permission. Only distinguish an already
        # returned rejection from an otherwise valid, late response.
        if guard.views._seen is not None:
            try:
                sheet = _sheet(answer, fixed, None)
                issue = _source_error(sheet, fixed, expected, guard.views)
            except Exception:
                issue = "APPROVAL_MISMATCH"
            if issue:
                empty = answer is None or (type(answer) in (tuple, list) and not answer)
                guard.views.response_error = ("CONTROL_INTERRUPTED" if interrupted else
                                              "CANCELLED" if stage == "select" and empty
                                              else issue)
        raise


def _sheet(answer, fixed, guard_check):
    if answer is None:
        return None
    if type(answer) not in (tuple, list):
        return False
    sheet, origins = {}, set()
    for pair in answer:
        if guard_check is not None:
            guard_check()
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


def _authorized(packet, allowed, select, approve, *, ordered=False):
    """Only handles from this locked review may appear on the two sheets."""
    if not allowed:
        return "NO_VERIFIED_GROUP", (), (), ()
    fixed = {ReviewGroup(p): (p, key) for p, key in allowed.items()}
    handles = tuple(fixed)
    selected = _choices(select, handles, fixed, packet, "select")
    if selected is False:
        return "APPROVAL_MISMATCH", (), (), ()
    if selected is not None:
        packet._metrics.counts["selected_groups"] = len(selected)
    if not selected:
        return "CANCELLED", (), (), ()
    if packet._guard.views._seen is not None:
        issue = _source_error(selected, fixed, None, packet._guard.views)
        if issue:
            return issue, (), (), ()
    approved = _choices(approve, handles, fixed, packet, "approve", selected)
    if selected != approved or any(g.positions != p for g, (p, _) in fixed.items()):
        return "APPROVAL_MISMATCH", (), (), ()
    packet._metrics.counts["approved_groups"] = len(approved)
    if ordered and (tuple(selected) != tuple(approved)
                    or tuple(selected) != tuple(h for h in handles if h in selected)):
        return "APPROVAL_MISMATCH", (), (), ()
    return (None, [fixed[g][0] for g in selected], tuple(selected.values()),
            tuple(approved.values()))


def _transfer(packet, *, verified, select, approve, search, observe, bindings, reuse_first):
    """The only source of a report is the completed, locked packet itself."""
    check(type(packet) is HeadlineReview, "HEADLINE_PACKET")

    def submit(report, allowed):
        guard = packet._guard

        def stop(reason, *, interrupted_search=False):
            guard.check()
            if interrupted_search:
                packet._metrics.end(guard.last, interrupted=True)
            if packet._halted:
                return dict(report, status=reason, groups=[], conflicts=[], foreground_halted=True), None
            return dict(report, status=reason), None

        if (not all(callable(f) for f in (select, approve, search, observe, bindings))
                or _same_reader(select, approve) or type(reuse_first) is not bool):
            return stop("APPROVAL_MISMATCH")
        reason, positions, targets, permissions = _authorized(packet, allowed, select, approve)
        if reason:
            return stop(reason)
        first = targets[0]
        if len({(t.publisher, t.query, t.state_ref) for t in targets}) != 1:
            return stop("MIXED_SCOPE")

        # A query is a new observation after selection, never the earlier field
        # or a results view from a previous screen. Recheck time before any call.
        guard.check()
        packet._metrics.start("new_search", guard.last)
        try:
            focus = search()
        except Exception:
            focus = None
        if (not _valid_before(focus, first, packet._options, None)
                or not guard.views.unused(focus)):
            packet._halted = True
            return stop("AX_MISMATCH", interrupted_search=True)
        guard.check()
        packet._metrics.end(guard.last, interrupted=False)

        def fresh():
            view, cards = _observation_pair(observe())
            check(view.screen_ref not in packet._screens and view.screen_ref not in packet._intents,
                  "OLD_REVIEW_SCREEN")
            return view, cards

        # A checkpoint can record a clock failure instead of throwing it.
        # Propagate either result before sampling the parent clock again.
        try:
            packet._metrics.counts["new_requests"] = len(targets)
            guard._review_timing = packet._metrics
            batch = SearchBatch.from_discovery(
                targets, approved=permissions, origins=tuple(t.origin for t in targets),
                search_view=focus, observe=fresh, bindings=bindings, reuse_first=reuse_first,
                source_started={first.publisher: packet._starts[first.publisher]},
                clock=guard, unique_revision=True, batch_ref=packet._batch_ref, **packet._options)
            _, status = batch.checkpoint()
        except _ClockFault:
            raise _InvalidClock("DISCOVERY_CLOCK") from None
        finally:
            # The work queue keeps this clock after handoff, never its review sink.
            guard._review_timing = None
        if status.get("clock_failed"):
            raise _InvalidClock("DISCOVERY_CLOCK")
        initial = status["discovery"]
        packet._halted = initial["foreground_halted"]
        guard.check()
        if initial["status"] != "inspected":
            return stop(initial["status"])
        # Keep the mapping even if only some positions are confirmed. Unbound
        # requests remain explicit gaps on the original batch, never retry jobs.
        report.update(selected_groups=positions, bound=initial["bound"])
        guard.check()
        return dict(report, status="prepared" if initial["bound"] else "unbound"), batch

    return packet._seal(verified, submit)
