"""One verified AX snapshot, many exact target requests. No UI or network access."""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Iterable, Optional

from .collection import AXView, ReadGroup, ReadQueue, ReadRequest, Ticket, plan
from .core import check


@dataclass(frozen=True)
class MatchPlan:
    groups: tuple[ReadGroup, ...]
    missing: tuple[str, ...]
    ambiguous: tuple[str, ...]


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _fields(row, required):
    optional = {"target_ref", "version_ref"}
    check(type(row) is dict and required <= row.keys() <= required | optional,
          "AX_METADATA_FIELDS")
    check(all(_text(v) or (v is None and k not in required) for k, v in row.items()),
          "AX_METADATA_VALUE")


def _card_fields(row):
    """Same shape-first checks as _fields, without building sets for every card."""
    check(type(row) is dict and (len(row) == 3 or len(row) == 4 and "version_ref" in row)
          and "publisher" in row and "title" in row and "target_ref" in row,
          "AX_METADATA_FIELDS")
    version = row.get("version_ref")
    check(_text(row["publisher"]) and _text(row["title"]) and _text(row["target_ref"])
          and (version is None or _text(version)), "AX_METADATA_VALUE")


def locate(*, screen_ref: str, cards: Iterable[dict], targets: Iterable[dict],
           query: Optional[str] = None, unique_revision: bool = False) -> MatchPlan:
    """Index each observed card once. Exact publisher and full title are mandatory.

    Caller verifies the snapshot, source labels and target references. A target
    reference identifies the resource, never a row number. A version must name
    a verified immutable revision. Missing or ambiguous applies to this screen
    only. Each match still needs fresh ReadQueue checks before opening.
    """
    # Generic callers may supply lazy, untrusted targets. Do not inspect
    # them until the entire card stream has passed its checks.
    return _locate(screen_ref=screen_ref, cards=cards, targets=targets, query=query,
                   unique_revision=unique_revision, selectors=None)


_ALL_SELECTORS = ((False, False), (False, True), (True, False), (True, True))


def _locate(*, screen_ref, cards, targets, query, unique_revision, selectors):
    """Only an already approved discovery group can narrow the lookup index."""
    check(_text(screen_ref) and (query is None or _text(query)), "AX_SNAPSHOT")
    check(not isinstance(cards, (str, bytes, dict)), "AX_CARDS")
    check(type(unique_revision) is bool, "REVISION_POLICY")
    index, names, conflicts = {}, {}, set()
    first_versions = {}
    for card in cards:
        _card_fields(card)
        name = (card["publisher"], card["title"])
        ref, version = card["target_ref"], card.get("version_ref")
        identity = (ref, version)
        if names.setdefault(identity, name) != name:
            conflicts.add(identity)
        # A newly reviewed lead is transferable only while its revision is
        # unique. Direct, independently specified edition lookups stay exact.
        if unique_revision:
            first = first_versions.setdefault(ref, version)
            if first != version:
                conflicts.update(((ref, first), identity))
        # Only lookup keys can be skipped. An unrequested name can still
        # invalidate a match, including one observed later in the scan.
        patterns = _ALL_SELECTORS if selectors is None else selectors.get(name, ())
        for exact_target, exact_version in patterns:
            if exact_version and version is None:
                continue
            key = (name, ref if exact_target else None, version if exact_version else None)
            if index.setdefault(key, identity) != identity:
                index[key] = None

    seen, hits, missing, ambiguous = set(), [], [], []
    for target in targets:
        _fields(target, {"publisher", "title", "origin", "state_ref"})
        origin = target["origin"]
        check(origin not in seen, "DUPLICATE_ORIGIN")
        seen.add(origin)
        name = (target["publisher"], target["title"])
        key = (name, target.get("target_ref"), target.get("version_ref"))
        if key not in index:
            missing.append(origin)
            continue
        match = index[key]
        if match is None or match in conflicts:
            ambiguous.append(origin)
            continue
        ref, version = match
        hits.append(ReadRequest(origin=origin, publisher=name[0], title=name[1],
                                channel="apple_news", target_ref=ref, version_ref=version,
                                state_ref=target["state_ref"], screen_ref=screen_ref,
                                query=query))
    check(seen, "AX_TARGETS")
    return MatchPlan(plan(hits), tuple(missing), tuple(ambiguous))


