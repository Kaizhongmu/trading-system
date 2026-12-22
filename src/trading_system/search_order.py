"""Optional pre-plan positions for one publisher. No reading, approval or dispatch."""
from __future__ import annotations

from .core import check
from .triage import Target


def suggest(targets, *, approved=(), screen_intents=None, draft=False, untouched=False,
            equal_priority=False, ready=False, same_window=False, no_dependencies=False,
            order_free=False, no_urgency=False) -> tuple[int, ...]:
    """Return every original position once. Preserve order unless the entire set qualifies.

    The coordinator independently verifies permission, one batch and availability
    window, and each declaration for the complete draft before any results or
    tickets exist. A screen intent is an origin's planned search surface, never
    an observed screen reference. These positions grant no authority to open,
    skip a query, change a frozen plan or alter a queue.
    """
    check(type(targets) in (list, tuple) and all(type(t) is Target for t in targets),
          "EXPECTED_ORDERED_INTENTS")
    original = tuple(range(len(targets)))
    origins = {t.origin for t in targets}
    check(len(origins) == len(targets), "DUPLICATE_TARGET")
    conditions = (draft, untouched, equal_priority, ready, same_window, no_dependencies,
                  order_free, no_urgency)
    if (not all(flag is True for flag in conditions)
            or type(screen_intents) is not dict or screen_intents.keys() != origins
            or type(approved) not in (tuple, list, set, frozenset)
            or not all(type(item) is Target for item in approved)):
        return original
    allowed = frozenset(approved)
    groups, pinned = {}, {}
    for position, target in enumerate(targets):
        intent = screen_intents[target.origin]
        if (target not in allowed or target.publisher != targets[0].publisher
                or target.channel != "apple_news" or target.fallback_for is not None
                or target.screen_ref is not None or not target.query
                or type(intent) is not str or not intent.strip()):
            return original
        # Later grouping of a known immutable revision can span screens.
        # Reordering its origins could change the receipt owner.
        if target.target_ref is not None and target.version_ref is not None:
            identity = (target.target_ref, target.version_ref)
            if pinned.setdefault(identity, intent) != intent:
                return original
        key = target.query, intent, target.state_ref
        groups.setdefault(key, []).append(position)
    return tuple(position for group in groups.values() for position in group)
