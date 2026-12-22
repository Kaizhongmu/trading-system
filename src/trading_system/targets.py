"""One verified AX snapshot, many exact target requests. No UI or network access."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional

from .collection import ReadGroup, ReadRequest, plan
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


def locate(*, screen_ref: str, cards: Iterable[dict], targets: Iterable[dict],
           query: Optional[str] = None) -> MatchPlan:
    """Index each observed card once. Exact publisher and full title are mandatory.

    Caller verifies the snapshot, source labels and target references. A target
    reference identifies the resource, never a row number. A version must name
    a verified immutable revision. Missing or ambiguous applies to this screen
    only. Each match still needs fresh ReadQueue checks before opening.
    """
    check(_text(screen_ref) and (query is None or _text(query)), "AX_SNAPSHOT")
    check(not isinstance(cards, (str, bytes, dict)), "AX_CARDS")
    index, names, conflicts = {}, {}, set()
    for card in cards:
        _fields(card, {"publisher", "title", "target_ref"})
        name = (card["publisher"], card["title"])
        ref, version = card["target_ref"], card.get("version_ref")
        identity = (ref, version)
        if names.setdefault(identity, name) != name:
            conflicts.add(identity)
        # At most four keys per card. A collision holds a marker, not a
        # potentially unbounded list to re-scan for every matching request.
        for target_id in (None, ref):
            for revision in ((None, version) if version is not None else (None,)):
                key = (name, target_id, revision)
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
