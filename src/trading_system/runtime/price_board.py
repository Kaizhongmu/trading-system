"""Read-only chart projection. An unfinished display candle is never an engine input."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from math import isfinite
import re
import sqlite3

from ..core import ET, check, decode, digest, instant
from ..shadow_exchange import private_dir, private_read
from ..slots import MINUTE
from .book import ticker
from .clock import date_at
from .inputs import Feed, is_index_bar, utc
from .integrity import adjustment_kind, price_scope, scope_ok
from .market_view import _sessions, snapshot
from .restrictions import interrupted

FIELDS = ("open", "high", "low", "close")
FRESH = timedelta(seconds=15)


def stopped_minutes(book, current, settings):
    """Last observed closes for rejected legs only. Never reconstruct a decision or use display quotes."""
    from .outcomes import bind

    try:
        if (
            not settings
            or current.get("selection") != bind(settings)
            or current["symbol"] != settings["symbol"]
            or current["prediction"]["status"] != "NO_PREDICTION"
        ):
            return {}
        cutoff, end = current["input_cutoff"], current["end"]
        if not instant(end) <= instant(cutoff) <= instant(current["at"]):
            return {}
        day = current["day"]
        gaps = set(current["prediction"]["gaps"])
        result = {}
        for role in ("symbol", "market", "sector"):
            prefix = role.upper() + "_"
            if not any(
                prefix + code in gaps
                for code in ("STALE", "MINUTE_LATE", "MISSING_OR_DUPLICATE_MINUTE", "MINUTE_GAP")
            ):
                continue
            symbol = settings[role]
            # The existing unique input index is ordered by symbol, day, stop and receipt.
            # An ambiguous last minute cannot establish which source/clock was used.
            rows = book.conn.execute(
                """SELECT stop,ready,sha,data FROM inputs WHERE kind='minute' AND symbol=?
                AND day=? AND stop<=? AND ready<=? ORDER BY stop DESC,ready DESC LIMIT 2""",
                (symbol, day, utc(end), utc(cutoff)),
            ).fetchall()
            if not rows or len(rows) == 2 and rows[0][0] == rows[1][0]:
                continue
            stop, ready, sha, raw = rows[0]
            item = decode(raw)
            if (
                digest(raw) == sha
                and item["kind"] == "minute"
                and item["symbol"] == symbol
                and item["day"] == day == date_at(stop)
                and utc(item["end"]) == stop
                and utc(item["available_at"]) == ready
                and stop <= ready
                and instant(stop) - instant(item["start"]) == MINUTE
                and scope_ok(item, symbol, day)
                and not interrupted(item)
                and not item.get("is_gap")
            ):
                result[role] = dict(
                    symbol=symbol,
                    end=item["end"],
                    known=item["available_at"],
                    index=is_index_bar(item) and item["instrument_kind"] == role + "_index",
                )
        return result
    except (ValueError, TypeError, KeyError, OverflowError, sqlite3.Error):
        return {}


def _ohlc(item):
    o, h, l, c = (item[k] for k in FIELDS)
    check(
        all(type(x) in (float, int) and isfinite(x) and x > 0 for x in (o, h, l, c))
        and l <= min(o, c) <= max(o, c) <= h,
        "CHART_RANGE",
    )
    v = item.get("volume")
    check(v is None or type(v) in (int, float) and isfinite(v) and 0 <= v <= 2**63 - 1, "CHART_VOLUME")
    return dict(open=o, high=h, low=l, close=c, volume=v)


def _read(path, now):
    before = path.lstat()
    check(before.st_size <= 16384 and not path.is_symlink(), "CHART_PACKET")
    doc = decode(private_read(path))
    after = path.lstat()
    check(
        (before.st_ino, before.st_mtime_ns, before.st_size)
        == (after.st_ino, after.st_mtime_ns, after.st_size)
        and type(doc) is dict,
        "CHART_CHANGED",
    )
    stamp = datetime.fromtimestamp(after.st_mtime_ns / 1e9, timezone.utc)
    check(stamp <= now, "CHART_FUTURE")
    return doc, stamp


def _preview(book, symbol, opening, closing, now):
    # This directory is deliberately outside inbox, received and every
    # model adapter. Never read it when displaying a historical cursor.
    folder = book.root.parent / "quote-display"
    if not folder.exists():
        return dict(state="not_configured")
    try:
        private_dir(folder)
        options, _ = _read(folder / "access.json", now)
        source = options["source"]
        delay = options["delay_seconds"]
        check(
            options["mode"] == book.mode
            and options["purpose"] == "display_only"
            and type(options["symbols"]) is list
            and symbol in options["symbols"]
            and re.fullmatch(r"[A-Za-z0-9 _./-]{1,64}", source)
            and type(delay) is int
            and 0 <= delay <= 86400,
            "CHART_PERMISSION",
        )
        start, until = instant(options["from"]), instant(options["until"])
        check(start <= now < until, "CHART_PERMISSION")
    except (ValueError, KeyError, TypeError, OSError, OverflowError):
        return dict(state="permission")
    try:
        item, seen = _read(folder / (ticker(symbol) + ".json"), now)
        check(
            item["symbol"] == symbol
            and item["source"] == source
            and item["mode"] == book.mode
            and item["purpose"] == "display_only",
            "CHART_SCOPE",
        )
        # A combined display packet cannot keep its unclosed minute visible
        # after the same provider has withdrawn the sale or announced a halt.
        if type(item.get("halted", False)) is not bool or item.get("halt_status", "trading") not in (
            "trading",
            "halted",
            "resumed",
        ):
            return dict(state="rejected", source=source)
        if interrupted(item):
            return dict(state="halted", source=source)
        sale = item.get("trade")
        if isinstance(sale, dict) and sale.get("action") == "cancel":
            return dict(state="cancelled", source=source)
        if "trade" in item and "start" not in item:
            return dict(state="not_configured", source=source)
        point = instant(item["as_of"])
        check(opening <= point < closing and start <= point <= seen <= now, "CHART_CLOCK")
        begin = point.replace(second=0, microsecond=0)
        end = begin + MINUTE
        check(instant(item["start"]) == begin, "CHART_WINDOW")
        last_valid = min(end, until, point + FRESH)
        packet = dict(
            source=source,
            observed=point.astimezone(ET).isoformat(),
            received=seen.astimezone(ET).isoformat(),
            delay_seconds=delay,
        )
        if delay or last_valid <= now:
            return dict(packet, state="delayed" if delay else "stale")
        if "trade" in item and options.get("trades") is True:
            check(type(sale) is dict and type(sale.get("sequence")) is int, "CHART_SALE")
            packet["_sale_sequence"] = sale["sequence"]
        quote = None
        if "bid" in item or "ask" in item:
            bid, ask = item["bid"], item["ask"]
            check(
                all(type(x) in (float, int) and isfinite(x) for x in (bid, ask)) and 0 < bid <= ask,
                "CHART_BOOK",
            )
            quote = dict(bid=bid, ask=ask, source=source)
        return dict(
            packet,
            state="forming",
            until=last_valid.isoformat(),
            quote=quote,
            bar=dict(**_ohlc(item), start=begin.astimezone(ET).isoformat(), forming=True),
        )
    except FileNotFoundError:
        return dict(state="offline", source=source)
    except (ValueError, KeyError, TypeError, OSError, OverflowError):
        return dict(state="rejected", source=source)


def _minutes(book, settings, at, day, opening, end):
    symbol = settings["symbol"]
    rows = Feed(book).minutes(settings, at, day, end.isoformat())[symbol]
    origin = None
    result = []
    halted = False
    gaps = 0
    newest = None
    for item in rows:
        begin, finish = instant(item["start"]), instant(item["end"])
        check(
            opening <= begin < finish <= end
            and finish - begin == MINUTE
            and begin.second == 0
            and not begin.microsecond
            and scope_ok(item, symbol, day)
            and item["symbol"] == symbol
            and finish <= instant(item["available_at"]) <= instant(at),
            "CHART_SERIES",
        )
        halted = interrupted(item)
        if halted or item.get("series_conflict") or item.get("is_gap"):
            gaps += 1
            continue
        identity = price_scope(item)
        if origin is None:
            origin = identity
        check(origin == identity, "CHART_BASIS")
        result.append(dict(**_ohlc(item), start=begin.astimezone(ET).isoformat(), forming=False))
        newest = item
    hourly = {}
    if newest:
        hourly = dict(
            source=newest["source"],
            basis=adjustment_kind(newest),
            currency=newest.get("currency"),
            venue_scope=newest.get("venue_scope"),
            edition=newest.get("adjustment_version"),
            observed=newest["end"],
            received=newest.get("archive_received_at")
            or newest.get("received_at")
            or newest["available_at"],
            receipt_kind="received"
            if newest.get("archive_received_at") or newest.get("received_at")
            else "known",
            known=newest["available_at"],
        )
    return dict(
        bars=result, halted=halted, gaps=max(gaps, (end - opening) // MINUTE - len(result)), **hourly
    )


def project(book, settings, at, *, current, market=None, tape=None):
    symbol = ticker(settings["symbol"])
    day = date_at(at)
    now = instant(at)
    session = _sessions(date.fromisoformat(day))[-1]
    check(day == session["session_date"], "CHART_DAY")
    market = market or snapshot(book, settings, at)
    check(market and market["selection"] == symbol and market["as_of"] == at, "CHART_SCOPE")
    base = market["instruments"][0]
    check(base["symbol"] == symbol, "CHART_SCOPE")
    historical = book.mode == "replay" or not current
    chart = dict(
        symbol=symbol,
        day=day,
        cutoff=at,
        phase=market["phase"],
        session_type=session["session_type"],
        opening=session["open_at"],
        closing=session["close_at"],
        historical=historical,
        daily=base,
        minute=dict(bars=[], gaps=0),
        preview=dict(state="historical" if historical else "closed"),
    )
    if not session["open_at"]:
        return chart
    opening, closing = instant(session["open_at"]), instant(session["close_at"])
    end = min(now.replace(second=0, microsecond=0), closing)
    if opening < end:
        try:
            chart["minute"] = _minutes(book, settings, at, day, opening, end)
        except (KeyError, TypeError, ValueError, OverflowError):
            chart["minute"] = dict(bars=[], gaps=(end - opening) // MINUTE, invalid=True)
    if not historical and opening <= now < closing and book.mode in {"local", "fixture"}:
        preview = _preview(book, symbol, opening, closing, now)
        sequence = preview.pop("_sale_sequence", None)
        last = chart["minute"]
        if preview["state"] == "forming" and (
            last.get("halted") or last.get("source", preview["source"]) != preview["source"]
        ):
            preview = dict(state="source_conflict")
        chart["preview"] = preview
        from .day_tape import Tape

        try:
            latest = (tape or Tape()).project(
                book, symbol, opening, closing, now, minutes=last, settings=settings
            )
            if latest["state"] == "not_configured":
                if last.get("invalid"):
                    latest = dict(state="source_conflict")
                elif preview["state"] not in ("forming", "not_configured"):
                    latest = {
                        k: v
                        for k, v in preview.items()
                        if k in ("state", "source", "delay_seconds", "observed", "received")
                    }
        except (KeyError, TypeError, ValueError, OSError, OverflowError):
            latest = dict(state="rejected")
        if preview["state"] == "halted" or latest["state"] == "halted":
            chart["preview"] = dict(state="halted")
            latest = dict(state="halted", poll=latest.get("poll", False))
        elif (
            preview["state"] == "forming"
            and sequence is not None
            and (
                latest["state"] != "trade"
                or latest["sequence"] != sequence
                or preview["source"] != latest["source"]
            )
        ):
            chart["preview"] = dict(state="source_conflict")
        chart["today"] = latest
    return chart
