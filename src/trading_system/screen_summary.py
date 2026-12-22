"""Position-only review of a draft. No clock, foreground operation or work ticket."""
from __future__ import annotations

from .ax_inventory import _fields
from .core import check
from .headlines import ScreenPlan
from .publisher_review import _blocks
from .screen_plan import ScreenRequest, _compile, _text


class ScreenPermissionError(ValueError):
    """The first original request without an identical permission at that position."""

    def __init__(self, position):
        super().__init__("SCREEN_PERMISSION")
        self.position = position


def _requests(rows):
    check((type(rows) is list or type(rows) is tuple) and rows, "SCREEN_REQUESTS")
    result = []
    for row in rows:
        # Snapshot native fields before comparing permissions. This draft can
        # include scrolls, unlike a self-contained static AX screen.
        try:
            data = _fields(row, ScreenRequest)
            plan = _fields(data["plan"], ScreenPlan)
        except ValueError:
            raise ValueError("SCREEN_REQUEST") from None
        check(all(map(_text, plan.values())) and _text(data["batch_ref"])
              and _text(data["action"])
              and all(v is None or _text(v) for v in (data["shared_ref"], data["after"])),
              "SCREEN_REQUEST")
        data["plan"] = ScreenPlan(**plan)
        result.append(ScreenRequest(**data))
    return tuple(result)


def _sources(plans, independent, unstarted):
    if not (independent and unstarted):
        return ()
    try:
        return _blocks(plans)
    except ValueError as exc:
        if exc.args != ("NONCONTIGUOUS_SOURCE",):
            raise
        return ()


def screen_summary(requests, *, approved, batch_ref, draft, untouched, no_retries,
                   independent=False, unstarted=False):
    """Describe the original order without asserting permission or starting a batch."""
    check(type(independent) is bool and type(unstarted) is bool, "INDEPENDENT_SOURCES")
    check(requests is not approved, "SCREEN_PERMISSION")
    rows, allowed = _requests(requests), _requests(approved)
    try:
        plans, _, groups, actions = _compile(
            rows, approved=allowed, batch_ref=batch_ref, draft=draft, untouched=untouched,
            no_retries=no_retries)
    except ValueError as exc:
        # A surplus permission has no corresponding request number.
        if exc.args == ("SCREEN_PERMISSION",):
            for i, row in enumerate(rows):
                if i >= len(allowed) or row != allowed[i]:
                    raise ScreenPermissionError(i) from None
        raise

    sources = _sources(plans, independent, unstarted)
    origins = {row.plan.origin: i for i, row in enumerate(rows)}
    steps = []
    for i, group in enumerate(groups):
        after = rows[group[0]].after
        # The compiler proved adjacency. The predecessor may be a different
        # applicant from the representative of the previous shared screen.
        steps.append(dict(screen=i, requests=group, action=actions[i],
                          prior_screen=i - 1 if after is not None else None,
                          after=origins[after] if after is not None else None))
    return dict(status="publisher_plan" if sources else "joint_required",
                requests=len(rows), screens=len(plans),
                publishers=len({p.publisher for p in plans}), sources=sources, steps=tuple(steps),
                authorized=False, coverage_verified=False, delivered=False)
