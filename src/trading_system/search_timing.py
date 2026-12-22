"""Anonymous local diagnostics for completed foreground queue attempts."""
from math import fsum, isfinite
from statistics import median

from .collection import AXTiming, ReadQueue
from .core import check


_ROUTES = ("query", "direct", "recheck", "initial_recheck")
_STATUSES = ("read", "retry", "gap")
_STAGES = ("query", "preparation", "card", "detail", "total")


def _stage(rows, stage):
    elapsed = (getattr(row, stage + "_seconds") for row in rows)
    samples = [value for value in elapsed if value is not None]
    check(all(type(v) in (int, float) and isfinite(v) and v >= 0 for v in samples),
          "AX_TIMING_SECONDS")
    return dict(measured=len(samples), not_entered=len(rows) - len(samples),
                median_seconds=median(samples) if samples else None,
                sum_seconds=fsum(samples) if samples else None)


def timing_summary(queue: ReadQueue) -> dict:
    """Read passive snapshots only. Durations exclude time between tickets.

    A retry request counts when queued. Its second attempt counts only when
    finished. Skipped foreground groups, including expired retries, have no
    measured attempt. Reconcile task coverage and wall time independently.
    """
    check(type(queue) is ReadQueue, "READ_QUEUE")
    timings = queue.ax_timings()
    buckets = {}
    for row in timings:
        check(type(row) is AXTiming and row.route in _ROUTES and row.status in _STATUSES
              and row.attempt in (1, 2) and type(row.timed_out) is bool, "AX_TIMING")
        buckets.setdefault((row.route, row.status), []).append(row)

    # Fixed labels and order, independent of the sequence of local attempts.
    groups = []
    for route in _ROUTES:
        for status in _STATUSES:
            rows = buckets.get((route, status))
            if rows:
                groups.append(dict(
                    route=route, status=status, attempts=len(rows),
                    retries_executed=sum(row.attempt == 2 for row in rows),
                    timeouts=sum(row.timed_out for row in rows),
                    stages={stage: _stage(rows, stage) for stage in _STAGES},
                ))
    return dict(
        attempts=len(timings),
        retries_requested=sum(group["attempts"] for group in groups if group["status"] == "retry"),
        retries_executed=sum(group["retries_executed"] for group in groups),
        timeouts=sum(group["timeouts"] for group in groups),
        skipped=sum(entry.ticket.stage == "skipped" and entry.ticket.group.request.ax
                    for entry in queue.history),
        groups=groups,
    )
