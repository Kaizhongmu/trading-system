"""One live, uninterrupted results surface. No AX view claims or card access."""
from __future__ import annotations

from dataclasses import dataclass, fields, replace
from weakref import ref

from .collection import AXView
from .core import check


@dataclass(frozen=True, repr=False)
class ScreenHold:
    batch_ref: str
    origin: str
    state_ref: str
    mode_ref: str
    session_ref: str
    screen_ref: str
    continuous: bool


@dataclass(frozen=True, repr=False)
class HeldScreen:
    view: AXView
    cards: object
    hold: ScreenHold


def _shape(value, cls):
    if type(value) is not cls or type(vars(value)) is not dict:
        return False
    names = vars(value).keys()
    return all(type(k) is str for k in names) and names == {f.name for f in fields(cls)}


def _text(value):
    return type(value) is str and bool(value.strip())


def _valid(hold):
    return (_shape(hold, ScreenHold) and hold.continuous is True
            and all(_text(v) for k, v in vars(hold).items() if k != "continuous"))


class _Hold:
    """Single-use under the original review lock. The caller owns AX freshness and deadlines."""

    __slots__ = ("_expected", "_surface", "_seen", "_history", "_pending")

    def __init__(self, value, *, plan, batch_ref, history=None):
        from .headlines import ScreenPlan

        check(not hasattr(self, "_seen"), "HOLD_USED")
        self._seen = None
        check(_shape(plan, ScreenPlan) and all(map(_text, vars(plan).values()))
              and plan.channel == "apple_news" and _text(batch_ref), "HOLD_PLAN")
        check(_shape(value, HeldScreen) and _valid(value.hold), "HOLD_HEADER")
        self._expected = replace(value.hold)
        check((self._expected.batch_ref, self._expected.origin, self._expected.state_ref)
              == (batch_ref, plan.origin, plan.state_ref), "HOLD_SCOPE")
        self._surface = AXView(plan.window_ref, plan.tab_ref, True, plan.publisher, "results",
                               screen_ref=self.screen_ref, query=plan.query)
        check(self.matches(value.view), "HOLD_SURFACE")
        self._history, self._pending = history, []
        self._remember(value.hold, value.view)
        self._seen = (ref(value.hold),)

    def __getstate__(self):
        raise TypeError("LOCAL_SCREEN_HOLD")

    @property
    def screen_ref(self):
        return self._expected.screen_ref

    def matches(self, view):
        """Also usable after iteration, without consuming another observation."""
        if not _shape(view, AXView):
            return False
        observed = vars(view)
        return all(type(observed[k]) is type(v) and observed[k] == v for k, v in vars(self._surface).items())

    def _remember(self, hold, view):
        if self._history is not None:
            check(self._history.claim_hold(hold) is True, "HOLD_SCOPE")
            self._pending.append((hold, view))

    def intact(self):
        """Recheck the original objects through the last callback of this phase."""
        return all(_valid(hold) and hold == self._expected and (view is None or self.matches(view))
                   for hold, view in self._pending)

    def release(self):
        """Drop phase-local references without clearing any replay or ordering checks."""
        self._pending.clear()

    def _take(self, stage):
        # Leave the hold spent if any check fails, including a call out of order.
        seen, self._seen = self._seen, None
        check(seen is not None and len(seen) == stage, "HOLD_USED")
        return seen

    def _confirm(self, seen, hold, view=None):
        check(self.intact() and _valid(hold) and hold == self._expected
              and all(previous() is not hold for previous in seen), "HOLD_SCOPE")
        self._remember(hold, view)
        if len(seen) < 3:
            self._seen = (*seen, ref(hold))

    def approve(self, approved_hold):
        self._confirm(self._take(1), approved_hold)

    def before(self, value):
        seen = self._take(2)
        check(type(value) is tuple and len(value) == 2 and self.matches(value[0]), "HOLD_SURFACE")
        self._confirm(seen, value[1], value[0])
        return value[0]

    def observe(self, value):
        seen = self._take(3)
        check(_shape(value, HeldScreen) and self.matches(value.view), "HOLD_SURFACE")
        self._confirm(seen, value.hold, value.view)
        return value.view, value.cards
