"""Read one authorized, atomic last-sale snapshot for the daily display only."""
from __future__ import annotations

from math import isfinite
import re

from ..core import ET, canonical, check, digest, instant
from ..shadow_exchange import private_dir
from . import price_board
from .book import ticker
from .integrity import require_environment
from .market_view import _sessions

_SCOPE = ("source", "mode", "purpose", "basis", "currency", "venue_scope")
_TRADE = {"exchange_at", "received_at", "sequence", "id", "price", "size", "action", "eligible"}
_OHLCV = {"open", "high", "low", "close", "volume"}
_DAY = {"start", "as_of", "sequence", "complete", *_OHLCV}
# Legacy minute fields may coexist in the envelope. They never establish a trade.
_PACKET = {
    *_SCOPE,
    "symbol",
    "trade",
    "regular",
    "halted",
    "halt_status",
    "start",
    "as_of",
    *_OHLCV,
    "bid",
    "ask",
}
_INVALID = (ValueError, KeyError, TypeError, OSError, OverflowError)


def _session_bar(row, opening, point, sale):
    """Use a cumulative snapshot, never accumulate sampled trades or invent an opening range."""
    if row is None:
        return None
    check(type(row) is dict and row.keys() <= _DAY, "DAY_FIELDS")
    check(type(row.get("complete", False)) is bool, "DAY_COMPLETE")
    if "sequence" in row:
        check(type(row["sequence"]) is int and row["sequence"] == sale["sequence"], "DAY_SEQUENCE")
    if "as_of" in row:
        check(instant(row["as_of"]) == point, "DAY_CUTOFF")
    if "start" in row:
        begin = instant(row["start"])
        check(opening <= begin <= point, "DAY_SESSION")
        if begin != opening:
            return None
    if not row.get("complete") or any(row.get(k) is None for k in _DAY):
        return None
    bar = price_board._ohlc(row)
    check(bar["close"] == sale["price"] and bar["volume"] >= sale["size"], "DAY_LAST_SALE")
    return bar


def _project(item, seen, access, symbol, opening, closing, now):
    check(
        item.keys() <= _PACKET
        and item["symbol"] == symbol
        and all(item[k] == access[k] for k in _SCOPE)
        and type(item.get("halted", False)) is bool
        and item.get("halt_status", "trading") in ("trading", "halted", "resumed"),
        "DAY_SCOPE",
    )
    result = dict(source=access["source"], delay_seconds=access["delay_seconds"])
    halted = item.get("halted") or item.get("halt_status", "trading") != "trading"
    meta = item.get("trade")
    if halted or isinstance(meta, dict) and meta.get("action") == "cancel":
        sequence = meta.get("sequence") if isinstance(meta, dict) else None
        if type(sequence) is int and 0 < sequence < 2**53:
            result.update(venue_scope=access["venue_scope"], sequence=sequence)
        return dict(result, state="halted") if halted else dict(result, state="rejected", reason="cancelled")

    sale = item["trade"]
    check(
        type(sale) is dict
        and sale.keys() == _TRADE
        and sale["action"] == "trade"
        and sale["eligible"] is True
        and type(sale["sequence"]) is int
        and 0 < sale["sequence"] < 2**53
        and re.fullmatch(r"[A-Za-z0-9._:-]{1,96}", sale["id"])
        and all(type(x) in (int, float) and isfinite(x) and x > 0 for x in (sale["price"], sale["size"])),
        "DAY_TRADE",
    )
    point, received = instant(sale["exchange_at"]), instant(sale["received_at"])
    # The adapter records receipt. File publication can be later, never a fresh exchange time.
    check(max(opening, instant(access["from"])) <= point <= received <= seen <= now, "DAY_CLOCK")
    expires = min(point + price_board.FRESH, closing, instant(access["until"]))
    result.update(observed=point.astimezone(ET).isoformat(), received=received.astimezone(ET).isoformat())
    if result["delay_seconds"] or now >= expires:
        return dict(result, state="delayed" if result["delay_seconds"] else "stale")

    bar = _session_bar(item.get("regular"), opening, point, sale)
    return dict(
        result,
        state="trade",
        permission_ref=digest(canonical(access)),
        until=expires.astimezone(ET).isoformat(),
        price=sale["price"],
        sequence=sale["sequence"],
        trade_id=sale["id"],
        trade_size=sale["size"],
        bar=bar,
        gap=None if bar else "incomplete_session",
        basis=access["basis"],
        currency=access["currency"],
        venue_scope=access["venue_scope"],
    )


def read(book, symbol, opening, closing, now):
    """None permits the old minute-only display. A failed trade check never returns a price."""
    if book.mode not in ("local", "fixture"):
        return dict(state="rejected")
    try:
        session = _sessions(now.astimezone(ET).date())[-1]
        check(
            session["open_at"]
            and instant(session["open_at"]) == opening <= now < closing
            and instant(session["close_at"]) == closing,
            "DAY_HOURS",
        )
    except _INVALID:
        return dict(state="rejected")
    folder = book.root.parent / "quote-display"
    try:
        if not folder.exists():
            return None
        private_dir(folder)
        path = folder / "access.json"
        before = path.lstat()
        access, _ = price_board._read(path, now)
        if access.get("trades", False) is False:
            return None
        if book.mode == "local":
            require_environment(access, book.mode)
        delay = access["delay_seconds"]
        check(
            access["trades"] is True
            and access["mode"] == book.mode
            and access["purpose"] == "display_only"
            and type(access["symbols"]) is list
            and ticker(symbol) in access["symbols"]
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}", access["source"])
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}", access["venue_scope"])
            and access["basis"] == "raw"
            and access["currency"] == "USD"
            and type(delay) is int
            and 0 <= delay <= 86400
            and instant(access["from"]) <= now < instant(access["until"]),
            "DAY_PERMISSION",
        )
    except _INVALID:
        return dict(state="permission")
    try:
        item, seen = price_board._read(folder / (symbol + ".json"), now)
        after = path.lstat()
        if (before.st_ino, before.st_ctime_ns) != (after.st_ino, after.st_ctime_ns):
            return dict(state="permission")
        return _project(item, seen, access, symbol, opening, closing, now)
    except FileNotFoundError:
        return dict(state="offline", source=access["source"])
    except _INVALID:
        return dict(state="rejected", source=access["source"])
