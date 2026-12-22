"""Process-local headline triage. Only original positions leave the index."""
from __future__ import annotations

from .core import check
from .targets import _fields


class _CardIndex:
    """One batch, in observation order. The caller checks each screen and clock."""

    def __init__(self):
        self._names = {}
        self._positions = []

    def add(self, screen_number, card_number, scope, row):
        check(type(scope) is tuple and len(scope) == 3
              and all(type(x) is str and x.strip() for x in scope), "CARD_SCOPE")
        position = (screen_number, card_number)
        check(all(type(n) is int and n >= 0 for n in position), "CARD_POSITION")
        _fields(row, {"publisher", "title", "target_ref"})
        identity = (row["target_ref"], row.get("version_ref"))
        name = (row["publisher"], row["title"])

        # An unrelated publisher can expose a collision, but its positions
        # must never enter the shortlist. None is a permanent conflict.
        if self._names.setdefault(identity, name) != name:
            self._names[identity] = None
        if name[0] == scope[0]:
            self._positions.append((position, scope, identity))

    def finish(self, *, verified, check_time):
        """Apply late conflicts before grouping. Proof is independent of the scan."""
        check(type(verified) is frozenset, "CARD_PROOFS")
        groups, conflicts = {}, []
        for position, scope, identity in self._positions:
            check_time()
            name = self._names[identity]
            if name is None:
                conflicts.append(position)
                continue
            # All occurrences of this identity have the same name. Only
            # independently verified immutable revisions can span screens.
            shared = identity[1] is not None and name + identity in verified
            key = (scope, identity, None if shared else position[0])
            groups.setdefault(key, []).append(position)
        result = dict(groups=list(groups.values()), conflicts=conflicts)
        check_time()
        return result
