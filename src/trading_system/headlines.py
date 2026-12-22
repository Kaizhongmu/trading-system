"""Review visible metadata before a headline is known. No GUI, I/O or read authority."""
from __future__ import annotations

from dataclasses import dataclass, fields, replace
from threading import Lock
from time import monotonic

from .card_index import _CardIndex
from .collection import AXView, _number
from .core import check
from .discovery import _Expired, _Guard, _InvalidClock, _surface
from .review_timing import _ReviewTiming
from .targets import _observation_pair


@dataclass(frozen=True, repr=False)
class ScreenPlan:
    """One independently authorized results screen. state_ref binds purpose and cutoff."""

    origin: str
    channel: str
    publisher: str
    query: str
    state_ref: str
    window_ref: str
    tab_ref: str

    def __post_init__(self):
        check(self.channel == "apple_news" and all(type(v) is str and v.strip()
              for v in vars(self).values()), "HEADLINE_SCOPE")

    @property
    def scope(self):
        return self.publisher, self.query, self.state_ref


def _review_plan(plans, approved, starts):
    check(type(plans) in (tuple, list) and plans and all(type(p) is ScreenPlan for p in plans)
          and type(approved) in (tuple, list, set, frozenset)
          and all(type(p) is ScreenPlan for p in approved), "HEADLINE_PLAN")
    names = {f.name for f in fields(ScreenPlan)}
    check(all(vars(p).keys() == names for p in (*plans, *approved)), "HEADLINE_PLAN")
    plans = tuple(replace(p) for p in plans)
    approved = tuple(replace(p) for p in approved)
    check(len({p.origin for p in plans}) == len(plans)
          and len({p.origin for p in approved}) == len(approved)
          and set(plans) == set(approved), "HEADLINE_PERMISSION")
    check(len({(p.window_ref, p.tab_ref) for p in plans}) == 1, "HEADLINE_LANE")
    check(type(starts) is dict and starts.keys() == {p.publisher for p in plans}
          and all(_number(start) for start in starts.values()), "SOURCE_START")
    return tuple(plans)


def _valid_before(view, plan, options, previous):
    if type(view) is not AXView:
        return False
    if view.surface == "search":
        return (_surface(view, plan, options, search=True)
                and view.target_ref is view.title is view.version_ref is view.screen_ref is None)
    # Scrolling has no fresh query input. It needs a new observation of the
    # immediately preceding results surface and exactly the same scope.
    return (previous is not None and previous == (plan.scope, view)
            and _surface(view, plan, options, search=False))


