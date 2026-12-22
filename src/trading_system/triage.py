"""Reconcile planned requests and actual work. No registration or coverage claims."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Optional

from .collection import ReadQueue, ReadRequest
from .core import check


@dataclass(frozen=True)
class Target:
    """Independent pre-search intent. An exact headline may still be ambiguous."""

    origin: str
    publisher: str
    channel: str
    state_ref: str
    target_ref: Optional[str] = None
    title: Optional[str] = None
    version_ref: Optional[str] = None
    fallback_for: Optional[str] = None
    query: Optional[str] = None
    screen_ref: Optional[str] = None

    def __post_init__(self):
        required = (self.origin, self.publisher, self.channel, self.state_ref)
        optional = (self.target_ref, self.title, self.version_ref, self.fallback_for,
                    self.query, self.screen_ref)
        check(all(isinstance(x, str) and x.strip() for x in required)
              and all(x is None or (isinstance(x, str) and x.strip()) for x in optional),
              "TARGET_FIELDS")
        check(self.title if self.channel == "apple_news" else self.target_ref, "TARGET_ID")

    def request(self):
        """Materialize only a final, independently verified target binding."""
        check(self.target_ref is not None and
              (self.channel != "apple_news" or self.screen_ref is not None), "UNBOUND_TARGET")
        return ReadRequest(origin=self.origin, channel=self.channel, publisher=self.publisher,
                           state_ref=self.state_ref, target_ref=self.target_ref, title=self.title,
                           query=self.query, screen_ref=self.screen_ref, version_ref=self.version_ref)

    def verify(self, request: ReadRequest):
        # An unknown screen is an intent only. A null query means direct
        # navigation, never approval for an arbitrary search or a new frame.
        if request.ax:
            check(self.screen_ref is not None and self.screen_ref == request.screen_ref
                  and self.query == request.query, "UNBOUND_AX_REQUEST")
        # A blank in a final sheet is not permission to add a revision,
        # headline, query or screen. Even a stable key may omit a screen.
        expected = self.request()
        check(type(request) is ReadRequest and request == expected
              and request.key() == expected.key(), "REQUEST_CHANGED")


@dataclass(frozen=True)
class Finding:
    target: Target
    state: str
    leader: Optional[str] = None
    attempt: int = 0
    reason: Optional[str] = None
    record_ref: Optional[str] = None


def _planned(targets):
    expected = {}
    for target in targets:
        check(type(target) is Target and target.origin not in expected, "DUPLICATE_TARGET")
        expected[target.origin] = target
    check(expected, "NO_INDEPENDENT_PLAN")
    for task in expected.values():
        if task.fallback_for is None:
            continue
        original = expected.get(task.fallback_for)
        check(original and not original.fallback_for and original.publisher == task.publisher
              and original.channel != task.channel and original.state_ref == task.state_ref,
              "FALLBACK_SCOPE")
    return expected


def check_scope(targets, requests, *, approved):
    """Before dispatch use the independently approved exact intents, not the queue itself."""
    expected = _planned(targets)
    allowed = frozenset(approved)
    seen = set()
    requests = tuple(requests)
    for request in requests:
        check(type(request) is ReadRequest and request.origin in expected
              and request.origin not in seen, "UNPLANNED_REQUEST")
        task = expected[request.origin]
        check(task in allowed, "UNAPPROVED_REQUEST")
        task.verify(request)
        seen.add(request.origin)
    return requests


def reconcile(targets, queue: ReadQueue, *, approved, missing=(), ambiguous=()):
    """One local diagnostic per planned origin. Never infer coverage from a ticket.

    Supply final, disjoint screen misses/ambiguities only. A read still needs
    independent source and communicate checks before it is a registration.
    """
    expected = _planned(targets)
    allowed = frozenset(approved)
    check(type(queue) is ReadQueue, "QUEUE_REQUIRED")
    outcomes = queue.outcomes()
    check_scope(expected.values(), (item.request for item in outcomes.values()), approved=allowed)
    routes = {origin: expected[origin].fallback_for for origin in outcomes
              if expected[origin].fallback_for is not None}
    check(routes == queue.fallback_for, "FALLBACK_DISPATCH")
    no_hit = {}
    for state, origins in (("missing", missing), ("ambiguous", ambiguous)):
        for origin in origins:
            check(origin in expected and expected[origin] in allowed and origin not in no_hit
                  and origin not in outcomes, "CONFLICTING_MATCH")
            no_hit[origin] = state

    result = []
    for origin, task in expected.items():
        item = outcomes.get(origin)
        if task not in allowed:
            result.append(Finding(task, "not_approved"))
        elif origin in no_hit:
            result.append(Finding(task, no_hit[origin]))
        elif item is None:
            result.append(Finding(task, "not_dispatched"))
        else:
            check(item.origin == origin and item.request.origin == origin, "WRONG_ORIGIN")
            state = item.status
            if state == "read":
                check(item.attempt > 0 and item.record_ref and not item.reason, "READ_STATUS")
                state = "awaiting_registration"
            else:
                check(state in {"queued", "active", "retry", "gap"} and item.record_ref is None,
                      "UNKNOWN_STATUS")
            result.append(Finding(task, state, item.leader, item.attempt, item.reason, item.record_ref))
    return tuple(result)


def summarize(findings):
    """Share aggregate work counters only. Counts are neither articles nor events."""
    findings = tuple(findings)
    check(findings and len({f.target.origin for f in findings}) == len(findings), "ORIGINS")
    return {
        "by_request": dict(Counter(f.state for f in findings)),
        "fallback_requests": sum(f.target.fallback_for is not None for f in findings),
        "read_groups": len({f.leader for f in findings if f.state == "awaiting_registration"}),
        "coverage_verified": False,
        "delivered": False,
    }
