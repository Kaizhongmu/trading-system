"""One manual foreground across a sealed set of approved searches. No GUI or storage."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace

from .collection import _ClockFault
from .core import check
from .discovery import _Expired, _InvalidClock, _LostSurface, _inspect_screen
from .headline_handoff import _authorized, _same_reader
from .headlines import HeadlineReview, _valid_before
from .search_batch import SearchBatch
from .search_timing import timing_summary
from .targets import _observation_pair
from .triage import Target


def _segments(plans, positions):
    # Don't join A to A through an intervening B, even when B was not selected.
    runs, previous, number = [], None, 0
    for plan in plans:
        if plan.scope != previous:
            number += 1
            previous = plan.scope
        runs.append(number)
    groups = {}
    for i, group in enumerate(positions):
        groups.setdefault(runs[group[0][0]], []).append(i)
    return tuple(map(tuple, groups.values()))


def _sequence(packet, *, verified, select, approve):
    check(type(packet) is HeadlineReview, "HEADLINE_PACKET")

    def submit(report, allowed):
        guard = packet._guard
        if not callable(select) or not callable(approve) or _same_reader(select, approve):
            return dict(report, status="APPROVAL_MISMATCH"), None
        reason, positions, targets, permissions = _authorized(
            packet, allowed, select, approve, ordered=True)
        if reason in ("CANCELLED", "APPROVAL_MISMATCH", "DUPLICATE_ORIGIN") and guard.views._seen is not None:
            guard.views.response_error = reason
        guard.check()
        if reason:
            return dict(report, status=reason), None
        scopes = _segments(packet._plans, positions)
        starts = {t.publisher: packet._starts[t.publisher] for t in targets}
        try:
            batch = SearchBatch(targets, (), approved=permissions, source_started=starts,
                                clock=guard, batch_ref=packet._batch_ref, **packet._options)
        except _ClockFault:
            raise _InvalidClock("DISCOVERY_CLOCK") from None
        if batch._queue.clock_failed:
            raise _InvalidClock("DISCOVERY_CLOCK")
        batch._queue._start_sequence(targets, starts, guard.views, scopes=scopes)
        series = _Sequence(packet, batch, scopes, starts, allowed)
        if guard.views._seen is not None:
            # Only a source ledger needs this cross-reference. Capture the
            # approved subset in its actual order, not all eligible groups.
            check(len(positions) == len(permissions), "SEQUENCE_SELECTION")
            series._selected = tuple((replace(t), positions[k]) for k, t in enumerate(permissions))
        guard.check()
        packet._positions_ready = False
        return dict(report, status="sequenced", scopes=scopes), series

    report, series = packet._seal(verified, submit)
    # Only the coordinator's work positions leave the seal. Initial card
    # positions could still be contradicted on any subsequent screen.
    safe = ("status", "foreground_halted", "coverage_verified", "delivered", "scopes")
    return {k: report[k] for k in safe if k in report}, series


class _Sequence:
    """Each new search follows the previous scope's terminal tickets. No child batches."""

    def __init__(self, packet, batch, scopes, starts, allowed):
        self._packet = packet
        self._batch = batch
        self._guard = packet._guard
        self._options = dict(packet._options, unique_revision=True, batch_ref=packet._batch_ref)
        self._starts = starts
        self._used = packet._screens | packet._intents
        self._hold = packet._hold
        self._scopes = scopes
        self._selected = ()
        self._routes = (tuple((key[2], group) for group, key in allowed.items())
                        if packet._routes is not None else ())
        self._inspections = []
        self._failure = None
        self._finished = False
        self._live = None

    def __getstate__(self):
        raise TypeError("PROCESS_LOCAL_SEQUENCE")

    @contextmanager
    def _access(self):
        gate = self._packet._gate
        check(gate.acquire(False), "SEQUENCE_BUSY")
        try:
            check(not self._finished, "SEQUENCE_CLOSED")
            yield
        finally:
            gate.release()

    def _stop(self, reason, *, halt=False):
        self._failure = reason
        queue = self._batch._queue
        if halt:
            queue._ax_halted = True
        if reason == "INVALID_CLOCK" and not queue.clock_failed:
            queue._lose_clock()
        if self._packet._routes is not None:
            self._packet._routes.discard()
        return dict(status=reason, foreground_halted=queue._ax_halted,
                    delivered=False, coverage_verified=False)

    def _idle(self):
        q = self._batch._queue
        return not (self._live or q._active or q._lanes[True] or self._batch._pending)

    def inspect(self, positions, *, search, observe, bindings, reuse_first=False):
        """One fresh focus, complete result surface and independent binding by global position."""
        return self._start(positions, search, observe, bindings, reuse_first, here=None)

    def inspect_here(self, positions, *, approved_hold, before, observe, bindings, reuse_first=False):
        """Stay on the one original results surface. Verify it anew before any binding."""
        return self._start(positions, before, observe, bindings, reuse_first, here=(approved_hold,))

    def _start(self, positions, search, observe, bindings, reuse_first, *, here):
        with self._access():
            check(not self._failure and self._idle(), "SEQUENCE_PENDING")
            i = len(self._inspections)
            check(i < len(self._scopes) and type(positions) is tuple
                  and all(type(p) is int for p in positions) and positions == self._scopes[i],
                  "SEQUENCE_ORDER")
            check(all(callable(f) for f in (search, observe, bindings))
                  and type(reuse_first) is bool, "SEQUENCE_INPUT")
            guard = self._guard
            watch = guard.watch = self._hold if here is not None else None
            try:
                result = self._inspect(positions, search, observe, bindings, reuse_first, here)
                if watch is not None and not watch.intact():
                    status = result["status"]
                    return self._stop("AX_MISMATCH" if status == "inspected" else status, halt=True)
                return result
            except _Expired:
                reason = "BATCH_TIMEOUT" if guard.last >= guard.batch_end else "SOURCE_TIMEOUT"
                return self._stop(reason, halt=watch is not None and not watch.intact())
            except _LostSurface:
                return self._stop("AX_MISMATCH", halt=True)
            except (_InvalidClock, _ClockFault):
                return self._stop("INVALID_CLOCK", halt=True)
            except BaseException:
                self._stop("INTERRUPTED", halt=True)
                raise
            finally:
                if watch is not None:
                    if self._failure and len(self._inspections) > i:
                        info = self._inspections[i]
                        info.update(status=self._failure, offered=False,
                                    foreground_halted=self._batch._queue._ax_halted)
                    watch.release()
                    guard.watch = None

    def _inspect(self, positions, search, observe, bindings, reuse_first, here):
        batch, guard = self._batch, self._guard
        q = batch._queue
        origins = tuple(batch._targets[i].origin for i in positions)
        first = batch._targets[positions[0]]
        hold, self._hold = self._hold, None
        if here is None:
            hold = None
        else:
            # Check the supplied approval even when its arrival exhausted
            # the budget. Never silently switch to a search after losing it.
            try:
                check(hold is not None and len(self._scopes) == 1 and not self._inspections
                      and hold.screen_ref in self._used, "HOLD_SCOPE")
                hold.approve(here[0])
            except Exception:
                q._ax_halted = True
                guard.check()
                return self._stop("AX_MISMATCH")
        guard.check()
        before = guard.last
        try:
            if hold is None:
                focus = search()
                valid = _valid_before(focus, first, self._options, None)
            else:
                focus = hold.before(search())
                valid = hold.matches(focus)
        except Exception:
            valid = False
        if not valid or not guard.views.claim(focus):
            q._ax_halted = True  # Already returned. Check this even at the deadline.
            guard.check()
            return self._stop("AX_MISMATCH")
        guard.check()
        elapsed = guard.last - before

        def fresh():
            if hold is not None:
                return hold.observe(observe())
            view, cards = _observation_pair(observe())
            check(view.screen_ref not in self._used, "OLD_REVIEW_SCREEN")
            self._used.add(view.screen_ref)
            return view, cards

        def bind(hits):
            # Prior or outside-scope rows may already have disqualified this exact target.
            ask = tuple(i for i in hits if not guard.views.disputed(batch._targets[i].target_ref))
            if not ask:
                return ()
            guard.check()
            answers = bindings(ask)
            guard.check()
            check(type(answers) in (tuple, list), "BINDING_LIST")
            expected = {batch._targets[i].origin for i in ask}
            copied = []
            for t in answers:
                guard.check()
                check(type(t) is Target and t.origin in expected, "BINDING_MISMATCH")
                copied.append(replace(t))
            return tuple(copied)

        scan = _inspect_screen(batch._targets, batch._approved, origins, search_view=focus,
                               observe=fresh, bindings=bind, starts=self._starts,
                               missing=batch._missing, ambiguous=batch._ambiguous,
                               clock=guard, options=self._options, hold=hold, claimed=True)
        info = dict(scan.report, search_seconds=elapsed, offered=False)
        if hold is not None:
            info.update(in_place=True, before_seconds=elapsed, search_seconds=None)
        self._inspections.append(info)
        if info["status"] != "inspected":
            return self._stop(info["status"], halt=info["foreground_halted"])
        # Only independently copied bindings can replace an approved intent.
        batch._targets, batch._approved = scan.targets, scan.approved
        batch._missing, batch._ambiguous = scan.missing, scan.ambiguous
        for origin in origins:
            if origin in scan.held:
                target = batch._targets[batch._positions[origin]]
                batch._held[origin] = ("DOCUMENT_CONFLICT" if guard.views.disputed(target.target_ref)
                                       else scan.held[origin])
        guard.check()
        if scan.verified:
            info["offered"] = q._append_scope(scan.verified, reuse_first=reuse_first)
            guard.check()
        return dict(info, delivered=False, coverage_verified=False)

    def _action(self, action, *, default=None, **kwargs):
        """Keep the operator's ticket identity and position fixed across callbacks."""
        with self._access():
            check(not self._failure, "SEQUENCE_STOPPED")
            if action == "advance":
                check(callable(kwargs["observe"]), "INVALID_STEP")
            if action != "take":
                step = kwargs["step"]
                check(self._live and self._live[0] is step
                      and self._live[1:] == (step.positions, step.stage, step.attempt), "INVALID_STEP")
            batch = self._batch
            try:
                result = getattr(batch, action)(**kwargs)
            except _ClockFault:
                self._stop("INVALID_CLOCK", halt=True)
                return default
            except BaseException:
                self._stop("INTERRUPTED", halt=True)
                raise
            if batch._queue.clock_failed or batch._queue._ax_halted:
                self._stop("INVALID_CLOCK" if batch._queue.clock_failed else "AX_HALTED", halt=True)
                return default
            if action != "take" and not (action == "ready" and result):
                self._live = None
            if action in ("take", "advance") and result is not None:
                self._live = result, result.positions, result.stage, result.attempt
            return result

    def take(self, *, ax):
        check(ax is True, "SEQUENCE_LANE")
        if self._failure:
            return None
        return self._action("take", ax=True)

    def ready(self, step):
        return self._action("ready", step=step, default=False)

    def advance(self, step, *, observe):
        return self._action("advance", step=step, observe=observe)

    def fail(self, step, reason, *, observe=None):
        self._action("fail", step=step, reason=reason, observe=observe)

    def discard_first(self):
        """The just-checked screen is no longer current. Forego its shortcut."""
        with self._access():
            check(not self._failure, "SEQUENCE_STOPPED")
            self._batch.discard_first()

    def _report(self, status):
        q = self._batch._queue
        last = next((e for e in reversed(q.history) if e.ticket.stage != "skipped"), None)
        return dict(status=status, planned=len(self._scopes), foreground_halted=q._ax_halted,
                    requested=len(self._batch._targets),
                    last_attempt_reason=last.reason if last is not None else None,
                    inspections=tuple(s.copy() for s in self._inspections), timing=timing_summary(q),
                    coverage_verified=False, delivered=False)

    def progress(self):
        """Anonymous diagnostics only. No time sample, receipt, or permission."""
        with self._access():
            return self._report(self._failure or "in_progress")

    def cancel(self):
        """Abandon the entire sequence and withhold all outputs, including prior reads."""
        with self._access():
            if not self._failure:
                self._stop("CANCELLED", halt=bool(self._live))
            return self._report(self._failure)

    def _settle(self):
        if self._failure is None:
            batch = self._batch
            batch.checkpoint()
            if batch._queue.clock_failed or batch._queue._ax_halted:
                self._stop("INVALID_CLOCK" if batch._queue.clock_failed else "AX_HALTED", halt=True)
            else:
                if self._live and self._live[0] not in batch._pending:
                    self._live = None
                if not self._idle() or len(self._inspections) != len(self._scopes):
                    return None
        report = self._report(self._failure or "complete")
        if self._failure is None and self._packet._routes is not None:
            self._packet._routes.dispute(pos for ref, group in self._routes
                                         if self._guard.views.disputed(ref) for pos in group)
        return report

    def finish(self):
        """Reconcile once. Never give downstream work a prefix or a failed foreground."""
        with self._access():
            try:
                report = self._settle()
            except BaseException:
                self._stop("INTERRUPTED", halt=True)
                raise
            # A premature request is recoverable. A failed check never is.
            check(report is not None, "SEQUENCE_UNFINISHED")
            self._finished = True
            self._routes = ()
            self._packet._positions_ready = self._failure is None
            result = None if self._failure else self._batch
            self._batch = self._guard = self._live = self._hold = None
            self._used.clear()
            return report, result
