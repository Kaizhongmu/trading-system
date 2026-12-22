"""Review visible metadata before a headline is known. No GUI, I/O or read authority."""
from __future__ import annotations

from dataclasses import dataclass
from time import monotonic

from .card_index import _CardIndex
from .collection import AXView, _number
from .core import check
from .discovery import _Expired, _Guard, _InvalidClock, _surface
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
                 source_seconds, batch_seconds, retries, clock=monotonic):
        self._plans = _review_plan(plans, approved, source_started)
        self._options = dict(batch_started=batch_started, batch_seconds=batch_seconds,
                             source_seconds=source_seconds, retries=retries,
                             ax_window_ref=plans[0].window_ref, ax_tab_ref=plans[0].tab_ref)
        self._guard = _Guard(clock, min(source_started.values()), self._options)
        now = self._guard()
        check(all(batch_started <= start <= now for start in source_started.values()),
              "SOURCE_START")
        self._index = _CardIndex()
        self._screens = set()
        self._previous = None
        self._error = None
        self._halted = False
        self._busy = False
        self._closed = False

    def _drop(self):
        self._index = self._previous = self._guard = None
        self._screens.clear()
        self._plans = ()
        self._options.clear()

    def _fail(self, reason):
        self._error = reason
        if reason in ("INVALID_CLOCK", "INTERRUPTED"):
            self._halted = True
        self._drop()
        return reason

    def _stop(self, cause):
        self._halted = self._guard.foreground_failed(cause)
        if isinstance(cause, _InvalidClock):
            return self._fail("INVALID_CLOCK")
        try:
            now = self._guard()
        except _InvalidClock:
            return self._fail("INVALID_CLOCK")
        if now >= self._guard.batch_end:
            return self._fail("BATCH_TIMEOUT")
        if now >= self._guard.source_end:
            return self._fail("SOURCE_TIMEOUT")
        return self._fail("AX_MISMATCH")

    def scan(self, position, *, search_view, observe):
        """One original screen position. Never returns a partial shortlist."""
        check(not self._busy and not self._closed and not self._error, "HEADLINE_INACTIVE")
        if not (type(position) is int and position == len(self._screens) < len(self._plans)
                and callable(observe)):
            self._fail("HEADLINE_ORDER")
            raise ValueError("HEADLINE_ORDER")
        plan = self._plans[position]
        self._busy = True
        try:
            # The operator has already supplied this observation. Validate
            # it even at cutoff, before asking for any new observation.
            check(_valid_before(search_view, plan, self._options, self._previous), "AX_SEARCH")
            self._guard.check()
            view, cards = _observation_pair(observe())
            check(_surface(view, plan, self._options, search=False)
                  and view.screen_ref not in self._screens, "AX_SURFACE")
            self._guard.check()
            for i, card in enumerate(self._guard.stream(cards, ())):
                self._index.add(position, i, plan.scope, card)
            self._guard.check()
            self._screens.add(view.screen_ref)
            self._previous = (plan.scope, view)
            return "scanned"
        except Exception as exc:
            return self._stop(exc)
        except BaseException:
            self._fail("INTERRUPTED")
            raise
        finally:
            self._busy = False

    def finish(self, *, verified=frozenset()):
        """Return only local review positions. Discard metadata even on failure.

        verified contains separately established immutable revision identities
        (publisher, full title, target reference, revision). Defaults to none.
        """
        check(not self._busy and not self._closed, "HEADLINE_INACTIVE")
        self._closed = True
        out = dict(groups=[], conflicts=[], coverage_verified=False, delivered=False,
                   foreground_halted=self._halted)
        try:
            if self._error:
                return dict(out, status=self._error)
            self._guard.check()
            if len(self._screens) != len(self._plans):
                return dict(out, status="INCOMPLETE")
            check(type(verified) is frozenset, "HEADLINE_PROOFS")
            for identity in verified:
                self._guard.check()
                check(type(identity) is tuple and len(identity) == 4
                      and all(type(v) is str and v.strip() for v in identity), "HEADLINE_PROOFS")
            groups = self._index.finish(verified=verified, check_time=self._guard.check)
            self._guard.check()
            return dict(out, status="review", **groups)
        except (_Expired, _InvalidClock) as exc:
            reason = self._stop(exc)
            return dict(out, status=reason, foreground_halted=self._halted)
        finally:
            self._drop()
