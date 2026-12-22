"""Coordinator-only locations of incomplete fields. No content, dispatch or retry authority."""
from __future__ import annotations

from dataclasses import dataclass

from .core import check


_STAGE = {
    "NO_ORIGINAL": "original",
    "ORIGINAL_MISMATCH": "original",
    "NO_ANSWER": "processing",
    "INVALID_FIELD": "processing",
    "AWAITING_REVIEW": "review",
    "INVALID_REVIEW": "review",
    "REVIEW_MISMATCH": "conflict",
    "REVIEW_CLOCK": "conflict",
}


@dataclass(frozen=True, repr=False)
class OpenItem:
    """Every field applies to every listed editorial row. The stage indicates where to check."""

    positions: tuple[int, ...]
    fields: tuple[str, ...]
    reason: str
    stage: str


def _open_items(rows, tasks, outputs):
    """Use the actual gaps, including originals withheld before any field task existed."""
    check(len(rows) == len(outputs), "EDITORIAL_PARTITION")
    planned = {(task.field, task.positions) for task in tasks}
    affected = {}
    for i, (row, result) in enumerate(zip(rows, outputs)):
        gaps, values = result["gaps"], result["values"]
        check(gaps.keys().isdisjoint(values) and gaps.keys() | values.keys() == set(row.fields),
              "EDITORIAL_PARTITION")
        scope = row.source.key, row.method_ref, row.permission_ref, row.title_exemption_ref
        for field in row.fields:
            if field in gaps:
                reason = gaps[field]
                check(type(reason) is str and reason in _STAGE, "EDITORIAL_GAP")
                affected.setdefault((scope, reason, field), []).append(i)

    # Merge fields only when their complete sets of recipients coincide.
    # A missing original may affect both narrower and wider requests.
    grouped = {}
    for (scope, reason, field), indices in affected.items():
        positions = tuple(indices)
        check(_STAGE[reason] == "original" or (field, positions) in planned, "EDITORIAL_GAP_SCOPE")
        grouped.setdefault((scope, reason, positions), []).append(field)
    return tuple(OpenItem(positions, tuple(fields), reason, _STAGE[reason])
                 for (_, reason, positions), fields in grouped.items())
