"""One manual foreground's observations across independent, sequential source reviews."""
from .collection import _ObservedViews
from .core import check


class _SourceViews:
    """Private to the outer coordinator. Do not expose source positions before settlement."""

    def __init__(self):
        self._shared = _ObservedViews()
        self._seen = {}
        self._positions = []

    def __getstate__(self):
        raise TypeError("PROCESS_LOCAL_VIEWS")

    def begin(self, i):
        check(type(i) is int and i == len(self._positions), "SOURCE_ORDER")
        rows = []
        views = self._shared._for_source(self._seen, rows)
        self._positions.append(rows)
        return views

    def occurrences(self, i):
        """Initial in-scope positions only, private to the final reconciliation."""
        check(type(i) is int and 0 <= i < len(self._positions), "SOURCE_POSITION")
        return tuple(self._positions[i])

    def withdrawn(self, i):
        """Every in-scope occurrence in physical observation order, including unselected rows."""
        check(type(i) is int and 0 <= i < len(self._positions), "SOURCE_POSITION")
        return tuple(pos for ref, pos in self._positions[i] if self._shared.disputed(ref))
