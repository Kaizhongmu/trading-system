"""Non-negotiable evidence separation and point-in-time price identity."""
from __future__ import annotations

import re

from ..core import check, decode, instant


# Inspect structured provenance, not headlines or free-form research statements.
_FLAGS = {
    "fixture",
    "is_fixture",
    "synthetic",
    "is_synthetic",
    "is_test",
    "is_test_data",
    "is_simulated",
    "is_synthetic_data",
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
    "method",
    "import_method",
    "capture_method",
    "venue_scope",
    "venue",
    "record_mode",
    "data_environment",
}
_SYNTHETIC = re.compile(
    r"(?:^|[^a-z0-9])(?:fixtures?|synthetic|mock|simulated|test(?:ing)?)(?:$|[^a-z0-9])", re.I
)


def _check_origin(value):
    check(
        type(value) is str
        and not _SYNTHETIC.search(value)
        and not re.search(r"(?:^|[^\w])(?:合成|测试|夹具|模拟)(?:数据|样本|资料|记录|行情|新闻)?(?:$|[^\w])", value.strip()),
        "MIXED_DATA",
    )


def _inspect_tape(bundle, stack):
    """Raw JSON strings and positional venue/source are part of the input too.

    Only decode this protocol, never text quoted in an article. The original
    bytes stay intact for the independent digest, clock and continuity checks.
    """
    for kind, name in (("best_quotes", "quotes"), ("trade", "trades")):
        manifest = bundle["manifests"].get(kind)
        if manifest is not None:
            check(type(manifest) in (list, tuple) and len(manifest) == 3, "FLOW_MANIFEST")
            _check_origin(manifest[0])
            _check_origin(manifest[1])
        tape = bundle.get(name, [])
        check(type(tape) in (list, tuple), "FLOW_TAPE")
        for raw in tape:
            check(type(raw) is str, "FLOW_TAPE")
            event = decode(raw.encode("utf-8"))
            check("manifests" not in event and "flow_evidence" not in event, "FLOW_TAPE")
            stack.append(event)


_BAR_ORIGIN = frozenset(("bar_clock", "archive_received_at", "bar_catalog"))


def require_environment(row, mode, *, bar_ref=None):
    check(type(row) is dict and row.get("fixture", False) is (mode == "fixture"), "MIXED_DATA")
    if bar_ref is not None or _BAR_ORIGIN.intersection(row):
        check(
            mode == "replay"
            and type(bar_ref) is str
            and re.fullmatch(r"[a-f0-9]{64}", bar_ref)
            and row.get("bar_catalog") == bar_ref
            and row.get("bar_clock") == "research-bars/1"
            and row.get("kind") in ("daily", "minute")
            and type(row.get("archive_received_at")) is str,
            "BAR_MODE",
        )
    if mode == "fixture":
        return
    stack = [row]
    while stack:
        value = stack.pop()
        if type(value) in (list, tuple):
            stack.extend(value)
        elif type(value) is dict:
            if type(value.get("manifests")) is dict and any(k in value for k in ("quotes", "trades")):
                _inspect_tape(value, stack)
            for name, child in value.items():
                key = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(name).strip()).lower().replace("-", "_")
                if key in _BAR_ORIGIN:
                    check(value is row and name == key and bar_ref is not None, "BAR_MODE")
                if key in _FLAGS:
                    check(child is False, "MIXED_DATA")
                if key in _SOURCES and type(child) is str:
                    _check_origin(child)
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


def adjustment_kind(row):
    """Interpret either daily feed spelling. Source identity still uses both raw fields."""
    return row.get("adjustment") or row.get("price_basis")


def raw_action(row):
    """An explicit corporate action breaks raw cross-session price comparisons."""
    return bool(row and row.get("corporate_action") and adjustment_kind(row) != "adjusted")


def missing_adjustment_version(row):
    """Raw diagnostics are separate. Adjusted prices must name their edition."""
    code = row.get("adjustment_version")
    return adjustment_kind(row) == "adjusted" and not (type(code) is str and code.strip())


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
