"""Exact cell positions in one verified statement. No amounts, files or I/O."""
from __future__ import annotations

from collections.abc import Mapping, Set
from dataclasses import dataclass
from datetime import date
from typing import Optional

from .core import check


def _day(value):
    check(type(value) is str and len(value) == 10, "CELL_DATE")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise ValueError("CELL_DATE") from None
    check(parsed.isoformat() == value, "CELL_DATE")
    return parsed


@dataclass(frozen=True, repr=False)
class CellKey:
    """Use the issuer's exact period and reporting scope, without normalization."""

    issuer_ref: str
    metric_ref: str
    table_ref: str
    row_ref: str
    column_ref: str
    period_start: Optional[str]
    period_end: str
    span: str
    currency: str
    unit: str
    basis_ref: str
    scope_ref: str

    def __post_init__(self):
        check(all(type(v) is str and v.strip() for v in (
            self.issuer_ref, self.metric_ref, self.table_ref, self.row_ref, self.column_ref,
            self.currency, self.unit, self.basis_ref, self.scope_ref)), "CELL_FIELDS")
        check(type(self.span) is str and self.span in ("quarter", "ytd", "annual", "point"),
              "CELL_SPAN")
        end = _day(self.period_end)
        if self.span == "point":
            check(self.period_start is None, "CELL_POINT")
        else:
            check(_day(self.period_start) <= end, "CELL_PERIOD")


def _observed(action, value, check_time, *, failure=None):
    """Check even at EOF or ordinary failure, never sample over a process interruption."""
    try:
        result = action(value)
    except Exception as exc:
        check_time()
        if failure and not (action is next and isinstance(exc, StopIteration)):
            raise ValueError(failure) from None
        raise
    check_time()
    return result


def _positions(requests, rows, *, check_time, require_rows=False):
    """Scan once, keeping every occurrence for each requested key in original order."""
    check(type(requests) in (tuple, list) and requests and callable(check_time), "CELL_REQUESTS")
    check_time()
    ordered = tuple(requests)
    matches = {}
    for key in ordered:
        check_time()
        check(type(key) is CellKey, "CELL_REQUEST")
        matches.setdefault(key, [])

    # Set-like sources and mapping keys can silently erase duplicate cells.
    check(not isinstance(rows, (str, bytes, bytearray, Mapping, Set)), "CELL_ROWS")
    check_time()
    try:
        stream = _observed(iter, rows, check_time)
    except TypeError:
        raise ValueError("CELL_ROWS") from None
    position = 0
    while True:
        check_time()
        try:
            key = _observed(next, stream, check_time)
        except StopIteration:
            break
        check(type(key) is CellKey, "CELL_ROW")
        if key in matches:
            matches[key].append(position)
        position += 1

    check(position or not require_rows, "EMPTY_STATEMENT")

    # Freeze each list only once even if many requests alias a long list.
    frozen = {}
    for key, hits in matches.items():
        check_time()
        frozen[key] = tuple(hits)
    result = []
    for key in ordered:
        check_time()
        result.append(frozen[key])
    output = tuple(result)
    check_time()
    return output
