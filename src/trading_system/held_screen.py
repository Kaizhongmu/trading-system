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


def _expected(value):
    """Compile trusted scalar fields once for this one continuous surface."""
    data = vars(value)
    return frozenset(data), tuple((name, type(v), v) for name, v in data.items())


def _same(value, cls, expected):
    """Re-read the entire live header. No observation or prior verdict is reused."""
    if type(value) is not cls:
        return False
    current = vars(value)
    names, checks = expected
    if type(current) is not dict or len(current) != len(names):
        return False
    for key in current:
        if type(key) is not str or key not in names:
            return False
    for name, kind, original in checks:
        actual = current[name]
        if type(actual) is not kind or actual != original:
            return False
    return True


class _Hold:
    """Single-use under the original review lock. The caller owns AX freshness and deadlines."""

    __slots__ = ("_expected", "_surface", "_seen", "_history", "_pending", "_screen")

    def __init__(self, value, *, plan, batch_ref, history=None):
        from .headlines import ScreenPlan

        check(not hasattr(self, "_seen"), "HOLD_USED")
        self._seen = None
        check(_shape(plan, ScreenPlan) and all(map(_text, vars(plan).values()))
              and plan.channel == "apple_news" and _text(batch_ref), "HOLD_PLAN")
        check(_shape(value, HeldScreen) and _valid(value.hold), "HOLD_HEADER")
        initial = replace(value.hold)
        check((initial.batch_ref, initial.origin, initial.state_ref)
              == (batch_ref, plan.origin, plan.state_ref), "HOLD_SCOPE")
        self._screen = initial.screen_ref
        self._expected = _expected(initial)
        self._surface = _expected(AXView(plan.window_ref, plan.tab_ref, True, plan.publisher, "results",
                                         screen_ref=self.screen_ref, query=plan.query))
        check(self.matches(value.view), "HOLD_SURFACE")
        self._history, self._pending = history, []
        self._remember(value.hold, value.view)
        self._seen = (ref(value.hold),)

    def __getstate__(self):
        raise TypeError("LOCAL_SCREEN_HOLD")

    @property
    def screen_ref(self):
        return self._screen

    def matches(self, view):
        """Also usable after iteration, without consuming another observation."""
        return _same(view, AXView, self._surface)

    def _remember(self, hold, view):
        if self._history is not None:
            check(self._history.claim_hold(hold) is True, "HOLD_SCOPE")
            self._pending.append((hold, view))

    def intact(self):
        """Recheck the original objects through the last callback of this phase."""
        for hold, view in self._pending:
            if not _same(hold, ScreenHold, self._expected):
                return False
            if view is not None and not self.matches(view):
                return False
        return True

    def release(self):
        """Drop phase-local references without clearing any replay or ordering checks."""
        self._pending.clear()

    def _take(self, stage):
        # Leave the hold spent if any check fails, including a call out of order.
        seen, self._seen = self._seen, None
        check(seen is not None and len(seen) == stage, "HOLD_USED")
        return seen

    def _confirm(self, seen, hold, view=None):
        check(self.intact() and _same(hold, ScreenHold, self._expected)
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
