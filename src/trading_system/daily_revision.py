"""Compare two externally verified daily receipts without disclosing quotes or issuing scores."""
from __future__ import annotations

from datetime import time
from decimal import Decimal, DecimalException
import json
import math

from .core import ET, _unique, check, instant
from .market_feed import LIMIT, _guard
from .trading_clock import _FIRST, _LAST, _OPEN

# Use only verified exchange days, excluding the calendar's link sentinels.
_SESSIONS = {day.isoformat(): i for i, day in enumerate(_OPEN) if _FIRST <= day <= _LAST}
_OHLCV = frozenset(("open", "high", "low", "close", "volume"))
_NUMBERS = _OHLCV | {"vwap"}
_FIELDS = _NUMBERS | {"symbol", "symbol_id", "timestamp", "trade_count", "is_gap", "gap_fill_method"}


def _row(line, symbol):
    try:
        row = json.loads(line.decode("utf-8"), object_pairs_hook=_unique,
                         parse_float=Decimal, parse_constant=Decimal)
    except (ValueError, RecursionError, DecimalException) as exc:
        raise ValueError("REVISION_JSON") from exc
    check(type(row) is dict and row.keys() == _FIELDS, "REVISION_FIELDS")
    check(row["symbol"] == symbol and type(row["symbol_id"]) is int and row["symbol_id"] > 0,
          "REVISION_SYMBOL")
    check(row["is_gap"] is False and type(row["gap_fill_method"]) is int
          and row["gap_fill_method"] == 0, "REVISION_FILL")
    check(type(row["trade_count"]) is int and row["trade_count"] > 0, "REVISION_TRADES")
    for key in _NUMBERS:
        value = row[key]
        check(type(value) in (int, Decimal), "REVISION_NUMBER")
        number = Decimal(value)
        # The upstream price reader also requires finite, positive binary floats.
        check(number.is_finite() and 0 < float(number) < math.inf, "REVISION_NUMBER")
        row[key] = number
    check(row["volume"] == row["volume"].to_integral_value()
          and all(row["low"] <= row[key] <= row["high"] for key in ("open", "close")),
          "REVISION_OHLCV")
    local = instant(row["timestamp"]).astimezone(ET)
    check(local.time() == time(), "REVISION_MIDNIGHT")
    return local.date().isoformat(), row


def _series(raw, symbol):
    check(type(raw) is bytes and 0 < len(raw) <= LIMIT, "REVISION_BYTES")
    rows = {}
    last = identity = None
    for line in raw.splitlines():
        day, row = _row(line, symbol)
        index = _SESSIONS.get(day)
        check(index is not None and (last is None or index == last + 1), "REVISION_CALENDAR")
        check(identity is None or identity == row["symbol_id"], "REVISION_ID")
        rows[day] = row
        last, identity = index, row["symbol_id"]
    return rows


def compare(old_raw: bytes, new_raw: bytes, *, symbol: str, previous: str, target: str) -> dict:
    """Compare every overlapping session. Neither flag authorizes accepting a changed receipt."""
    check(not _guard(symbol, "1d"), "REVISION_SYMBOL")
    check(type(previous) is str and type(target) is str and previous in _SESSIONS
          and _SESSIONS.get(target) == _SESSIONS[previous] + 1, "REVISION_DATES")
    old = _series(old_raw, symbol)
    new = _series(new_raw, symbol)
    check(next(reversed(old)) == previous and previous in new and target in new, "REVISION_COVERAGE")
    check(old[previous]["symbol_id"] == new[previous]["symbol_id"], "REVISION_ID")
    common = sorted(old.keys() & new.keys())
    changed, ohlcv = [], []
    previous_fields = []
    for day in common:
        fields = sorted(key for key in _FIELDS if old[day][key] != new[day][key])
        if fields:
            changed.append(dict(date=day, fields=fields))
            ohlcv.extend((day, key) for key in fields if key in _OHLCV)
        if day == previous:
            previous_fields = fields
    return dict(changed=changed, previous_fields=previous_fields, overlap=len(common),
                volume_only=changed == [dict(date=previous, fields=["volume"])],
                previous_ohlcv_volume_only=ohlcv == [(previous, "volume")])
