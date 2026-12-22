"""Passive diagnostics for one in-process review. No I/O, timers or evidence."""
from __future__ import annotations

from .collection import _number


class _ReviewTiming:
    """Update under the packet lock, using only the caller's existing clock samples.

    At most one phase is active. Settled phases retain counts and elapsed seconds,
    never source names, screen handles, observations, positions or absolute times.
    """
    def __init__(self, screens):
        self.counts = dict(
            planned_screens=screens, attempted_screens=0, complete_screens=0, cards_fetched=0,
            grouped_positions=None, conflict_positions=None, review_groups=None,
            transferable_groups=None, selected_groups=None, approved_groups=None,
            new_requests=None, new_cards=None, bound=None, missing=None, ambiguous=None, held=None,
        )
        self.status = "collecting"
        self._active = None
        self._stages = {}

    def start(self, name, sample):
        self._active = name, sample

    def end(self, sample, *, interrupted=False):
        if self._active is None:
            return
        name, start = self._active
        self._active = None
        self._record(name, None if sample is None else sample - start, interrupted)

    def _record(self, name, seconds, interrupted):
        row = self._stages.get(name)
        if row is None:
            row = self._stages[name] = dict(entered=0, measured=0, interrupted=0,
                                           unmeasured=0, sum_seconds=None)
        row["entered"] += 1
        row["interrupted"] += int(interrupted)
        if not _number(seconds) or seconds < 0:
            row["unmeasured"] += 1
            return
        row["measured"] += 1
        row["sum_seconds"] = (row["sum_seconds"] or 0) + seconds

    def grouped(self, report, transferable):
        self.counts.update(grouped_positions=sum(map(len, report["groups"])),
                           conflict_positions=len(report["conflicts"]),
                           review_groups=len(report["groups"]),
                           transferable_groups=transferable)

    def discovery(self, report):
        # This count snapshot precedes queue construction. Never add the
        # checkpoint's scan, binding or overlapping prior elapsed time.
        self.counts.update(bound=report["bound"], missing=report["missing"],
                           ambiguous=report["ambiguous"], held=report["held"])

    def summary(self, halted):
        stages = {k: v.copy() for k, v in self._stages.items()}
        measured = {k: v["sum_seconds"] for k, v in stages.items() if v["measured"]}
        longest = max(measured.values(), default=0)
        return dict(status=self.status, foreground_halted=halted, counts=self.counts.copy(),
                    stages=stages, largest_measured=[key for key, value in measured.items()
                                                       if value == longest and value > 0],
                    coverage_verified=False, delivered=False)
