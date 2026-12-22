"""One operator per approved batch. This module has no GUI, network or storage."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from time import monotonic
from typing import Optional

from .collection import AXView, ReadQueue, ReadRequest, _ClockFault, _number
from .core import check
from .discovery import inspect_screen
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


def _batch_id(value):
    check(value is None or (type(value) is str and value.strip()), "EDITORIAL_BATCH")
    return value


def _unclocked_sources(targets, approved, misses, starts):
    # Even a failed first scan spends the original publisher's time. Once
    # discovery has begun, changing channel cannot create a new budget.
    return {t.publisher for t in targets if t in approved and t.channel == "apple_news"
            and (t.screen_ref is not None or t.origin in misses) and t.publisher not in starts}


def _requests(targets, allowed, starts, missing, ambiguous, held):
    absent = set(missing) | set(ambiguous)
    unclocked = _unclocked_sources(targets, allowed, absent, starts)
    ready = {t.origin for t in targets if t in allowed and t.origin not in absent
             and t.origin not in held and t.publisher not in unclocked
             and t.target_ref is not None and (t.channel != "apple_news" or
             (t.screen_ref is not None and t.publisher in starts))}
    return [t.request() for t in targets if t.origin in ready and
            (t.fallback_for is None or t.fallback_for in ready)]


class SearchBatch:
    """Coordinate verified intents, current observations and separate receipts.

    The caller verifies permissions and the pre-dispatch screen bindings. Use
    one instance for the entire plan. Never start a second instance on retry.
    No method operates the UI. Only the caller can supply new observations.
    """

    def __init__(self, targets, requests, *, approved, source_started, batch_started,
                 source_seconds, batch_seconds, retries, ax_window_ref, ax_tab_ref,
                 missing=(), ambiguous=(), clock=monotonic, batch_ref=None):
        self._batch_ref = _batch_id(batch_ref)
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
        self._queue._batch_ref = self._batch_ref
        self._started_sources = frozenset(starts)
        self._linked = {o for t in self._targets if t.fallback_for for o in (t.origin, t.fallback_for)}
        self._initial = None
        self._held = {}
        self._pending = {}
        self._receipts = set()
        self._field_hits = {}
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
        requests = _requests(targets, allowed, source_started, missing, ambiguous, ())
        return cls(targets, requests, approved=allowed, source_started=source_started,
                   missing=missing, ambiguous=ambiguous, **options)

    @classmethod
    def from_discovery(cls, targets, *, approved, origins, search_view, observe,
                       source_started, batch_started, source_seconds, batch_seconds,
                       retries, ax_window_ref, ax_tab_ref, reuse_first=False, bindings=None,
                       missing=(), ambiguous=(), clock=monotonic, unique_revision=False,
                       batch_ref=None):
        """Inspect the current screen once. Never opens a target from that snapshot.

        origins identifies the independently authorized current group. The
        caller verifies all other bindings just as for from_sheet. A separate
        bindings(positions) may supply independently verified final Targets
        when this screen adds previously unknown metadata.
        """
        check(type(targets) in (tuple, list) and all(type(t) is Target for t in targets)
              and type(source_started) is dict and type(origins) in (tuple, list)
              and type(reuse_first) is bool and type(unique_revision) is bool, "DISCOVERY_SHEET")
        _batch_id(batch_ref)
        starts = dict(source_started)
        options = dict(batch_started=batch_started, batch_seconds=batch_seconds,
                       source_seconds=source_seconds, retries=retries,
                       ax_window_ref=ax_window_ref, ax_tab_ref=ax_tab_ref)
        scan = inspect_screen(tuple(targets), frozenset(approved), tuple(origins),
                              search_view=search_view, observe=observe, bindings=bindings,
                              starts=starts, missing=tuple(missing), ambiguous=tuple(ambiguous),
                              clock=clock, options=dict(options, unique_revision=unique_revision,
                                                        batch_ref=batch_ref))
        requests = _requests(scan.targets, scan.approved, starts, scan.missing,
                             scan.ambiguous, scan.held)
        batch = cls(scan.targets, requests, approved=scan.approved, source_started=starts,
                    missing=scan.missing, ambiguous=scan.ambiguous, clock=scan.clock,
                    batch_ref=batch_ref, **options)
        batch._held = scan.held
        batch._queue._unique_revision = unique_revision
        batch._queue._views = scan.clock.views
        if reuse_first:
            offered = batch._queue._offer_first(scan.verified)
        else:
            batch._queue._discard_first()
            offered = False
        batch._initial = dict(scan.report, offered=offered)
        return batch

    def __getstate__(self):
        raise TypeError("PROCESS_LOCAL_BATCH")

    def discard_first(self):
        """Decline the unused shortcut before dispatch, e.g. after switching tabs."""
        check(not self._busy and not any(t.group.request.ax for t in self._pending.values()),
              "LIVE_FOREGROUND_STEP")
        self._queue._discard_first()

    def _reconcile(self):
        rows = reconcile(self._targets, self._queue, approved=self._approved,
                         missing=self._missing, ambiguous=self._ambiguous)
        if not self._held:
            return rows
        return tuple(replace(row, reason=self._held[row.target.origin])
                     if row.target.origin in self._held and row.state == "not_dispatched"
                     else row for row in rows)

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
                    valid = q._views.claim(view) and _on_results(q, ticket, view)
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
            self._accept_receipt(ticket, value)
            return None
        finally:
            self._busy = False

    def _accept_receipt(self, ticket, value):
        if (type(value) is not Receipt or type(value.record_ref) is not str
                or not value.record_ref.strip() or value.record_ref in self._receipts
                or (not ticket.group.request.ax and value.view is not None)):
            return self._queue.fail(ticket, "UNVERIFIED_RECEIPT")
        self._receipts.add(value.record_ref)
        return self._queue.complete(ticket, record_ref=value.record_ref, target_ref=value.target_ref,
                                    state_ref=value.state_ref, version_ref=value.version_ref,
                                    view=value.view)

    def inspect_fields(self, step, *, requests, approved, read, extract):
        """Consume one local statement read in place of advance. No amounts or registration.

        Each request matches one of the step's original positions. The reader
        supplies an independently observed SourceDocument, record and bytes.
        The extractor supplies ordered cell identities from those same bytes.
        """
        from .statements import _FieldFailure, _FieldHit, _inspect

        check(not self._busy and type(step) is Step and step in self._pending
              and step.stage == "read" and callable(read) and callable(extract), "INVALID_STEP")
        ticket = self._pending[step]
        positions = tuple(self._positions[o] for o in ticket.group.origins)
        check(ticket.stage == "read" and step.positions == positions
              and step.attempt == ticket.attempt, "INVALID_STEP")
        # A field-authorization error cannot justify activating a web backup.
        # Leave unsuitable tickets untouched for the ordinary operator.
        check(ticket.group.request.publisher in self._started_sources
              and self._linked.isdisjoint(ticket.group.origins), "FIELD_LANE")

        def held(reason):
            return dict(status=reason, positions=positions, matches=(), missing=(),
                        ambiguous=(), delivered=False, coverage_verified=False)

        q = self._queue
        self._busy = True
        del self._pending[step]
        try:
            if q.clock_failed:
                return held("INVALID_CLOCK")
            if q._conflict(ticket.group.request):
                return held(q.fail(ticket, "DOCUMENT_CONFLICT").reason)

            def check_time():
                check(q._current(ticket) < ticket.deadline, "FIELD_TIMEOUT")

            try:
                targets = tuple(self._targets[i] for i in positions)
                doc, record, report, unique = _inspect(
                    positions, targets, requests, approved, read, extract, check_time,
                    self._receipts, lambda checksum: q._pin_document(ticket, checksum))
            except _FieldFailure as exc:
                if q.clock_failed:
                    return held("INVALID_CLOCK")
                return held(q.fail(ticket, exc.args[0]).reason)
            attempt = q.complete(ticket, record_ref=record, target_ref=doc.target_ref,
                                 state_ref=doc.state_ref, version_ref=doc.version_ref)
            if attempt.status != "read":
                return held(attempt.reason)
            for i, request, position in unique:
                self._field_hits[i] = _FieldHit(request, record, position, ticket.deadline)
            return report
        except _ClockFault:
            return held("INVALID_CLOCK")
        except BaseException as exc:
            if not isinstance(exc, Exception):
                # Preserve the signal, even while completing or projecting a receipt.
                q._lose_clock()
            raise
        finally:
            if q.clock_failed:
                self._pending.clear()
            self._busy = False

    def field_inputs(self, *, as_of):
        """Local cell locators after final reconciliation, within the original budgets.

        The caller still verifies permissions, purpose and independent evidence.
        Never publish this private return value or treat it as registration.
        """
        from .statements import _manifest

        check(not self._busy, "OBSERVATION_IN_PROGRESS")
        self._busy = True
        try:
            findings, report = self._checkpoint()
            check(not self._queue.clock_failed, "INVALID_CLOCK")
            check(not {"active", "retry", "queued"}.intersection(report["by_request"]),
                  "FIELD_PENDING")

            def check_time(deadline):
                now = self._queue._now()
                check(now < deadline, self._queue._timeout(now))

            return _manifest(findings, self._field_hits, as_of, check_time)
        except BaseException as exc:
            if not isinstance(exc, Exception):
                self._queue._lose_clock()
            raise
        finally:
            self._busy = False

    def editorial_work(self, requests, *, approved, originals, as_of):
        """Review existing local reads only. No new search budget, dispatch or registration."""
        from .editorial import _prepare
        return self._editorial(_prepare, requests, approved=approved, originals=originals, as_of=as_of)

    def editorial_from_rows(self, picks, *, materials, approved, originals, as_of):
        """Bind applicant rows to this settled reading queue under the usual guard."""
        from .editorial import _from_rows
        return self._editorial(_from_rows, picks, materials=materials, approved=approved,
                               originals=originals, as_of=as_of)

    def _editorial(self, prepare, sheet, **options):
        check(not self._busy, "OBSERVATION_IN_PROGRESS")
        check(self._batch_ref is not None, "EDITORIAL_BATCH")
        self._busy = True
        try:
            findings, report = self._checkpoint()
            check(not self._queue.clock_failed, "INVALID_CLOCK")
            check(not {"active", "retry", "queued"}.intersection(report["by_request"]),
                  "EDITORIAL_PENDING")
            from .editorial_reads import _confirmed

            pins = _confirmed(findings, self._queue.history)
            return prepare(pins, sheet, batch_ref=self._batch_ref, **options)
        finally:
            self._busy = False

    def checkpoint(self):
        """Expire overdue work, return local findings and a separate anonymous report."""
        check(not self._busy, "OBSERVATION_IN_PROGRESS")
        return self._checkpoint()

    def _checkpoint(self):
        findings = self._reconcile()
        active = {f.leader for f in findings if f.state == "active"}
        self._pending = {s: t for s, t in self._pending.items() if t.group.request.origin in active}
        report = summarize(findings)
        if self._queue.clock_failed:
            report["clock_failed"] = True
        # A successful primary suppresses its backup. Neither the suppressed
        # row nor a successful backup should change the primary failure count.
        report["primary_states"] = dict(Counter(f.state for f in findings if not f.target.fallback_for))
        report["fallback_states"] = dict(Counter(
            "not_needed" if f.reason == "FALLBACK_NOT_NEEDED" else f.state
            for f in findings if f.target.fallback_for))
        report["timing"] = timing_summary(self._queue)
        if self._initial is not None:
            report["discovery"] = dict(self._initial)
        return findings, report
