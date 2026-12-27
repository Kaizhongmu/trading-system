"""Read-only regular-session candle. No quote ever enters Feed, the ledger or a forecast."""
from __future__ import annotations

from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal
from math import fsum
from threading import Lock

from ..core import ET, check, decode, instant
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


def _halted(book, settings, day, now, known, listing_cache):
    """Only the chosen equity's latest status. No model or benchmark readiness checks."""
    from .inputs import Feed, utc
    from .restrictions import crosses, interrupted, intervals

    if known and known.get("halted"):
        return True
    feed = Feed(book)
    feed.restrictions = listing_cache
    at = now.isoformat()
    symbol = settings["symbol"]
    # Use the (kind, symbol, day, stop, ready) index. Check every revision
    # for the latest minute, including a later withdrawal of the first print.
    last = ""
    interrupted_at = set()
    for kind in ("minute", "interruption"):
        rows = feed.db.execute(
            "SELECT stop,data FROM inputs WHERE kind=? AND symbol=? AND day=? "
            "AND stop<=? AND ready<=? ORDER BY stop DESC",
            (kind, symbol, day, utc(at), utc(at)),
        )
        newest = None
        for stop, raw in rows:
            if newest is not None and newest != stop:
                break
            newest = stop
            last = max(last, stop)
            if interrupted(decode(raw)):
                interrupted_at.add(stop)
    if last in interrupted_at:
        return True
    spans = intervals(feed, symbol, at, settings["peers"])
    if crosses(spans, now, now):
        return True
    if last and spans:
        end = instant(last)
        return any(a < end and (b is None or b > end - MINUTE) for a, b in spans)
    return False


class _Stream:
    """Check observed sales against the provider's snapshot. Never synthesize OHLCV."""

    def __init__(self):
        self.last = None
        self.blocked = 0
        self.ids = set()
        self.low, self.high, self.open = float("inf"), 0, None
        self.minimum = Decimal(0)

    def withdraw(self, sequence=0):
        self.blocked = max(self.blocked, sequence, self.last["sequence"] if self.last else 0)

    def order(self, sale, now):
        previous = self.last
        seq = sale["sequence"]
        if seq <= self.blocked:
            return dict(state="conflict")
        if previous and seq <= previous["sequence"]:
            if seq < previous["sequence"]:
                if previous["permission_ref"] != sale["permission_ref"]:
                    self.withdraw()
                    return dict(state="conflict")
            elif any(
                sale[k] != previous[k] for k in ("trade_id", "trade_size", "observed", "price", "bar")
            ):
                self.withdraw(seq)
                return dict(state="conflict")
            else:
                # Republishing cannot renew an exchange timestamp or a shorter lease.
                previous["until"] = min((sale["until"], previous["until"]), key=instant)
                previous["permission_ref"] = sale["permission_ref"]
            if instant(previous["received"]) <= now < instant(previous["until"]):
                return previous
            return dict(state="stale")
        if sale["trade_id"] in self.ids or (
            previous and any(instant(sale[k]) < instant(previous[k]) for k in ("observed", "received"))
        ):
            self.withdraw(seq)
            return dict(state="conflict")
        bar = sale["bar"]
        minimum = self.minimum + Decimal(str(sale["trade_size"]))
        if bar and (
            (self.open is not None and bar["open"] != self.open)
            or bar["high"] < self.high
            or bar["low"] > self.low
            or Decimal(str(bar["volume"])) < minimum
        ):
            self.withdraw(seq)
            return dict(state="conflict")
        self.ids.add(sale["trade_id"])
        self.low = min(self.low, sale["price"])
        self.high = max(self.high, sale["price"])
        self.minimum = minimum
        if bar:
            self.open, self.low, self.high = bar["open"], bar["low"], bar["high"]
            self.minimum = Decimal(str(bar["volume"]))
        self.last = sale
        return sale


class Tape:
    """A read-only, per-service stream cursor shared by the dashboard and the small quote response."""

    def __init__(self):
        self._lock = Lock()
        self._day = ""
        self._streams = {}
        self._times = {}
        self._listing_cache = {}

    def project(self, book, symbol, opening, closing, now, *, minutes=None, settings=None):
        day = opening.astimezone(ET).date().isoformat()
        check(book.mode in ("local", "fixture") and opening <= now < closing, "DAY_HOURS")
        with self._lock:
            if day < self._day:
                return dict(state="stale")
            if day != self._day:
                self._day = day
                self._times.clear()
                self._streams.clear()
                self._listing_cache.clear()
            if self._times.get(symbol, now) > now:
                return dict(state="stale", poll=True)
            self._times[symbol] = now
            result = day_quote.read(book, symbol, opening, closing, now)
            if (
                result
                and result["state"] == "trade"
                and _halted(
                    book, settings or dict(symbol=symbol, peers=[]), day, now, minutes, self._listing_cache
                )
            ):
                result = dict(result, state="halted")
                result = {k: result[k] for k in ("state", "source", "venue_scope", "sequence")}
            if not result or result["state"] != "trade":
                for key, known in self._streams.items():
                    if key[0] == symbol:
                        known.withdraw()
                if result is None:
                    return minute_quote(minutes or {}, opening, closing, now)
                if "sequence" in result:
                    key = (symbol, result["source"], result["venue_scope"])
                    self._streams.setdefault(key, _Stream()).withdraw(result["sequence"])
            else:
                key = (symbol, result["source"], result["venue_scope"])
                if key not in self._streams:
                    self._streams[key] = _Stream()
                result = self._streams[key].order(result, now)
        visible = {k: v for k, v in result.items() if k not in ("trade_id", "trade_size", "permission_ref")}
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
            check(revision == book.selection_revision(at) == book.selection_revision(), "DAY_SCOPE")
            settings = book.read("selection", revision)
            check(settings["symbol"] == symbol, "DAY_SCOPE")
            quote = dict(state="closed")
            if session["open_at"]:
                opening, closing_time = instant(session["open_at"]), instant(session["close_at"])
                if opening <= now < closing_time:
                    quote = self.project(book, symbol, opening, closing_time, now, settings=settings)
        return dict(mode=mode, day=day, symbol=symbol, selection_revision=revision, as_of=at, quote=quote)
