"""Versioned local input adapters. Never infer availability from candle dates."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from math import isfinite
from pathlib import Path
import re

from .. import market_feed
from ..core import ET, canonical, check, decode, digest, instant
from ..trading_clock import calendar_rows
from .book import ticker


def utc(at):
    return instant(at).isoformat(timespec="microseconds")


def names(settings):
    return (settings["symbol"], settings["market"], settings["sector"], *settings["peers"])


def _positive(x):
    return type(x) in (int, float) and isfinite(x) and x > 0


def validate_bar(row):
    symbol, source = ticker(row["symbol"]), row["source"]
    check(type(source) is str and source.strip() and len(source) <= 256, "SOURCE")
    day = date.fromisoformat(row["day"])
    ready = instant(row["available_at"])
    s, = calendar_rows(day, day, available_at=row["available_at"])
    check(row["day"] == s["session_date"] and s["open_at"], "NOT_SESSION")
    opening, closing = instant(s["open_at"]), instant(s["close_at"])
    if row["kind"] == "pre":
        check(opening-timedelta(hours=5, minutes=30) <= instant(row["observed_at"]) <= ready < opening
              and type(row["pre_bps"]) in (int,float) and isfinite(row["pre_bps"])
              and all(k not in row for k in ("open","high","low","close","volume")), "PRE_CLOCK")
        return symbol, ""
    if row["kind"] == "minute":
        begin, end = instant(row["start"]), instant(row["end"])
        check(begin.second == begin.microsecond == 0 and opening <= begin < end <= closing
              and end - begin == timedelta(minutes=1) and end <= ready, "MINUTE_CLOCK")
        key = utc(row["end"])
    else:
        check(row["kind"] == "daily" and closing <= ready, "DAILY_CLOCK")
        key = ""
    check(all(_positive(row[k]) for k in ("open","high","low","close"))
          and row["low"] <= min(row["open"],row["close"]) <= max(row["open"],row["close"]) <= row["high"]
          and _positive(row["volume"]) and float(row["volume"]).is_integer(), "OHLCV")
    for k in ("vwap","spread_bps","slippage_bps","rv_bps2","iv_bps","ofi","post_bps"):
        if row.get(k) is not None:
            v = row[k]
            check(type(v) in (int,float) and isfinite(v) and (k in ("ofi","post_bps") or v >= 0), "BAR_FIELD")
    check(row.get("halted",False) is False and row.get("is_gap",False) is False, "UNTRADABLE")
    return symbol, key


class Feed:
    """Only this adapter can see the archive. Jobs query a time-bounded projection."""
    def __init__(self, book):
        self.book = book
        self.db = book.conn
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS inputs(
            sha TEXT PRIMARY KEY, kind TEXT, symbol TEXT, day TEXT, stop TEXT, ready TEXT,
            data BLOB NOT NULL, UNIQUE(kind,symbol,day,stop,ready));
        CREATE INDEX IF NOT EXISTS asof_feed ON inputs(kind,day,ready,symbol);
        CREATE TABLE IF NOT EXISTS imports(
            ref TEXT PRIMARY KEY, kind TEXT, count INTEGER, errors TEXT);
        """)

    def put(self, row, *, received=None):
        check(type(row) is dict and row.get("fixture",False) is (self.book.mode == "fixture"), "MIXED_DATA")
        ready = utc(row["available_at"])
        if received:
            check(ready <= utc(received), "FUTURE_INPUT")
        raw = canonical(row)
        sha = digest(raw)
        kind = row.get("kind")
        if kind in ("news","learning","source_gap"):
            symbol, stop = "", sha
            day = instant(ready).astimezone(ET).date().isoformat()
        else:
            symbol, stop = validate_bar(row)
            day = row["day"]
        # An identical retransmission is harmless. Conflicting simultaneous values are not.
        self.db.execute("""INSERT INTO inputs VALUES (?,?,?,?,?,?,?)
                           ON CONFLICT(sha) DO NOTHING""", (sha,kind,symbol,day,stop,ready,raw))

    def load(self, path, *, received=None):
        path = Path(path)
        check(path.is_file() and not path.is_symlink() and path.stat().st_size <= 256*1024*1024, "INPUT_FILE")
        raw = path.read_bytes()
        ref = digest(raw)
        with self.book.transaction():
            if self.db.execute("SELECT 1 FROM imports WHERE ref=?", (ref,)).fetchone():
                return 0
            n = 0
            for line in raw.splitlines():
                if not line.strip():
                    continue
                row = decode(line)
                if self.book.mode == "local":
                    check(received and instant(row["available_at"]) <= instant(received), "LOCAL_CLOCK")
                    row.update(upstream_at=row["available_at"], available_at=received)
                self.put(row, received=received)
                n += 1
            self.db.execute("INSERT INTO imports VALUES (?,?,?,?)", (ref,"jsonl",n,None))
        return n

    def archive(self, root, settings, *, as_of):
        """Re-open each verified 100-day receipt at its own timestamp, including revisions."""
        root = Path(root).resolve(strict=True)
        check(self.book.mode != "fixture", "FIXTURE_IMPORT")
        reports = []
        for symbol in names(settings):
            pattern = re.compile(re.escape(symbol) + r"-[0-9]+-([a-f0-9]{64})")
            for path in sorted(root.glob(symbol + "-*.json")):
                match = pattern.fullmatch(path.stem)
                if not match or self.db.execute("SELECT 1 FROM imports WHERE ref=?", (path.stem,)).fetchone():
                    continue
                try:
                    check(not path.is_symlink() and path.stat().st_size < 8192, "RECEIPT")
                    meta = path.read_bytes()
                    check(digest(meta) == match[1], "RECEIPT_PIN")
                    ready = decode(meta)["available_at"]
                    if instant(ready) > instant(as_of):
                        continue
                    record = market_feed.load_latest(symbol, "1d", root, as_of=ready)
                    check(record.get("receipt_id") == path.stem, "ARCHIVE_CONFLICT")
                    with self.book.transaction():
                        for bar in record["bars"]:
                            self.put(dict(bar, kind="daily", symbol=symbol, day=bar["date"],
                                          available_at=ready, source=record["source"],
                                          receipt=path.stem, adjustment="raw"), received=as_of)
                        self.db.execute("INSERT INTO imports VALUES (?,?,?,?)",
                                        (path.stem,"market_feed",len(record["bars"]),None))
                    reports.append(dict(symbol=symbol, ready=ready, ref=path.stem, rows=len(record["bars"])))
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    reports.append(dict(symbol=symbol, ref=path.stem, error=type(exc).__name__, rows=0))
        return reports

    def news(self, records, *, ref, received):
        check(self.book.mode != "fixture", "FIXTURE_IMPORT")
        with self.book.transaction():
            if self.db.execute("SELECT 1 FROM imports WHERE ref=?", (ref,)).fetchone():
                return 0
            for rec in records:
                self.put(dict(available_at=rec["available_at"], kind="news", record=rec), received=received)
            self.db.execute("INSERT INTO imports VALUES (?,?,?,?)", (ref,"research",len(records),None))
        return len(records)

    def records(self, kind, at):
        rows = self.db.execute("SELECT data FROM inputs WHERE kind=? AND ready<=? ORDER BY ready,sha",
                               (kind,utc(at)))
        return [decode(data)["record"] for data, in rows]

    def panel(self, settings, at, target):
        ids = names(settings)
        result = {}
        for day, symbol, data in self.db.execute("""
            SELECT day,symbol,data FROM inputs WHERE
            ((kind='daily' AND day<?) OR (kind='pre' AND day=?)) AND ready<=?
            ORDER BY day,symbol,ready""", (target,target,utc(at))):
            if symbol in ids:
                result.setdefault(day,{})[symbol] = decode(data)
        for day, symbol, data in self.db.execute("""
            SELECT day,symbol,data FROM inputs WHERE kind='pre' AND day<? AND ready<=?
            ORDER BY day,symbol,ready""", (target,utc(at))):
            if symbol in result.get(day,{}):
                pre = decode(data)
                result[day][symbol].update(pre_bps=pre["pre_bps"],pre_volume=pre.get("pre_volume"),
                                          pre_at=pre["available_at"],pre_source=pre["source"])
        return result

    def minutes(self, settings, at, day, end):
        check(instant(end) <= instant(at), "UNCLOSED")
        result = {k:{} for k in names(settings)[:3]}
        for symbol, stop, data in self.db.execute("""
            SELECT symbol,stop,data FROM inputs WHERE kind='minute' AND day=? AND ready<=?
            AND stop<=? ORDER BY stop,ready""", (day,utc(at),utc(end))):
            if symbol in result:
                result[symbol][stop] = decode(data)
        return {k:list(v.values()) for k,v in result.items()}

    def price(self, symbol, day, at, *, end=None):
        """First observable outcome only. A later revision never overwrites a label."""
        row = self.db.execute("""
            SELECT data FROM inputs WHERE kind=? AND symbol=? AND day=? AND ready<=?
            AND stop=? ORDER BY ready LIMIT 1""",
            ("minute" if end else "daily",symbol,day,utc(at),utc(end) if end else "")).fetchone()
        return decode(row[0]) if row else None

    def fingerprint(self):
        return digest(canonical([x[0] for x in self.db.execute("SELECT sha FROM inputs ORDER BY sha")]))
