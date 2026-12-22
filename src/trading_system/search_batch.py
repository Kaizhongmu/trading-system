"""One operator per approved batch. This module has no GUI, network or storage."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from time import monotonic
from typing import Optional

from .collection import AXView, ReadQueue, ReadRequest, _number
from .core import check
from .search_timing import timing_summary
from .targets import _on_results, confirm_visible, recheck_visible
from .triage import Target, check_scope, reconcile, summarize


@dataclass(frozen=True, eq=False)
class Step:
    """Opaque, process-local handle. A copied position is never a live handle."""

    positions: tuple[int, ...]
    stage: str
    attempt: int


@dataclass(frozen=True, repr=False)
class Receipt:
    """Independently observed values. Never derive these from the request."""

    record_ref: str
    target_ref: str
    state_ref: str
    version_ref: Optional[str]
    view: Optional[AXView] = None


def _unclocked_sources(targets, approved, misses, starts):
    # Even a failed first scan spends the original publisher's time. Once
    # discovery has begun, changing channel cannot create a new budget.
    return {t.publisher for t in targets if t in approved and t.channel == "apple_news"
            and (t.screen_ref is not None or t.origin in misses) and t.publisher not in starts}


class SearchBatch:
    """Coordinate verified intents, current observations and separate receipts.

    The caller verifies permissions and the pre-dispatch screen bindings. Use
    one instance for the entire plan. Never start a second instance on retry.
    No method operates the UI. Only the caller can supply new observations.
    """

    def __init__(self, targets, requests, *, approved, source_started, batch_started,
                 source_seconds, batch_seconds, retries, ax_window_ref, ax_tab_ref,
                 missing=(), ambiguous=(), clock=monotonic):
        check(type(targets) in (list, tuple) and all(type(t) is Target for t in targets),
              "ORDERED_TARGETS")
        self._targets = tuple(targets)
        self._positions = {t.origin: i for i, t in enumerate(self._targets)}
        self._approved = frozenset(approved)
        self._missing = tuple(missing)
        self._ambiguous = tuple(ambiguous)
        scoped = check_scope(self._targets, requests, approved=self._approved)
        work = {r.origin: r for r in scoped}
        # No new choice of target, version, route or order from an observed row.
        ordered, fallback = [], {}
        check(type(source_started) is dict, "SOURCE_START")
        for t in self._targets:
            r = work.get(t.origin)
            if r is None:
                continue
            check(type(r) is ReadRequest and r.ax == (t.channel == "apple_news"),
                  "CHANNEL_CHANGED")
            if r.ax:
                check(r.publisher in source_started, "AX_DISCOVERY_START")
                check(t.target_ref == r.target_ref and t.version_ref == r.version_ref,
                      "AX_BINDING_CHANGED")
            if t.fallback_for is not None:
                fallback[t.origin] = t.fallback_for
            ordered.append(r)
        # A verified screen can have no eligible matches. Preserve the evidence
        # without creating dummy work to keep its original scan clock.
        sources = {t.publisher for t in self._targets if t in self._approved}
        check(source_started.keys() <= sources, "SOURCE_START")
        dispatched = {r.publisher for r in ordered}
        unclocked = _unclocked_sources(self._targets, self._approved,
                                       set(self._missing) | set(self._ambiguous), source_started)
        check(not dispatched & unclocked, "AX_DISCOVERY_START")
        starts = {p: s for p, s in source_started.items() if p in dispatched}
        self._queue = ReadQueue(
            ordered, batch_started=batch_started, batch_seconds=batch_seconds,
            source_seconds=source_seconds, source_started=starts, retries=retries,
            ax_window_ref=ax_window_ref, ax_tab_ref=ax_tab_ref, fallback_for=fallback, clock=clock)
        check(all(_number(s) and batch_started <= s <= self._queue._last
                  for s in source_started.values()), "SOURCE_START")
        self._pending = {}
        self._receipts = set()
        self._busy = False
        self._reconcile()  # Reject conflicting partitions before issuing a step.

    @classmethod
    def from_sheet(cls, targets, *, approved, source_started, missing=(), ambiguous=(), **options):
        """Build all dispatchable requests once from the verified, ordered work sheet.

        An unknown screen, unknown resource, missing scan clock or absent parent
        leaves the task undispatched. A prior miss is never dispatched as a hit.
        """
        check(type(targets) in (list, tuple) and all(type(t) is Target for t in targets)
              and type(source_started) is dict, "SEARCH_SHEET")
        targets, allowed = tuple(targets), frozenset(approved)
        missing, ambiguous = tuple(missing), tuple(ambiguous)
        absent = set(missing) | set(ambiguous)
        unclocked = _unclocked_sources(targets, allowed, absent, source_started)
        ready = {t.origin for t in targets if t in allowed and t.origin not in absent
                 and t.publisher not in unclocked
                 and t.target_ref is not None and (t.channel != "apple_news" or
                 (t.screen_ref is not None and t.publisher in source_started))}
        requests = [ReadRequest(origin=t.origin, channel=t.channel, publisher=t.publisher,
                                state_ref=t.state_ref, target_ref=t.target_ref, title=t.title,
                                query=t.query, screen_ref=t.screen_ref, version_ref=t.version_ref)
                    for t in targets if t.origin in ready and
                    (t.fallback_for is None or t.fallback_for in ready)]
        return cls(targets, requests, approved=allowed, source_started=source_started,
                   missing=missing, ambiguous=ambiguous, **options)

    def _reconcile(self):
        return reconcile(self._targets, self._queue, approved=self._approved,
                         missing=self._missing, ambiguous=self._ambiguous)

    def _step(self, ticket):
        if ticket is None:
            return None
        stage = ticket.stage
        if stage == "query" and self._queue._select_recheck(ticket):
            stage = "recheck"
        if not self._queue.ready(ticket):
            return None
        handle = Step(tuple(self._positions[o] for o in ticket.group.origins), stage, ticket.attempt)
        self._pending[handle] = ticket
        return handle

    def take(self, *, ax: bool) -> Optional[Step]:
        """Get one new step. None never means a source has no news."""
        check(not self._busy, "OBSERVATION_IN_PROGRESS")
        return self._step(self._queue.take(ax=ax))

    def ready(self, step: Step) -> bool:
        """Recheck the live step immediately before the permitted manual action."""
        check(not self._busy and type(step) is Step and step in self._pending, "INVALID_STEP")
        if self._queue.ready(self._pending[step]):
            return True
        del self._pending[step]
        return False

    def fail(self, step: Step, reason: str, *, observe=None) -> None:
        """Report a verified transient problem or an actually partial read.

        Unknown state loses the foreground. A changed or empty results screen
        cannot be relabelled a confirmed miss. Check original misses at intake.
        """
        if not self.ready(step):
            return
        ticket = self._pending.pop(step)
        q = self._queue
        if not ticket.group.request.ax:
            known = ("TRANSIENT", "LOADING", "NOT_FOUND", "PARTIAL", "UNAVAILABLE")
            q.fail(ticket, reason if type(reason) is str and reason in known else "UNVERIFIED")
            return
        self._busy = True
        try:
            if step.stage == "recheck":
                ticket = q._begin_recheck(ticket)
                if ticket is None:
                    return
            valid = type(reason) is str and (reason in ("TRANSIENT", "LOADING") or
                                            (reason == "PARTIAL" and step.stage == "open"))
            if valid and callable(observe):
                try:
                    view = observe()
                except Exception:
                    view = None
                if step.stage in ("recheck", "card"):
                    valid = _on_results(q, ticket, view)
                else:
                    valid = q._mismatch(ticket, view) is None
            else:
                valid = False
            q.fail(ticket, reason if valid else "AX_MISMATCH")
        finally:
            self._busy = False

    def advance(self, step: Step, *, observe) -> Optional[Step]:
        """Consume a step once, checking time before calling its observer.

        query -> current search AXView, card/recheck -> fresh (results AXView,
        iterable of cards), open/read -> independently verified Receipt. Check
        the returned step before any next operation. None includes failure.
        """
        check(not self._busy and type(step) is Step and step in self._pending and callable(observe),
              "INVALID_STEP")
        ticket = self._pending.pop(step)
        q = self._queue
        if not q.ready(ticket):
            return None
        self._busy = True
        try:
            if step.stage == "card":
                return self._step(confirm_visible(q, ticket, observe=observe))
            if step.stage == "recheck":
                if not q.can_recheck(ticket):
                    q.fail(ticket, "AX_MISMATCH")
                    return None
                return self._step(recheck_visible(q, ticket, observe=observe))
            try:
                value = observe()
            except Exception:
                value = None
            if step.stage == "query":
                return self._step(q.confirm(ticket, value))
            if (type(value) is not Receipt or type(value.record_ref) is not str
                    or not value.record_ref.strip() or value.record_ref in self._receipts
                    or (not ticket.group.request.ax and value.view is not None)):
                q.fail(ticket, "UNVERIFIED_RECEIPT")
                return None
            self._receipts.add(value.record_ref)
            q.complete(ticket, record_ref=value.record_ref, target_ref=value.target_ref,
                       state_ref=value.state_ref, version_ref=value.version_ref, view=value.view)
            return None
        finally:
            self._busy = False

    def checkpoint(self):
        """Expire overdue work, return local findings and a separate anonymous report."""
        check(not self._busy, "OBSERVATION_IN_PROGRESS")
        findings = self._reconcile()
        active = {f.leader for f in findings if f.state == "active"}
        self._pending = {s: t for s, t in self._pending.items() if t.group.request.origin in active}
        report = summarize(findings)
        # A successful primary suppresses its backup. Neither the suppressed
        # row nor a successful backup should change the primary failure count.
        report["primary_states"] = dict(Counter(f.state for f in findings if not f.target.fallback_for))
        report["fallback_states"] = dict(Counter(
            "not_needed" if f.reason == "FALLBACK_NOT_NEEDED" else f.state
            for f in findings if f.target.fallback_for))
        report["timing"] = timing_summary(self._queue)
        return findings, report
