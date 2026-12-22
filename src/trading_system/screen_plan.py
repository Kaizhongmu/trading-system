"""Compile a jointly approved, untouched draft before any physical observation."""
from __future__ import annotations

from dataclasses import dataclass, fields, replace
from typing import Optional

from .core import check
from .headlines import ScreenPlan


def _text(value):
    return type(value) is str and bool(value.strip())


@dataclass(frozen=True, repr=False)
class ScreenRequest:
    """One logical request. shared_ref denotes intent, never an observed screen."""

    plan: ScreenPlan
    batch_ref: str
    action: str
    shared_ref: Optional[str] = None
    after: Optional[str] = None

    def __post_init__(self):
        check(type(self.plan) is ScreenPlan and _text(self.batch_ref)
              and _text(self.action) and self.action in ("search", "scroll", "rescan"),
              "SCREEN_REQUEST")
        check(self.shared_ref is None or (self.action == "search" and _text(self.shared_ref)),
              "SCREEN_SHARED_REF")
        check(_text(self.after) if self.action == "scroll" else self.after is None,
              "SCREEN_AFTER")


_REQUEST_FIELDS = frozenset(f.name for f in fields(ScreenRequest))
_PLAN_FIELDS = frozenset(f.name for f in fields(ScreenPlan))


def _snapshot(rows):
    check(type(rows) in (list, tuple) and rows, "SCREEN_REQUESTS")
    result = []
    for row in rows:
        check(type(row) is ScreenRequest and vars(row).keys() == _REQUEST_FIELDS
              and type(row.plan) is ScreenPlan and vars(row.plan).keys() == _PLAN_FIELDS
              and type(row.plan.channel) is str, "SCREEN_REQUEST")
        # Revalidate both layers before comparing permissions and keep immutable copies.
        result.append(replace(row, plan=replace(row.plan)))
    return tuple(result)


def _compile(requests, *, approved, batch_ref, draft, untouched, no_retries):
    """Keep the first authorized plan per observation and every original position.

    The operator verifies the independent provenance of the approval and the
    declarations. No sharing is inferred from matching text or past results.
    """
    check(_text(batch_ref) and draft is True and untouched is True and no_retries is True,
          "SCREEN_DRAFT")
    check(requests is not approved, "SCREEN_PERMISSION")
    rows, allowed = _snapshot(requests), _snapshot(approved)
    check(rows == allowed, "SCREEN_PERMISSION")
    first = rows[0].plan
    plans, permissions, positions, actions = [], [], [], []
    origins, shared = {}, {}
    for i, row in enumerate(rows):
        plan, ref = row.plan, row.shared_ref
        check(row.batch_ref == batch_ref, "SCREEN_BATCH")
        check(plan.origin not in origins, "SCREEN_ORIGIN")
        check((plan.window_ref, plan.tab_ref) == (first.window_ref, first.tab_ref),
              "HEADLINE_LANE")
        if row.action == "scroll":
            check(plans and origins.get(row.after) == len(plans) - 1
                  and plan.scope == plans[-1].scope, "SCREEN_PREDECESSOR")
        if ref is not None and ref in shared:
            check(shared[ref] == len(plans) - 1 and plan.scope == plans[-1].scope,
                  "SCREEN_SHARED_REF")
            positions[-1].append(i)
        else:
            if ref is not None:
                shared[ref] = len(plans)
            plans.append(plan)
            permissions.append(allowed[i].plan)
            positions.append([i])
            actions.append(row.action)
        origins[plan.origin] = len(plans) - 1
    return tuple(plans), tuple(permissions), tuple(map(tuple, positions)), tuple(actions)
