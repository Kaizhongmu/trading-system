"""Non-negotiable evidence separation and point-in-time price identity."""
from __future__ import annotations

import re

from ..core import check, instant


# Inspect structured provenance, not headlines or free-form research statements.
_FLAGS = {
    "fixture",
    "is_fixture",
    "synthetic",
    "is_synthetic",
    "is_test",
    "test_only",
    "mock",
    "simulated",
    "is_mock",
    "test_data",
}
_SOURCES = {
    "mode",
    "environment",
    "source",
    "source_type",
    "source_ref",
    "verified_ref",
    "review_ref",
    "origin",
    "provenance",
    "data_kind",
    "data_source",
    "evidence_type",
    "dataset_type",
    "source_kind",
    "data_mode",
    "provider",
}
_SYNTHETIC = re.compile(
    r"(?:^|[^a-z0-9])(?:fixtures?|synthetic|mock|simulated|test(?:ing)?)(?:$|[^a-z0-9])", re.I
)


def require_environment(row, mode):
    check(type(row) is dict and row.get("fixture", False) is (mode == "fixture"), "MIXED_DATA")
    if mode == "fixture":
        return
    stack = [row]
    while stack:
        value = stack.pop()
        if type(value) in (list, tuple):
            stack.extend(value)
        elif type(value) is dict:
            for name, child in value.items():
                key = str(name).strip().lower().replace("-", "_")
                if key in _FLAGS:
                    check(child is False, "MIXED_DATA")
                if key in _SOURCES and type(child) is str:
                    check(
                        not _SYNTHETIC.search(child) and child.strip() not in ("合成", "测试", "夹具", "模拟"),
                        "MIXED_DATA",
                    )
                if type(child) in (list, tuple, dict):
                    stack.append(child)


BASIS_FIELDS = (
    "adjustment_version",
    "price_basis",
    "currency",
    "adjustment",
    "venue_scope",
    "instrument_kind",
)


def basis(row):
    return tuple(row.get(k) for k in BASIS_FIELDS)


def price_scope(row):
    return [row["source"], *basis(row)]


def scope_ok(row, symbol, day):
    """An explicitly supplied identifier or revision stamp may never contradict a bar."""
    try:
        when = instant(row["available_at"])
        original = instant(row.get("upstream_at", row["available_at"]))
        return (
            row.get("symbol", symbol) == symbol
            and row.get("instrument_id", symbol) == symbol
            and row.get("day", day) == day
            and row.get("session_date", day) == day
            and row.get("currency", "USD") == "USD"
            and original <= when
            and all(
                row.get(k) is None or instant(row[k]) <= original
                for k in ("corporate_action_as_of", "adjustment_available_at", "adjustment_as_of")
            )
            and (
                not row.get("adjustment")
                or row.get("price_basis") not in ("adjusted", "raw", "index_points")
                or row["adjustment"] == row["price_basis"]
            )
        )
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return False