def _match_visible(request: ReadRequest, cards: Iterable[dict], *,
                   unique_revision=False) -> Optional[tuple[str, Optional[str]]]:
    """Single known resource on a fresh surface. Still validate the entire scan.

    Only revisions of this resource can collide. Keep other names by revision
    even before the first hit. A conflicting name under a different revision
    does not invalidate a direct lookup. A lead handoff also rejects mixed
    revisions. None is itself a possible observed revision.
    """
    mixed = False
    matches, other_names = set(), set()
    for card in cards:
        _card_fields(card)
        if card["target_ref"] != request.target_ref:
            continue
        version = card.get("version_ref")
        if request.version_ref is not None and version != request.version_ref:
            mixed = True
            continue
        if card["publisher"] == request.publisher and card["title"] == request.title:
            matches.add(version)
        else:
            other_names.add(version)
    if len(matches) != 1 or (mixed and unique_revision):
        return None
    version = matches.pop()
    return None if version in other_names else (request.target_ref, version)


def _results_surface(view, *, window, tab, publisher, query, screen):
    return (isinstance(view, AXView) and view.surface == "results" and view.window_ref == window
            and view.frontmost is True and view.query_focused is False and view.screen_ref == screen
            and view.publisher == publisher and view.query == query
            and view.tab_ref == tab and view.opened_from is None
            and view.target_ref is None and view.title is None and view.version_ref is None)


def _on_results(queue: ReadQueue, ticket: Ticket, view: AXView) -> bool:
    r = ticket.group.request
    return _results_surface(view, window=queue._window, tab=ticket.tab_ref,
                            publisher=r.publisher, query=r.query, screen=r.screen_ref)


def _observation_pair(value):
    # Do not implicitly advance an arbitrary iterator while unpacking a provider.
    check(type(value) is tuple and len(value) == 2 and type(value[0]) is AXView,
          "AX_OBSERVATION")
    return value


def _observed_card(queue: ReadQueue, ticket: Ticket, observe) -> Optional[AXView]:
    """Resolve one uniquely identified target on a newly observed complete surface."""
    view, cards = _observation_pair(observe())
    r = ticket.group.request
    # Claim the supplied results before touching the stream. The derived
    # card below is a different object and cannot detect a replay on its own.
    if not queue._views.claim(view) or not _on_results(queue, ticket, view):
        return None
    match = _match_visible(r, queue._visible_cards(ticket, view, cards),
                           unique_revision=queue._unique_revision)
    if match is None:
        return None
    ref, version = match
    return replace(view, surface="card", title=r.title, target_ref=ref, version_ref=version)


def confirm_visible(queue: ReadQueue, ticket: Ticket, *, observe) -> Optional[Ticket]:
    """Confirm the first or direct card with the same full scan as a recheck."""
    check(type(queue) is ReadQueue and isinstance(ticket, Ticket)
          and ticket.stage == "card" and callable(observe), "AX_OBSERVER")
    if not queue.ready(ticket):
        return None
    try:
        view = _observed_card(queue, ticket, observe)
    except Exception:
        view = None
    return queue.confirm(ticket, view)


def recheck_visible(queue: ReadQueue, ticket: Ticket, *, observe) -> Optional[Ticket]:
    """Reinspect one current AX results surface without resubmitting a search.

    Call only when can_recheck(ticket) holds. observe() must capture a fresh
    (AXView, cards) from the selected source tab, with surface="results".
    Never accept a stale index or an article body in lieu of a results view.
    Identity, deadline and revision checks are shared with normal confirmation.
    """
    check(type(queue) is ReadQueue and callable(observe), "AX_OBSERVER")
    return queue.recheck(ticket, observe=lambda: _observed_card(queue, ticket, observe))