class HeadlineReview:
    """One joint review packet, one foreground operator, no opening any card.

    Authorize each planned screen separately. Do not release partial groups.
    Every contributing source must still be within its original budget when
    the last conflict check is done. Keep unrelated packets independent.
    """

    def __init__(self, plans, *, approved, source_started, batch_started,
                 source_seconds, batch_seconds, retries, clock=monotonic, batch_ref=None):
        check(not hasattr(self, "_gate"), "HEADLINE_INITIALIZED")
        self._gate = Lock()
        check(batch_ref is None or (type(batch_ref) is str and batch_ref.strip()), "EDITORIAL_BATCH")
        self._batch_ref = batch_ref
        self._plans = _review_plan(plans, approved, source_started)
        self._options = dict(batch_started=batch_started, batch_seconds=batch_seconds,
                             source_seconds=source_seconds, retries=retries,
                             ax_window_ref=self._plans[0].window_ref, ax_tab_ref=self._plans[0].tab_ref)
        self._starts = dict(source_started)
        self._guard = _Guard(clock, min(self._starts.values()), self._options)
        now = self._guard()
        check(all(batch_started <= start <= now for start in self._starts.values()),
              "SOURCE_START")
        self._metrics = _ReviewTiming(len(self._plans))
        self._index = _CardIndex()
        self._screens = set()
        self._previous = self._hold = None
        self._error = None
        self._halted = False
        self._closed = False
        self._actions = ()
        self._intents = frozenset()
        self._routes = None
        self._positions_ready = True

    @classmethod
    def from_requests(cls, requests, *, approved, batch_ref, draft=False, untouched=False,
                      no_retries=False, source_started, batch_started, source_seconds,
                      batch_seconds, retries, clock=monotonic):
        """Pre-plan only. Each row needs independent approval for this observation.

        The coordinator verifies the original clock, scope, permissions and
        absence of outstanding actions. A shared intent is not a live screen.
        """
        from .screen_plan import _compile
        from .screen_results import _ScreenResults

        check(cls is HeadlineReview and type(requests) in (tuple, list)
              and type(approved) in (tuple, list) and requests is not approved, "SCREEN_SHEETS")
        requests, approved = tuple(requests), tuple(approved)
        plans, permissions, positions, actions = _compile(
            requests, approved=approved, batch_ref=batch_ref, draft=draft, untouched=untouched,
            no_retries=no_retries)
        intents = frozenset(r.shared_ref for r in requests if r.shared_ref is not None)
        packet = cls(plans, approved=permissions, source_started=source_started,
                     batch_started=batch_started, source_seconds=source_seconds,
                     batch_seconds=batch_seconds, retries=retries, clock=clock, batch_ref=batch_ref)
        packet._actions = actions
        packet._intents = intents
        packet._routes = _ScreenResults(positions)
        return packet

    def request_groups(self):
        """Coordinator only. One tuple of original request positions per physical step."""
        check(self._routes is not None, "NO_SCREEN_REQUESTS")
        return self._routes.requests

    def positions_for(self, position):
        """After closing, project just one applicant's local card numbers."""
        check(self._gate.acquire(False), "HEADLINE_INACTIVE")
        try:
            check(self._routes is not None, "NO_SCREEN_REQUESTS")
            check(self._closed and self._positions_ready, "REVIEW_UNFINISHED")
            return self._routes.read(position, self._metrics.status)
        finally:
            self._gate.release()

    def __getstate__(self):
        raise TypeError("PROCESS_LOCAL_REVIEW")

    def timing(self):
        """Return detached local counts, even after failure. Never read a clock or queue."""
        check(self._gate.acquire(False), "HEADLINE_INACTIVE")
        try:
            return self._metrics.summary(self._halted)
        finally:
            self._gate.release()

    def _drop(self):
        # No trustworthy endpoint on clock failure, interruption or unexpected exit.
        self._metrics.end(None, interrupted=True)
        if self._guard is not None:
            self._metrics.counts["cards_fetched"] = self._guard.cards
        self._index = self._previous = self._guard = self._hold = None
        self._screens.clear()
        self._plans = ()
        self._batch_ref = None
        self._actions = ()
        self._intents = frozenset()
        self._options.clear()
        self._starts.clear()

    def _fail(self, reason):
        self._error = reason
        self._metrics.status = reason
        if reason in ("INVALID_CLOCK", "INTERRUPTED"):
            self._halted = True
        self._drop()
        return reason

    def _stop(self, cause):
        self._halted = self._halted or self._guard.foreground_failed(cause)
        if isinstance(cause, _InvalidClock):
            return self._fail("INVALID_CLOCK")
        try:
            now = self._guard()
        except _InvalidClock:
            return self._fail("INVALID_CLOCK")
        self._metrics.end(now, interrupted=True)
        if now >= self._guard.batch_end:
            return self._fail("BATCH_TIMEOUT")
        if now >= self._guard.source_end:
            return self._fail("SOURCE_TIMEOUT")
        return self._fail("AX_MISMATCH")

    def scan(self, position, *, search_view, observe):
        """One original screen position. Never returns a partial shortlist."""
        check(self._gate.acquire(False), "HEADLINE_INACTIVE")
        try:
            check(not self._closed and not self._error, "HEADLINE_INACTIVE")
            return self._scan(position, search_view, observe)
        finally:
            self._gate.release()

    def _scan(self, position, search_view, observe):
        if not (type(position) is int and position == len(self._screens) < len(self._plans)
                and callable(observe)):
            self._fail("HEADLINE_ORDER")
            raise ValueError("HEADLINE_ORDER")
        plan = self._plans[position]
        self._metrics.counts["attempted_screens"] += 1
        guard = self._guard
        try:
            # The operator has already supplied this observation. Validate
            # it even at cutoff, before asking for any new observation.
            check(_valid_before(search_view, plan, self._options, self._previous)
                  and self._guard.views.claim(search_view), "AX_SEARCH")
            if self._actions:
                check((self._actions[position] == "scroll") == (search_view.surface == "results"),
                      "AX_SEARCH")
            self._guard.check()
            route = "search" if search_view.surface == "search" else "scroll"
            self._metrics.start(route + "_view", self._guard.last)
            from .held_screen import HeldScreen, _Hold
            observed_screen = observe()
            if type(observed_screen) is HeldScreen:
                # The complete original packet must be a single independently
                # authorized search. No old focus or scroll becomes a shortcut.
                check(self._actions == ("search",) and len(self._plans) == 1 and position == 0,
                      "HOLD_SCOPE")
                self._hold = guard.watch = _Hold(observed_screen, plan=plan,
                                                 batch_ref=self._batch_ref, history=guard.views)
                view, cards = observed_screen.view, observed_screen.cards
            else:
                view, cards = _observation_pair(observed_screen)
            check(self._guard.views.claim(view) and _surface(view, plan, self._options, search=False)
                  and view.screen_ref not in self._screens
                  and view.screen_ref not in self._intents, "AX_SURFACE")
            observed = self._guard.stream(cards, (), view=view, batch=self._batch_ref,
                                          state=plan.state_ref)
            self._guard.check()
            self._metrics.end(self._guard.last)
            self._metrics.start(route + "_cards", self._guard.last)
            scope = plan.scope
            initial = self._guard.views._initial_positions
            for i, card in enumerate(observed):
                self._index.add(position, i, scope, card)
                if initial is not None and card["publisher"] == plan.publisher:
                    initial.append((card["target_ref"], (position, i)))
            if self._hold is not None:
                check(self._hold.matches(view), "HOLD_SURFACE")
            self._guard.check()
            self._metrics.end(self._guard.last)
            self._metrics.counts["cards_fetched"] = self._guard.cards
            self._metrics.counts["complete_screens"] += 1
            self._screens.add(view.screen_ref)
            self._previous = (scope, view)
            return "scanned"
        except Exception as exc:
            return self._stop(exc)
        except BaseException:
            self._fail("INTERRUPTED")
            raise
        finally:
            if guard.watch is not None:
                # A simultaneous loss of the surface invalidates the whole
                # foreground, even when expiry owns the diagnostic status.
                if not guard.watch.intact():
                    self._halted = True
                guard.watch.release()
                guard.watch = None

    def finish(self, *, verified=frozenset()):
        """Return only local review positions. Discard metadata even on failure.

        verified contains separately established immutable revision identities
        (publisher, full title, target reference, revision). Defaults to none.
        """
        return self._seal(verified, None)[0]

    def handoff(self, *, verified, select, approve, search, observe, bindings, reuse_first=False):
        """Instead of finish, try one separately approved transfer in this process.

        The two readers independently return (original group, Target) pairs.
        Positions are provenance only. A fresh search and independent screen
        binding remain mandatory. Returns (anonymous report, batch or None).
        """
        from .headline_handoff import _transfer

        return _transfer(self, verified=verified, select=select, approve=approve,
                         search=search, observe=observe, bindings=bindings, reuse_first=reuse_first)

    def sequence(self, *, verified, select, approve):
        """Seal once and authorize ordered scopes. This operation makes no searches.

        Inspect and finish each scope from the shared foreground coordinator.
        Only a completed sequence can return a combined batch.
        """
        from .review_sequence import _sequence

        return _sequence(self, verified=verified, select=select, approve=approve)

    def _seal(self, verified, submit):
        check(self._gate.acquire(False), "HEADLINE_INACTIVE")
        try:
            check(not self._closed, "HEADLINE_INACTIVE")
            self._closed = True
            try:
                result = self._finish(verified, submit)
            except ValueError:
                self._metrics.status = "REJECTED"
                raise
            except BaseException:
                # _finish has already dropped the index. A mid-call interruption
                # leaves the foreground unknown even if a prior step succeeded.
                self._fail("INTERRUPTED")
                raise
            self._metrics.status = result[0]["status"]
            return result
        finally:
            if self._routes is not None and self._metrics.status not in ("review", "prepared", "sequenced"):
                self._routes.discard()
            self._gate.release()

    def _finish(self, verified, submit):
        out = dict(groups=[], conflicts=[], coverage_verified=False, delivered=False,
                   foreground_halted=self._halted)
        try:
            if self._error:
                return dict(out, status=self._error), None
            self._guard.check()
            if len(self._screens) != len(self._plans):
                return dict(out, status="INCOMPLETE"), None
            self._metrics.start("grouping", self._guard.last)
            check(type(verified) is frozenset, "HEADLINE_PROOFS")
            for identity in verified:
                self._guard.check()
                check(type(identity) is tuple and len(identity) == 4
                      and all(type(v) is str and v.strip() for v in identity), "HEADLINE_PROOFS")
            if submit is None:
                groups = self._index.finish(verified=verified, check_time=self._guard.check)
            else:
                groups, allowed = self._index.finish_transfer(
                    verified=verified, check_time=self._guard.check)
            if self._routes is not None:
                self._routes.prepare(groups)
            self._guard.check()
            self._metrics.end(self._guard.last)
            self._metrics.grouped(groups, None if submit is None else len(allowed))
            report = dict(out, status="review", **groups)
            if submit is None:
                return report, None
            return submit(report, allowed)
        except (_Expired, _InvalidClock) as exc:
            reason = self._stop(exc)
            return dict(out, status=reason, foreground_halted=self._halted), None
        finally:
            self._drop()
