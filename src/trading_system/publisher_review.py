"""One manual operator, one batch deadline, independent unstarted publishers only."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from threading import Lock
from time import monotonic

from .collection import _batch_deadline, _deadline, _number
from .core import check
from .discovery import _InvalidClock
from .headlines import HeadlineReview
from .held_screen import HeldScreen
from .publisher_results import _SourceResults
from .screen_plan import _compile
from .screen_results import _ScreenResults
from .source_views import _SourceViews
from .targets import _observation_pair
from .triage import Target


def _blocks(plans):
    groups = {}
    previous = None
    for i, plan in enumerate(plans):
        name = plan.publisher
        check(name == previous or name not in groups, "NONCONTIGUOUS_SOURCE")
        groups.setdefault(name, []).append(i)
        previous = name
    return tuple(map(tuple, groups.values()))


def _info(status, **fields):
    return dict(status=status, delivered=False, coverage_verified=False, **fields)


class PublisherReview:
    """Freeze and check the entire independent declaration before any source starts.

    Every source remains private through the last reconciliation. Never pass
    in a current packet, an existing result, a source start or an old ticket.
    """

    def __init__(self, requests, *, approved, batch_ref, draft=False, untouched=False,
                 no_retries=False, independent=False, unstarted=False, batch_started,
                 batch_seconds, source_seconds, retries, clock=monotonic):
        check(not hasattr(self, "_gate"), "PUBLISHER_INITIALIZED")
        self._gate = Lock()
        check(independent is True and unstarted is True, "INDEPENDENT_SOURCES")
        plans, permissions, groups, actions = _compile(
            requests, approved=approved, batch_ref=batch_ref, draft=draft, untouched=untouched,
            no_retries=no_retries)
        self._sources = _blocks(plans)
        self._plans, self._approved, self._actions = plans, permissions, actions
        self._groups = groups
        self._batch_ref = batch_ref
        self._options = dict(batch_started=batch_started, batch_seconds=batch_seconds,
                             source_seconds=source_seconds, retries=retries)
        self._end = _batch_deadline(batch_started, batch_seconds, source_seconds, retries)
        self._clock = clock
        self._last = batch_started
        self._views = _SourceViews()
        self._screens = {r.shared_ref for r in requests if r.shared_ref is not None}
        self._receipts, self._origins, self._retries = set(), set(), set()
        self._blocks, self._reports = [], []
        self._packet = self._series = self._current = None
        self._status = self._fault = None
        self._control = None
        self._closed = False
        self._projections = ()
        self._sample()

    def __getstate__(self):
        raise TypeError("PROCESS_LOCAL_SOURCES")

    def request_groups(self):
        return self._groups

    def sources(self):
        """Global physical screen numbers for each source, in the authorized order."""
        return self._sources

    def _sample(self):
        if self._fault == "INVALID_CLOCK":
            raise _InvalidClock("INVALID_CLOCK")
        try:
            now = self._clock()
            check(_number(now) and now >= self._last, "INVALID_CLOCK")
        except Exception:
            self._fault = "INVALID_CLOCK"
            raise _InvalidClock("INVALID_CLOCK") from None
        self._last = now
        return now

    @contextmanager
    def _access(self):
        check(self._gate.acquire(False), "PUBLISHER_BUSY")
        try:
            check(not self._closed, "PUBLISHER_CLOSED")
            try:
                yield
            except BaseException as exc:
                # A returned API precondition can be corrected, but never
                # resume after an interrupted observation or a failed clock.
                if not isinstance(exc, ValueError):
                    self._fault = self._fault or "INTERRUPTED"
                elif self._packet is not None and not self._fault:
                    packet = self._packet
                    if packet._error or packet._metrics.status == "REJECTED":
                        self._fault = packet._error or "REJECTED"
                    elif self._series is not None and self._series._failure:
                        self._fault = self._series._failure
                raise
        finally:
            self._gate.release()

    def _set(self, status, halted=False):
        self._status = status
        if halted or status not in ("scanned", "sequenced", "inspected", "complete",
                                    "SOURCE_TIMEOUT", "NO_VERIFIED_GROUP"):
            self._fault = self._fault or status
        if self._last >= self._end and not self._fault:
            self._fault = "BATCH_TIMEOUT"
        return self._fault or status

    def _active(self):
        check(self._packet is not None and not self._fault
              and self._status not in ("SOURCE_TIMEOUT", "NO_VERIFIED_GROUP"), "SOURCE_INACTIVE")

    def begin(self, screens):
        """Call before the first permitted foreground action, including focusing the tab."""
        with self._access():
            i = len(self._blocks)
            check(self._packet is None and not self._fault and i < len(self._sources)
                  and type(screens) is tuple and all(type(p) is int for p in screens)
                  and self._sources[i] == screens, "PUBLISHER_ORDER")
            try:
                start = self._sample()
                if start >= self._end:
                    return _info(self._set("BATCH_TIMEOUT"))
                self._start = start
                self._until = min(self._end, _deadline(start, self._options["source_seconds"]))
                s = slice(screens[0], screens[-1] + 1)
                plans = self._plans[s]
                packet = HeadlineReview(plans, approved=self._approved[s],
                                        source_started={plans[0].publisher: start},
                                        batch_ref=self._batch_ref, clock=self._sample, **self._options)
            except _InvalidClock:
                return _info(self._set("INVALID_CLOCK", True))
            self._control = packet._guard.views = self._views.begin(i)
            self._control.reserved_origins = frozenset(self._origins)
            packet._routes = _ScreenResults(self._groups[s])
            packet._actions = self._actions[s]
            packet._intents = frozenset(self._screens)
            self._packet, self._current = packet, screens
            if self._last >= self._until:
                return _info(self._set("SOURCE_TIMEOUT"))
            return _info("started")

    def _watch(self, observe, *, allow_hold=False):
        def observed():
            result = observe()
            if allow_hold and type(result) is HeldScreen:
                self._screens.add(result.view.screen_ref)
                return result
            view, cards = _observation_pair(result)
            self._screens.add(view.screen_ref)
            return view, cards
        return observed

    def scan(self, position, *, search_view, observe):
        """One original global physical position, with a newly observed search field."""
        with self._access():
            self._active()
            check(self._series is None and type(position) is int and position in self._current
                  and callable(observe), "PUBLISHER_SCREEN")
            packet = self._packet
            status = packet.scan(position - self._current[0], search_view=search_view,
                                 observe=self._watch(observe, allow_hold=True))
            return self._set(status, packet._halted)

    def sequence(self, *, verified, select, approve):
        """Selection positions and the returned scopes are local to this source."""
        with self._access():
            self._active()
            check(self._series is None, "SOURCE_SEALED")
            entry, series = self._packet.sequence(verified=verified, select=select, approve=approve)
            if series is not None:
                batch = series._batch
                if not self._origins.isdisjoint(batch._positions):
                    return _info(self._set("DUPLICATE_ORIGIN", True), foreground_halted=True)
                self._origins.update(batch._positions)
                batch._receipts = self._receipts
                batch._queue._retried = self._retries
                self._series = series
            status = self._set(entry["status"], entry["foreground_halted"] or self._control.response_error)
            return dict(entry, status=status, foreground_halted=bool(self._fault),
                        response_error=self._control.response_error)

    def inspect(self, positions, *, search, observe, bindings, reuse_first=False):
        return self._inspect(positions, search, observe, bindings, reuse_first, here=None)

    def inspect_here(self, positions, *, approved_hold, before, observe, bindings, reuse_first=False):
        """Only one continuous, independently verified search screen in this publisher."""
        return self._inspect(positions, before, observe, bindings, reuse_first, here=(approved_hold,))

    def _inspect(self, positions, search, observe, bindings, reuse_first, *, here):
        with self._access():
            self._active()
            check(self._series is not None and callable(observe) and callable(bindings),
                  "SOURCE_NOT_SEALED")
            screen = None

            def fresh():
                nonlocal screen
                result = self._watch(observe, allow_hold=here is not None)()
                screen = (result.view if type(result) is HeldScreen else result[0]).screen_ref
                return result

            def verify(hits):
                try:
                    answers = bindings(hits)
                except Exception:
                    self._control.response_error = "CONTROL_INTERRUPTED"
                    raise
                # Pin the returned identities before expiry can mask a
                # rejection. The original, timed binder alone can accept them.
                plan = self._series._batch._targets
                self._control.response_error = "BINDING_MISMATCH"
                allowed = {replace(plan[i], screen_ref=screen) for i in hits}
                if (type(answers) in (list, tuple) and len(answers) <= len(allowed)
                        and all(type(r) is Target and r in allowed for r in answers)
                        and len(set(answers)) == len(answers)):
                    self._control.response_error = None
                return answers

            if here is None:
                scan = self._series.inspect(positions, search=search, observe=fresh,
                                            bindings=verify, reuse_first=reuse_first)
            else:
                scan = self._series.inspect_here(positions, approved_hold=here[0], before=search,
                                                 observe=fresh, bindings=verify, reuse_first=reuse_first)
            status = self._set(scan["status"], scan["foreground_halted"] or self._control.response_error)
            return dict(scan, status=status, foreground_halted=bool(self._fault),
                        response_error=self._control.response_error)

    def _step(self, operation, **kwargs):
        with self._access():
            if operation == "take" and (self._fault or self._status == "SOURCE_TIMEOUT"):
                return None
            self._active()
            check(self._series is not None, "SOURCE_NOT_SEALED")
            step = getattr(self._series, operation)(**kwargs)
            if self._series._failure:
                self._set(self._series._failure, self._series._batch._queue._ax_halted)
            elif self._last >= self._until:
                self._set("SOURCE_TIMEOUT")
            return step

    def take(self, *, ax):
        return self._step("take", ax=ax)

    def advance(self, step, *, observe):
        return self._step("advance", step=step, observe=observe)

    def ready(self, step):
        return self._step("ready", step=step)

    def fail(self, step, reason, *, observe=None):
        self._step("fail", step=step, reason=reason, observe=observe)

    def discard_first(self):
        self._step("discard_first")

    def _expired(self, batch):
        # A pending foreground action is an unknown surface. Only a pure
        # publisher timeout with no such action may continue elsewhere.
        uncertain = batch and (batch._queue._active or batch._queue._ax_halted)
        return self._set("AX_HALTED" if uncertain else "SOURCE_TIMEOUT", bool(uncertain))

    def _settle(self):
        packet, series = self._packet, self._series
        batch = series._batch if series is not None else None
        targets = batch._targets if batch is not None else ()
        diagnostic = None
        if not self._fault:
            if self._sample() >= self._until:
                self._expired(batch)
            elif series is not None:
                diagnostic, batch = series.finish()
                if diagnostic["status"] != "complete":
                    self._set(diagnostic["status"], diagnostic["foreground_halted"])
                elif self._last >= self._until:
                    self._expired(batch)
                else:
                    self._status = "complete"
            else:
                check(self._status == "NO_VERIFIED_GROUP", "PUBLISHER_UNFINISHED")
        status = self._fault or self._status
        if status != "complete":
            batch = None
            packet._routes.discard()
        if diagnostic is None and series is not None:
            diagnostic = series.progress()
        elapsed = None if self._fault in ("INVALID_CLOCK", "INTERRUPTED") else self._last - self._start
        info = _info(status, seconds=elapsed, screens=len(self._current),
                     review=packet.timing(), sequence=diagnostic, foreground_halted=bool(self._fault),
                     response_error=self._control.response_error)
        self._reports.append(info)
        selected = series._selected if series is not None else ()
        self._blocks.append((status, packet._routes, batch, targets, selected))
        self._packet = self._series = self._current = self._status = None
        return deepcopy(info)

    def finish_source(self):
        """Withhold every output. A pure source gap can precede another independent source."""
        with self._access():
            check(self._packet is not None, "SOURCE_INACTIVE")
            try:
                return self._settle()
            except _InvalidClock:
                return _info(self._set("INVALID_CLOCK", True), foreground_halted=True)

    def prompt(self):
        """The next manual action only. No deadline check, ticket or approval."""
        from .manual_prompt import _prompt

        check(self._gate.acquire(False), "PUBLISHER_BUSY")
        try:
            check(not self._closed, "PUBLISHER_CLOSED")
            return _prompt(self)
        finally:
            self._gate.release()

    def progress(self):
        """Passive diagnostics. Never measures or supplies a new clock."""
        with self._access():
            return _info(self._fault or self._status or "in_progress", finished=len(self._reports),
                         planned=len(self._sources), foreground_halted=bool(self._fault))

    def positions_for(self, position):
        check(self._gate.acquire(False), "PUBLISHER_BUSY")
        try:
            check(self._closed and self._projections, "PUBLISHER_UNFINISHED")
            check(type(position) is int and 0 <= position < len(self._projections), "REVIEW_REQUEST")
            return self._projections[position].copy()
        finally:
            self._gate.release()

    def cancel(self):
        with self._access():
            self._fault = self._fault or "CANCELLED"
            return _info(self._fault, foreground_halted=True)

    def _final(self):
        result = _SourceResults(self._batch_ref, self._blocks, self._views,
                                plans=self._plans, sources=self._sources, groups=self._groups)
        projections = tuple(routes.read(i, status) for status, routes, _, _, _ in self._blocks
                            for i in range(sum(map(len, routes.requests))))
        if self._sample() >= self._end:
            self._fault = "BATCH_TIMEOUT"
            return None, ()
        return result, projections

    def finish(self):
        """Close the single original batch. Never export a partial set of source results."""
        with self._access():
            result, projections = None, ()
            if not self._fault:
                check(self._packet is None and len(self._blocks) == len(self._sources),
                      "PUBLISHER_UNFINISHED")
                try:
                    result, projections = self._final()
                except ValueError:
                    self._fault = self._fault or "PUBLISHER_REJECTED"
                except BaseException:
                    self._fault = "INTERRUPTED"
                    raise
            elapsed = (None if self._fault in ("INVALID_CLOCK", "INTERRUPTED")
                       else self._last - self._options["batch_started"])
            report = _info(self._fault or "complete", seconds=elapsed, planned=len(self._sources),
                           sources=tuple(self._reports), foreground_halted=bool(self._fault))
            self._projections = projections
            self._closed = True
            self._control = None
            self._blocks.clear()
            self._packet = self._series = self._views = self._clock = None
            self._screens.clear()
            self._receipts.clear()
            return report, result
