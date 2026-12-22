"""Skill1 pre-registration work sharing. No GUI access, network, cache or article data.

Use one coordinator per batch. Workers receive read tickets and return references
to checked local results. A recorded read is not evidence of article admission,
source coverage, publication time or permission to deliver.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
from json import JSONEncoder
from math import isfinite
from time import monotonic
from types import MappingProxyType
from typing import Iterable, Optional
from weakref import WeakValueDictionary

from .core import canonical, check, digest


def _present(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


@dataclass(frozen=True)
class ReadRequest:
    """One intended read. References must come from the checked acquisition plan.

    origin identifies each requesting task. target_ref identifies the exact
    resource, never a subject, fuzzy title or stale row index. version_ref must
    identify an immutable revision. state_ref binds purpose, required evidence
    depth, observed changes, coverage window and cutoff. screen_ref identifies
    a single verified snapshot, never the publisher or an entire search.
    """

    origin: str
    publisher: str
    channel: str
    target_ref: str
    version_ref: Optional[str] = None
    state_ref: Optional[str] = None
    screen_ref: Optional[str] = None
    ax: bool = False
    query: Optional[str] = None
    title: Optional[str] = None

    def __post_init__(self):
        check(all(map(_present, (self.origin, self.publisher, self.channel,
                                 self.target_ref))), "MISSING_READ_ID")
        check(all(v is None or _present(v) for v in (
            self.version_ref, self.state_ref, self.screen_ref, self.query, self.title
        )), "BLANK_READ_METADATA")
        check(type(self.ax) is bool, "AX_FLAG")
        if self.channel == "apple_news":
            object.__setattr__(self, "ax", True)
        check(not self.ax or self.title is not None, "AX_TITLE_REQUIRED")

    def key(self):
        # No unversioned cross-screen hit. A new plan never inherits old hits.
        if not self.state_ref or not (self.version_ref or self.screen_ref):
            return (self.origin,)
        return (self.publisher, self.channel, self.target_ref, self.version_ref,
                self.state_ref, None if self.version_ref else self.screen_ref,
                self.ax, self.query, self.title)


@dataclass(frozen=True)
class ReadGroup:
    requests: tuple[ReadRequest, ...]

    @property
    def request(self):
        return self.requests[0]

    @property
    def origins(self):
        return tuple(r.origin for r in self.requests)


def plan(requests: Iterable[ReadRequest]) -> tuple[ReadGroup, ...]:
    """Group exact work in one pass, retaining all original requests in order."""
    seen, groups = set(), {}
    for request in requests:
        check(isinstance(request, ReadRequest), "READ_REQUEST")
        check(request.origin not in seen, "DUPLICATE_ORIGIN")
        seen.add(request.origin)
        groups.setdefault(request.key(), []).append(request)
    return tuple(ReadGroup(tuple(group)) for group in groups.values())


@dataclass(frozen=True)
class AXView:
    """Current observation. Use verified selected tab and actual AX container.

    surface distinguishes the search field, a result card and an article
    container, even when the selected tab and the title have not changed.
    """

    window_ref: str
    tab_ref: str
    frontmost: bool
    publisher: str
    surface: str
    target_ref: Optional[str] = None
    title: Optional[str] = None
    screen_ref: Optional[str] = None
    query: Optional[str] = None
    query_focused: bool = False
    opened_from: Optional[str] = None
    version_ref: Optional[str] = None


# Match core.canonical for this fixed scalar tuple. Only encoder settings
# survive across calls. Every observed identity is encoded and hashed anew.
_IDENTITY_ENCODER = JSONEncoder(sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


class _ObservedViews:
    """Remember a view only while it could still be returned by the operator.

    Equal fields are normal upon a fresh inspection. The same object is not.
    No card streams, source callbacks, or article text are retained here.
    """

    def __init__(self):
        self._live = WeakValueDictionary()
        self._captures = set()
        self._bindings = {}
        self._editions = None
        self._disputed = set()
        self._seen = self._initial_positions = None
        self.response_error = None
        self.reserved_origins = frozenset()

    def _for_source(self, seen, initial):
        """Keep each approval sheet local but share the foreground's observation history."""
        views = _ObservedViews()
        views._live, views._captures = self._live, self._captures
        views._bindings, views._disputed = self._bindings, self._disputed
        views._seen, views._initial_positions = seen, initial
        return views

    def track(self, row):
        """A different source can contradict a lead before either selection has begun."""
        if type(row) is not dict or (self._editions is None and self._seen is None):
            return row
        ref = row.get("target_ref")
        if not isinstance(ref, str):
            return row
        if self._seen is not None:
            # Compare exact identities without holding every unselected headline.
            identity = row.get("publisher"), row.get("title"), row.get("version_ref")
            if (type(identity[0]) is str and type(identity[1]) is str
                    and (identity[2] is None or type(identity[2]) is str)):
                stamp = digest(_IDENTITY_ENCODER.encode(identity).encode("utf-8"))
            else:
                # Preserve the original stack and failure behavior for malformed containers.
                stamp = digest(canonical(identity))
            if self._seen.setdefault(ref, stamp) != stamp:
                self._disputed.add(ref)
        if self._editions is not None and ref in self._editions:
            seen = row.get("publisher"), row.get("title"), row.get("version_ref")
            if seen != self._editions[ref]:
                self._disputed.add(ref)
        return row

    def disputed(self, ref):
        return ref in self._disputed

    def bind_card_field(self, key, value):
        # Only fingerprints survive the screen. A later approved table may
        # add links, but cannot reassign one we already used in this scope.
        check(self._bindings.setdefault(key, value) == value, "AX_MAPPING")

    def reserve_capture(self, ref):
        if ref in self._captures:
            return False
        self._captures.add(ref)
        return True

    def claim_hold(self, hold):
        """Claims span every publisher, including a source that ended on time-out."""
        from .held_screen import ScreenHold

        if type(hold) is not ScreenHold or self._live.get(id(hold)) is hold:
            return False
        self._live[id(hold)] = hold
        return True

    def owns(self, view):
        return type(view) is AXView and self._live.get(id(view)) is view

    def unused(self, view):
        return type(view) is AXView and self._live.get(id(view)) is not view

    def claim(self, view):
        if not self.unused(view):
            return False
        self._live[id(view)] = view
        return True


