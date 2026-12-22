"""Position-only routing for one already approved physical review."""
from __future__ import annotations

from .core import check


class _ScreenResults:
    """Each application sees only its own card numbers. Keep aliases immutable."""

    def __init__(self, positions):
        self.requests = positions
        # The compiler preserves the full original order and only joins neighbours.
        self._screens = tuple(i for i, row in enumerate(positions) for _ in row)
        self._results = ()

    def prepare(self, report):
        # Split only private position lists. Never clone a ReviewGroup, approval,
        # claim, screen handle, source or ticket. Run before the last clock check.
        groups = [[] for _ in self.requests]
        conflicts = [[] for _ in self.requests]
        for group in report["groups"]:
            by_screen = {}
            for screen, card in group:
                by_screen.setdefault(screen, []).append(card)
            for screen, numbers in by_screen.items():
                groups[screen].append(tuple(numbers))
        for screen, card in report["conflicts"]:
            conflicts[screen].append(card)
        self._results = tuple((tuple(g), tuple(c)) for g, c in zip(groups, conflicts))

    def discard(self):
        self._results = ()

    def read(self, position, status):
        check(type(position) is int and 0 <= position < len(self._screens), "REVIEW_REQUEST")
        if self._results:
            # A prepared reading sheet still grants no approval to an applicant.
            groups, conflicts = self._results[self._screens[position]]
            status = "review"
        else:
            groups = conflicts = ()
        return dict(status=status, groups=groups, conflicts=conflicts,
                    coverage_verified=False, delivered=False)
