"""Process-local headline triage. Only original positions leave the private review."""
from __future__ import annotations

from .core import check
from .targets import _card_fields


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
        _card_fields(row)
        identity = (row["target_ref"], row.get("version_ref"))
        name = (row["publisher"], row["title"])

        # An unrelated publisher can expose a collision, but its positions
        # must never enter the shortlist. None is a permanent conflict.
        if self._names.setdefault(identity, name) != name:
            self._names[identity] = None
        if name[0] == scope[0]:
            self._positions.append((position, scope, identity))

    def _group(self, verified, check_time, *, transfer):
        """Apply late conflicts once. Private candidates share the full position lists."""
        check(type(verified) is frozenset, "CARD_PROOFS")
        unique = {}
        if transfer:
            # Every observed edition counts, even outside the approved scope.
            # Any second edition or an unknown revision prevents handoff.
            for ref, revision in self._names:
                check_time()
                unique[ref] = None if ref in unique else revision

        groups, conflicts, candidates = {}, [], []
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
            group = groups.get(key)
            if group is None:
                group = groups[key] = []
                if transfer and shared and unique[identity[0]] is not None:
                    candidates.append((group, name + identity + scope[1:]))
            group.append(position)
        result = dict(groups=list(groups.values()), conflicts=conflicts)
        check_time()
        return result, candidates

    def finish(self, *, verified, check_time):
        """Return only the original positions for a review without a transfer."""
        return self._group(verified, check_time, transfer=False)[0]

    def finish_transfer(self, *, verified, check_time):
        """Freeze complete groups only after the last occurrence. Keep bindings private."""
        report, candidates = self._group(verified, check_time, transfer=True)
        allowed = {}
        for positions, binding in candidates:
            check_time()
            allowed[tuple(positions)] = binding
        check_time()
        return report, allowed

    def eligible(self, *, groups, verified, check_time):
        """Check detached groups against a full reconstruction, never just a first card."""
        _, allowed = self.finish_transfer(verified=verified, check_time=check_time)
        requested = set()
        for group in groups:
            check_time()
            requested.add(tuple(group))
        result = {}
        for key, binding in allowed.items():
            check_time()
            if key in requested:
                result[key] = binding
        check_time()
        return result