@dataclass(frozen=True)
class Ticket:
    group: ReadGroup
    attempt: int
    started: float
    deadline: float
    stage: str
    tab_ref: Optional[str] = None
    reused_query: bool = False


@dataclass(frozen=True)
class Attempt:
    ticket: Ticket
    ended: float
    status: str
    reason: Optional[str]
    record_ref: Optional[str]
    observed_version: Optional[str] = None


@dataclass(frozen=True)
class AXTiming:
    """Local elapsed seconds for one finished foreground attempt. No content or IDs."""

    history_index: int
    attempt: int
    route: str
    status: str
    timed_out: bool
    query_seconds: Optional[float]
    preparation_seconds: Optional[float]
    card_seconds: Optional[float]
    detail_seconds: Optional[float]
    total_seconds: float


@dataclass(frozen=True)
class ReadOutcome:
    """One original request at a checkpoint, before registration or coverage checks."""

    origin: str
    status: str
    reason: Optional[str]
    record_ref: Optional[str]
    attempt: int
    publisher: str
    channel: str
    leader: str
    request: ReadRequest


def _number(v):
    try:
        return type(v) in (int, float) and isfinite(v)
    except OverflowError:
        return False


def _deadline(start, seconds):
    end = start + seconds
    check(_number(end) and end > start, "INVALID_DEADLINE")
    return end


def _batch_deadline(batch_started, batch_seconds, source_seconds, retries):
    """Bound both discovery and dispatch by the caller's original S42/S43/S46/S47 limits."""
    check(_number(batch_seconds) and 0 < batch_seconds <= 60 * 60, "BATCH_LIMIT")
    check(_number(source_seconds) and 0 < source_seconds <= 5 * 60, "SOURCE_LIMIT")
    check(type(retries) is int and retries in (0, 1), "RETRY_LIMIT")
    check(_number(batch_started), "BATCH_START")
    return _deadline(batch_started, batch_seconds)


class _ClockFault(ValueError):
    """No valid end timestamp exists for unfinished work."""


def _document_id(request, observed=None):
    return request.publisher, request.channel, request.target_ref, request.version_ref or observed


