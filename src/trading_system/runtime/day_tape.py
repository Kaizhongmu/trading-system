"""Read-only regular-session candle. No quote ever enters Feed, the ledger or a forecast."""
from __future__ import annotations

from contextlib import closing
from datetime import date, timedelta
from math import fsum
from threading import Lock

from ..core import ET, check, instant
from ..slots import MINUTE
from . import day_quote
from .book import Book
from .clock import date_at
from .market_view import _sessions


def minute_quote(minutes, opening, closing, now):
    """Fold one instrument's actual closed prefix. A late start cannot define the daily range."""
    if minutes.get("halted"):
        return dict(state="halted")
    bars = minutes.get("bars") or []
    if not bars:
        return dict(state="not_configured")
    end = instant(minutes["observed"])
    known = instant(minutes["known"])
    received = instant(minutes["received"])
    check(opening < end <= received <= known <= now < closing, "DAY_MINUTE_CLOCK")
    summary = {
        k: minutes.get(k)
        for k in (
            "source",
            "basis",
            "currency",
            "venue_scope",
            "edition",
            "observed",
            "received",
            "known",
            "receipt_kind",
        )
    }
    until = min(closing, end + MINUTE + timedelta(seconds=15))
    if now >= until:
        return dict(summary, state="stale")
    if known > end + timedelta(seconds=15):
        return dict(summary, state="delayed")
    complete = opening + len(bars) * MINUTE == end and all(
        instant(item["start"]) == opening + i * MINUTE and not item.get("forming")
        for i, item in enumerate(bars)
    )
    bar = None
    if complete:
        volume = None if any(x.get("volume") is None for x in bars) else fsum(x["volume"] for x in bars)
        bar = dict(
            open=bars[0]["open"],
            high=max(x["high"] for x in bars),
            low=min(x["low"] for x in bars),
            close=bars[-1]["close"],
            volume=volume,
            day=opening.astimezone(ET).date().isoformat(),
            forming=True,
        )
    return dict(
        summary,
        state="minute",
        price=bars[-1]["close"],
        bar=bar,
        until=until.astimezone(ET).isoformat(),
        gap=None if complete else "incomplete_session",
    )


class Tape:
    """High-water mark scoped to this local HTTP server, never a second bar store."""

    def __init__(self):
        self._lock = Lock()
        self._last = {}

    def _ordered(self, key, current, now):
        previous = self._last.get(key)
        if previous:
            old, new = previous["sequence"], current["sequence"]
            same_id = current["trade_id"] == previous["trade_id"]
            if new == old and (
                not same_id or any(current[k] != previous[k] for k in ("observed", "price", "bar"))
            ):
                return dict(state="conflict")
            if new > old and same_id:
                return dict(state="conflict")
            if (
                new <= old
                or instant(current["observed"]) < instant(previous["observed"])
                or instant(current["received"]) < instant(previous["received"])
            ):
                # Do not renew freshness on a republished packet or read a future
                # quote if an older request or a rolled-back wall clock arrives.
                if instant(previous["received"]) <= now < instant(previous["until"]):
                    return previous
                return dict(state="stale")
            a, b = previous.get("last_range"), current["bar"]
            if (
                a
                and b
                and (
                    a["open"] != b["open"]
                    or a["high"] > b["high"]
                    or a["low"] < b["low"]
                    or a["volume"] > b["volume"]
                )
            ):
                return dict(state="conflict")
        self._last[key] = dict(current, last_range=current["bar"] or (previous or {}).get("last_range"))
        return current

    def project(self, book, symbol, opening, closing, now, *, minutes=None):
        day = opening.astimezone(ET).date().isoformat()
        check(book.mode in ("local", "fixture") and opening <= now < closing, "DAY_HOURS")
        result = day_quote.read(book, symbol, opening, closing, now)
        if result is None:
            return minute_quote(minutes or {}, opening, closing, now)
        if result["state"] == "trade":
            key = (day, symbol, result["source"], result["venue_scope"], result["permission_ref"])
            with self._lock:
                self._last = {k: v for k, v in self._last.items() if k[0] >= day}
                result = self._ordered(key, result, now)
        visible = {k: v for k, v in result.items() if k not in ("trade_id", "permission_ref", "last_range")}
        if visible.get("bar"):
            visible["bar"] = dict(visible["bar"], day=day, forming=True)
        return dict(visible, poll=visible["state"] != "permission")

    def delta(self, home, mode, at, *, symbol, day, revision):
        """Resolve the current selection again. Never accept a historical cursor or user-supplied clock."""
        check(
            mode in ("local", "fixture") and date_at(at) == day and revision not in (None, "empty"),
            "DAY_SCOPE",
        )
        now = instant(at)
        session = _sessions(date.fromisoformat(day))[-1]
        with closing(Book(home / mode, mode, readonly=True)) as book:
            book.conn.execute("BEGIN")
            check(
                revision == book.selection_revision(at) == book.selection_revision()
                and book.read("selection", revision)["symbol"] == symbol,
                "DAY_SCOPE",
            )
            quote = dict(state="closed")
            if session["open_at"]:
                opening, closing_time = instant(session["open_at"]), instant(session["close_at"])
                if opening <= now < closing_time:
                    quote = self.project(book, symbol, opening, closing_time, now)
        return dict(mode=mode, day=day, symbol=symbol, selection_revision=revision, as_of=at, quote=quote)