class ReadQueue:
    """Single-owner dispatcher with one AX lane and independent non-AX tickets.

    Calls are serialized by the coordinator. A worker must respect the absolute
    monotonic deadline and report interruptions. Only the failing group may
    resume. The queue and its attempt ledger live for the original batch only.
    """

    def __init__(self, requests, *, batch_started, batch_seconds,
                 source_seconds, retries, ax_window_ref=None, ax_tab_ref=None,
                 fallback_for=None, clock=monotonic, source_started=None):
        self._end = _batch_deadline(batch_started, batch_seconds, source_seconds, retries)
        self._started = batch_started
        self._sequence = None
        self._unique_revision = False
        self._views = _ObservedViews()
        self._batch_ref = None
        self._clock = clock
        self._clock_failed = False
        self._pinned_documents = {}
        self._disputed = set()
        self._last = batch_started
        self._seconds = source_seconds
        self._retries = retries
        self._window = ax_window_ref
        self._source_tab = ax_tab_ref
        self._deadlines, self._active, self._retried = {}, {}, set()
        self._attempts = {}
        self._history = []
        # The single foreground lane already samples every stage boundary.
        self._ax_timings = []
        self._card_since = self._detail_since = None
        # A late version can make a read fail. It never grants permission
        # to reuse the read across targets, screens or future batches.
        self._observed = {}
        self._lanes = {False: deque(), True: deque()}
        self._ax_busy = False
        self._ax_halted = False
        self._last_search = None
        self._planned_recheck = None
        # An initial scan is never a successful previous read. Its one
        # opportunity belongs to the original first group, not the next hit.
        self._offer_open = True
        self._first_recheck = None
        # Finish a publisher before switching the foreground to another one.
        publishers = {}
        self._requests = tuple(requests)
        groups = plan(self._requests)
        self._leaders = {r.origin: g.request.origin for g in groups for r in g.requests}
        self._waiting = {}
        self._bind_fallbacks(fallback_for)
        for group in groups:
            r = group.request
            if r.ax:
                check(_present(self._window), "AX_WINDOW_REQUIRED")
                check(_present(ax_tab_ref), "AX_TAB_REQUIRED")
                check(r.version_ref is not None or r.screen_ref is not None, "AX_SCOPE_REQUIRED")
            parents = {self._leaders.get(self._fallback_for.get(o)) for o in group.origins}
            check(len(parents) == 1, "MIXED_FALLBACK_GROUP")
            parent = parents.pop()
            if parent is not None:
                self._waiting.setdefault(parent, []).append(group)
            elif r.ax:
                publishers.setdefault(r.publisher, []).append((group, 1, ax_tab_ref))
            else:
                self._lanes[False].append((group, 1, None))
        for batch in publishers.values():
            self._lanes[True].extend(batch)
        now = self._now()
        # Discovery and screen matching may precede dispatch. Those actions
        # already consumed part of this publisher's original budget.
        if source_started is not None:
            sources = {r.publisher for r in self._requests}
            check(type(source_started) is dict and source_started.keys() <= sources, "SOURCE_START")
            for publisher, start in source_started.items():
                check(_number(start) and batch_started <= start <= now, "SOURCE_START")
                self._deadlines[publisher] = min(self._end, _deadline(start, self._seconds))

    def _start_sequence(self, targets, starts, views, *, scopes=None):
        """Reserve an empty queue for one approved, ordered review. No binding or ticket yet."""
        from .triage import _planned

        check(self._sequence is None and not self._requests and not self._ax_halted
              and type(views) is _ObservedViews and views._editions is None
              and _present(self._window) and _present(self._source_tab), "SEQUENCE_QUEUE")
        check(type(targets) in (tuple, list) and type(starts) is dict, "SEQUENCE_PLAN")
        expected = _planned(targets)
        check({t.publisher for t in targets} <= starts.keys()
              and all(_number(s) and self._started <= s <= self._last for s in starts.values()),
              "SOURCE_START")
        deadlines = {p: min(self._end, _deadline(s, self._seconds)) for p, s in starts.items()}
        # An intervening, unselected screen can separate two otherwise equal scopes.
        boundaries = None
        if scopes is not None:
            check(type(scopes) is tuple and all(type(run) is tuple and run for run in scopes),
                  "SEQUENCE_SCOPES")
            positions = tuple(i for run in scopes for i in run)
            check(all(type(i) is int for i in positions)
                  and positions == tuple(range(len(expected))), "SEQUENCE_SCOPES")
            boundaries = {run[0] for run in scopes}
        sequence, editions = {}, {}
        prior, block = None, -1
        for i, t in enumerate(expected.values()):
            check(t.channel == "apple_news" and t.screen_ref is t.fallback_for is None
                  and all(map(_present, (t.title, t.target_ref, t.version_ref, t.query))), "SEQUENCE_TARGET")
            edition = t.publisher, t.title, t.version_ref
            check(editions.setdefault(t.target_ref, edition) == edition, "SEQUENCE_EDITION")
            scope = t.publisher, t.query, t.state_ref
            new_run = scope != prior if boundaries is None else i in boundaries
            check(new_run or scope == prior, "SEQUENCE_SCOPES")
            if new_run:
                block, prior = block + 1, scope
            sequence[t.origin] = (i, block, replace(t))
        self._sequence = sequence
        self._last_block = -1
        self._scope_screens = set()
        self._deadlines = deadlines
        self._unique_revision = True
        self._views = views
        views._editions = editions
        self._discard_first()

    def _append_scope(self, requests, *, reuse_first):
        """Append one just-bound run, never reopening a previous scope or a retry budget."""
        check(self._sequence is not None and not self._ax_halted and not self._active
              and not any(self._lanes.values()), "SEQUENCE_QUEUE")
        check(type(requests) in (tuple, list) and requests and type(reuse_first) is bool,
              "SEQUENCE_REQUESTS")
        bound = []
        block = screen = None
        previous = -1
        for r in requests:
            check(type(r) is ReadRequest and r.ax and _present(r.screen_ref)
                  and r.origin in self._sequence, "SEQUENCE_REQUEST")
            position, run, target = self._sequence[r.origin]
            if block is None:
                block, screen = run, r.screen_ref
            check(run == block and block > self._last_block and r.screen_ref == screen
                  and screen not in self._scope_screens and position > previous, "SEQUENCE_ORDER")
            replace(target, screen_ref=screen).verify(r)
            bound.append(replace(r))
            previous = position
        groups = plan(bound)
        self._last_block = block
        self._scope_screens.add(screen)
        self._last_search = None
        self._discard_first()
        self._requests += tuple(bound)
        for group in groups:
            self._leaders.update(dict.fromkeys(group.origins, group.request.origin))
            if not self._conflict(group.request):
                self._lanes[True].append((group, 1, self._source_tab))
        first = groups[0]
        return (reuse_first and not self._conflict(first.request)
                and self._reserve_first(first, self._query_scope(first, 1, self._source_tab)))

    def _bind_fallbacks(self, links):
        check(links is None or isinstance(links, dict), "FALLBACK_MAP")
        self._fallback_for = MappingProxyType(dict(links or {}))
        tasks = {r.origin: r for r in self._requests}
        for origin, parent in self._fallback_for.items():
            check(_present(parent) and origin in tasks and parent in tasks
                  and parent not in self._fallback_for, "FALLBACK_PARENT")
            source, alternate = tasks[parent], tasks[origin]
            check(source.publisher == alternate.publisher and source.channel != alternate.channel
                  and source.state_ref and source.state_ref == alternate.state_ref, "FALLBACK_SCOPE")

    @property
    def fallback_for(self):
        return self._fallback_for

    @property
    def clock_failed(self):
        return self._clock_failed

    def _lose_clock(self):
        """Freeze even when a joint observation failed outside the ticket dispatcher."""
        self._clock_failed = True
        self._active.clear()
        self._waiting.clear()
        for lane in self._lanes.values():
            lane.clear()
        self._ax_halted, self._ax_busy = True, False
        self._last_search = self._planned_recheck = None
        self._discard_first()

    def _now(self):
        if self._clock_failed:
            raise _ClockFault("INVALID_CLOCK")
        try:
            now = self._clock()
            check(_number(now) and now >= self._last, "INVALID_CLOCK")
        except Exception:
            # Do not read a bad clock again, manufacture a finish time or
            # accidentally enable a backup. Completed attempts stay intact.
            self._lose_clock()
            raise _ClockFault("INVALID_CLOCK") from None
        except BaseException:
            # Never resume a queue across an interrupted time reading.
            self._lose_clock()
            raise
        self._last = now
        return now

    def _conflict(self, item):
        if self._sequence is not None and self._views.disputed(item.target_ref):
            return True
        if not self._disputed:
            return False
        # A version learned on the live receipt applies only to its original
        # group, including aliases. It never changes the approved grouping.
        version = self._observed.get(self._leaders[item.origin])
        return _document_id(item, version) in self._disputed

    def _pin_document(self, ticket, checksum):
        """Called only after the read and the independent manifest agree."""
        key = _document_id(ticket.group.request)
        if self._pinned_documents.setdefault(key, checksum) != checksum:
            self._disputed.add(key)
        return key not in self._disputed

    @property
    def history(self) -> tuple[Attempt, ...]:
        return tuple(self._history)

    def ax_timings(self) -> tuple[AXTiming, ...]:
        """A passive snapshot. No clock read, expiry, active or undispatched work."""
        return tuple(self._ax_timings)

    def _record_ax_timing(self, entry: Attempt):
        ticket, end = entry.ticket, entry.ended
        recheck = ticket.reused_query or ticket is self._planned_recheck
        self._planned_recheck = None
        route = "recheck" if recheck else ("query" if ticket.group.request.query else "direct")
        if recheck and self._first_recheck is not None and ticket.group is self._first_recheck[0]:
            route = "initial_recheck"
        self._discard_first()
        card, detail = self._card_since, self._detail_since
        initial = (card if card is not None else end) - ticket.started
        self._ax_timings.append(AXTiming(
            history_index=len(self._history) - 1, attempt=ticket.attempt, route=route,
            status=entry.status, timed_out=end >= ticket.deadline,
            query_seconds=initial if route == "query" else None,
            preparation_seconds=initial if recheck else None,
            card_seconds=None if card is None else (detail if detail is not None else end) - card,
            detail_seconds=None if detail is None else end - detail,
            total_seconds=end - ticket.started,
        ))
        self._card_since = self._detail_since = None

    def outcomes(self) -> dict[str, ReadOutcome]:
        """Expire overdue work and fan the latest state out to every original origin.

        Report the actual dispatch count, even if a queued retry was skipped.
        Only an on-time read exposes a reference.
        Successful reads still require separate source and evidence checks.
        """
        self.expire()
        last = {entry.ticket.group.request.origin: entry for entry in self._history}
        results = {}
        for item in self._requests:
            leader = self._leaders[item.origin]
            ticket = self._active.get(leader)
            entry = last.get(leader)
            attempt = self._attempts.get(leader, 0)
            reason = record_ref = None
            if self._clock_failed and (entry is None or entry.status == "retry"):
                status, reason = "gap", "INVALID_CLOCK"
            elif self._conflict(item) and (
                    entry is None or entry.status != "gap"):
                status, reason = "gap", "DOCUMENT_CONFLICT"
            elif ticket is not None:
                status = "active"
            elif entry is None:
                status = "queued"
            else:
                status, reason = entry.status, entry.reason
                if status == "read":
                    check(entry.ended < entry.ticket.deadline and _present(entry.record_ref)
                          and reason is None and attempt > 0, "INVALID_READ_OUTCOME")
                    record_ref = entry.record_ref
            results[item.origin] = ReadOutcome(item.origin, status, reason, record_ref, attempt,
                                               item.publisher, item.channel, leader, item)
        return results

    def _release_fallbacks(self, entry):
        """Release only after a primary terminal gap, with the original deadline."""
        if entry.status == "retry":
            return
        source = entry.ticket.group.request
        for group in self._waiting.pop(source.origin, ()):
            now = entry.ended
            ax = group.request.ax
            if entry.status == "read":
                self._skip(group, now, "FALLBACK_NOT_NEEDED")
            elif entry.reason == "DOCUMENT_CONFLICT":
                self._skip(group, now, "DOCUMENT_CONFLICT")
            elif now >= entry.ticket.deadline:
                self._skip(group, now, self._timeout(now))
            elif source.origin not in self._attempts:
                self._skip(group, now, "PRIMARY_NOT_ATTEMPTED")
            elif ax and self._ax_halted:
                self._skip(group, now, "AX_HALTED")
            else:
                self._lanes[ax].append((group, 1, self._source_tab if ax else None))

    def _skip(self, group, now, reason):
        # No foreground attempt occurred. An unused backup on another
        # channel must not invalidate the selected tab of a live recheck.
        if self._first_recheck is not None and group is self._first_recheck[0]:
            self._discard_first()
        deadline = self._deadlines.get(group.request.publisher, self._end)
        ticket = Ticket(group, 0, now, deadline, "skipped")
        entry = Attempt(ticket, now, "gap", reason, None)
        self._history.append(entry)
        self._release_fallbacks(entry)

    def take(self, *, ax: bool) -> Optional[Ticket]:
        """None means no dispatchable ticket on this lane, never empty coverage."""
        check(type(ax) is bool, "AX_FLAG")
        if ax and self._ax_busy:
            return None
        lane = self._lanes[ax]
        while lane:
            now = self._now()
            group, attempt, tab_ref = lane.popleft()
            r = group.request
            if self._conflict(r):
                self._skip(group, now, "DOCUMENT_CONFLICT")
                continue
            if r.publisher not in self._deadlines:
                self._deadlines[r.publisher] = (self._end if now >= self._end else
                                                min(self._end, _deadline(now, self._seconds)))
            deadline = self._deadlines[r.publisher]
            if now >= deadline:
                self._skip(group, now, self._timeout(now))
                continue
            stage = ("query" if r.query else "card") if ax else "read"
            ticket = Ticket(group, attempt, now, deadline, stage, tab_ref)
            self._active[r.origin] = ticket
            self._attempts[r.origin] = attempt
            if ax:
                self._ax_busy = True
                self._card_since = now if stage == "card" else None
            return ticket
        return None

    def _timeout(self, now):
        return "BATCH_TIMEOUT" if now >= self._end else "SOURCE_TIMEOUT"

    def _current(self, ticket):
        if self._clock_failed:
            raise _ClockFault("INVALID_CLOCK")
        check(isinstance(ticket, Ticket) and
              self._active.get(ticket.group.request.origin) is ticket, "STALE_TICKET")
        return self._now()

    def ready(self, ticket: Ticket) -> bool:
        """Check this live ticket immediately before a handoff or observation."""
        now = self._current(ticket)
        if self._conflict(ticket.group.request):
            self._finish(ticket, now, "DOCUMENT_CONFLICT")
            return False
        if now < ticket.deadline:
            return True
        self._finish(ticket, now, halt_ax=ticket.group.request.ax)
        return False

    def _finish(self, ticket, now, reason=None, record_ref=None, *, halt_ax=False,
                retry_tab=None):
        r = ticket.group.request
        del self._active[r.origin]
        if r.ax:
            self._ax_busy = False
        if now >= ticket.deadline:
            reason = self._timeout(now)
        status = "gap" if reason else "read"
        if (not halt_ax and reason in ("LOADING", "INTERRUPTED", "TRANSIENT", "QUERY_ECHO")
                and ticket.attempt <= self._retries and r.publisher not in self._retried):
            self._retried.add(r.publisher)
            self._lanes[r.ax].appendleft((ticket.group, ticket.attempt + 1,
                                          ticket.tab_ref or retry_tab))
            status = "retry"
        if r.ax:
            self._last_search = self._context(ticket) if status == "read" else None
        entry = Attempt(ticket, now, status, reason, record_ref, self._observed.get(r.origin))
        self._history.append(entry)
        if r.ax:
            self._record_ax_timing(entry)
        if halt_ax:
            self._ax_halted = True
            lane = self._lanes[True]
            while lane:
                self._skip(lane.popleft()[0], now, "AX_HALTED")
        self._release_fallbacks(entry)
        return entry

    def expire(self):
        """Sweep abandoned workers and timed-out queued items at a checkpoint."""
        if self._clock_failed:
            return
        try:
            now = self._now()
        except _ClockFault:
            return
        for ticket in tuple(self._active.values()):
            if self._conflict(ticket.group.request):
                self._finish(ticket, now, "DOCUMENT_CONFLICT")
            elif ticket.deadline <= now:
                self._finish(ticket, now, halt_ax=ticket.group.request.ax)
        for lane in self._lanes.values():
            for _ in range(len(lane)):
                item = lane.popleft()
                if self._sequence is not None and self._conflict(item[0].request):
                    self._skip(item[0], now, "DOCUMENT_CONFLICT")
                elif now >= self._deadlines.get(item[0].request.publisher, self._end):
                    self._skip(item[0], now, self._timeout(now))
                else:
                    lane.append(item)

    def fail(self, ticket, reason: str) -> Attempt:
        """Only explicitly transient faults retry. Unknown AX state stops the lane."""
        check(_present(reason), "MISSING_FAILURE_REASON")
        stop = ticket.group.request.ax and reason not in (
            "LOADING", "TRANSIENT", "NOT_FOUND", "UNAVAILABLE", "PARTIAL"
        )
        return self._finish(ticket, self._current(ticket), reason, halt_ax=stop)

    def _consistent(self, request, version):
        expected = request.version_ref or self._observed.get(request.origin)
        if (version is not None and not _present(version)) or (
                expected is not None and version != expected):
            return False
        if version is not None:
            self._observed.setdefault(request.origin, version)
        return True

    def _mismatch(self, ticket, view):
        r = ticket.group.request
        if not (self._views.claim(view) and view.frontmost is True
                and view.window_ref == self._window and _present(view.tab_ref)
                and view.publisher == r.publisher):
            return "AX_MISMATCH"
        if ticket.stage == "query":
            if (view.surface != "search" or view.query_focused is not True
                    or view.opened_from is not None or ticket.tab_ref != view.tab_ref):
                return "AX_MISMATCH"
            return None if view.query == r.query else "QUERY_ECHO"
        if (view.query_focused is not False or
                (view.target_ref, view.title) != (r.target_ref, r.title)):
            return "AX_MISMATCH"
        if ticket.stage == "card":
            valid = (view.surface == "card"
                     and view.opened_from is None and ticket.tab_ref == view.tab_ref
                     and r.query == view.query
                     and (not r.screen_ref or r.screen_ref == view.screen_ref))
        else:
            parent = None if view.tab_ref == ticket.tab_ref else ticket.tab_ref
            valid = view.surface == "article" and view.opened_from == parent
        return None if valid and self._consistent(r, view.version_ref) else "AX_MISMATCH"

    def _query_scope(self, group, attempt, tab):
        r = group.request
        if (attempt != 1 or r.channel != "apple_news" or not r.query
                or not r.screen_ref or not r.state_ref or tab != self._source_tab):
            return None
        # A versioned read may serve several screens. That alone never
        # authorizes reuse of a visible search across those screens.
        if any(item.screen_ref != r.screen_ref or item.origin in self._fallback_for
               for item in group.requests):
            return None
        return (self._window, tab, r.publisher, r.channel, r.query,
                r.screen_ref, r.state_ref)

    def _context(self, ticket):
        return self._query_scope(ticket.group, ticket.attempt, ticket.tab_ref)

    def _offer_first(self, requests: tuple[ReadRequest, ...]) -> bool:
        """Reserve one fresh inspection of the independently verified initial screen.

        The owner has just checked the current source window, tab and exact
        approved bindings. A declined offer grants no new read permission.
        """
        if not self._offer_open:
            return False
        self._offer_open = False
        if (self._attempts or self._history or not self._lanes[True]
                or type(requests) is not tuple or not requests):
            return False
        group, attempt, tab = self._lanes[True][0]
        context = self._query_scope(group, attempt, tab)
        if context is None or group.request.publisher not in self._deadlines:
            return False
        by_origin = {r.origin: r for r in self._requests}
        offered = set()
        for item in requests:
            if (type(item) is not ReadRequest or item.origin in offered
                    or item.origin in self._fallback_for or item != by_origin.get(item.origin)
                    or (item.publisher, item.channel, item.query, item.screen_ref,
                        item.state_ref) != context[2:]):
                return False
            offered.add(item.origin)
        return offered.issuperset(group.origins) and self._reserve_first(group, context)

    def _reserve_first(self, group, context):
        if context is None or self._now() >= self._deadlines[group.request.publisher]:
            return False
        self._first_recheck = (group, context)
        return True

    def _discard_first(self):
        """Drop an unused initial surface, without changing the last completed read."""
        self._offer_open = False
        self._first_recheck = None

    def _same_search(self, ticket):
        if self._first_recheck is not None:
            group, context = self._first_recheck
            return ticket.group is group and self._context(ticket) == context
        return self._last_search is not None and self._context(ticket) == self._last_search

    def can_recheck(self, ticket: Ticket) -> bool:
        """A hint to inspect the current result surface, never permission to open."""
        now = self._current(ticket)
        return (ticket.stage == "query" and now < ticket.deadline and not self._ax_halted
                and self._same_search(ticket))

    def _select_recheck(self, ticket):
        """The operator reserved preparation time, but has not observed cards."""
        if not self.can_recheck(ticket):
            return False
        self._planned_recheck = ticket
        return True

    def _visible_cards(self, ticket, view, cards):
        """Never touch a lazy AX card source after losing its verified surface."""
        from .ax_cards import _items
        observed = _items(cards, view, self._views, self._batch_ref, ticket.group.request.state_ref,
                          lambda nodes, total: self._raw_cards(ticket, view, nodes))
        if self._sequence is None:
            return observed
        return map(self._views.track, observed)

    def _raw_cards(self, ticket, view, cards):
        check(view.window_ref == self._window and not isinstance(cards, (str, bytes, dict)),
              "AX_SURFACE")
        active = self._active.get(ticket.group.request.origin)
        check(active is not None and active.group is ticket.group and active.stage == "card"
              and (active is ticket or (active.reused_query and ticket.stage == "query"))
              and self._current(active) < active.deadline, "AX_SCOPE")
        iterator = iter(cards)
        while True:
            check(self._current(active) < active.deadline, "AX_DEADLINE")
            try:
                item = next(iterator)
            except StopIteration:
                return
            check(self._current(active) < active.deadline, "AX_DEADLINE")
            yield item

    def _begin_recheck(self, ticket: Ticket) -> Optional[Ticket]:
        now = self._current(ticket)
        check(ticket.stage == "query" and not self._ax_halted and self._same_search(ticket),
              "NO_CURRENT_SEARCH")
        self._last_search = None
        if now >= ticket.deadline:
            self._finish(ticket, now)
            return None
        card = replace(ticket, stage="card", reused_query=True)
        self._active[ticket.group.request.origin] = card
        self._card_since = now
        return card

    def recheck(self, ticket: Ticket, *, observe) -> Optional[Ticket]:
        """Skip retyping after a verified initial scan or adjacent successful work.

        The foreground owner must observe a unique live match after this ticket
        was issued. Do not pass a cached view. The callback performs no action.
        Replacing the ticket before observation closes the old search path.
        """
        check(callable(observe), "NO_CURRENT_SEARCH")
        card = self._begin_recheck(ticket)
        if card is None:
            return None
        try:
            view = observe()
        except Exception:
            # No provider details cross into the attempt ledger.
            view = None
        if self._clock_failed:
            raise _ClockFault("INVALID_CLOCK") from None
        if isinstance(view, AXView) and (view.query_focused is not False or view.opened_from is not None):
            view = None
        if self._active.get(ticket.group.request.origin) is not card:
            return None
        return self.confirm(card, view)

    def confirm(self, ticket, view: AXView) -> Optional[Ticket]:
        """Check the search field before Return and current card before opening.

        A mismatch returns no authorization to act. Reuse of the prior ticket
        is rejected even if a caller copies its fields.
        """
        now = self._current(ticket)
        check(ticket.stage in ("query", "card"), "AX_STAGE")
        reason = self._mismatch(ticket, view)
        if reason:
            self._finish(ticket, now, reason, halt_ax=reason == "AX_MISMATCH",
                         retry_tab=view.tab_ref if reason == "QUERY_ECHO" else None)
            return None
        if now >= ticket.deadline:
            self._finish(ticket, now)
            return None
        stage = "card" if ticket.stage == "query" else "open"
        next_ticket = replace(ticket, stage=stage, tab_ref=view.tab_ref)
        self._active[ticket.group.request.origin] = next_ticket
        if stage == "card":
            self._card_since = now
        else:
            self._detail_since = now
        return next_ticket

    def complete(self, ticket, *, record_ref, target_ref, version_ref, state_ref,
                 view: Optional[AXView] = None) -> Attempt:
        """Record only a local reference. A gap's record_ref is quarantined."""
        now = self._current(ticket)
        r = ticket.group.request
        check(ticket.stage in ("open", "read"), "UNCONFIRMED_AX")
        check(_present(record_ref), "READ_RECEIPT_REQUIRED")
        if r.ax and self._mismatch(ticket, view):
            return self._finish(ticket, now, "AX_MISMATCH", halt_ax=True)
        if (target_ref != r.target_ref or state_ref != r.state_ref
                or not self._consistent(r, version_ref)):
            return self._finish(ticket, now, "CHANGED", record_ref, halt_ax=r.ax)
        if self._conflict(r):
            return self._finish(ticket, now, "DOCUMENT_CONFLICT")
        return self._finish(ticket, now, record_ref=record_ref)
