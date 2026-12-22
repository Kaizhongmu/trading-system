"""Offline evaluation of one historical sample format. No extraction or publication."""
from __future__ import annotations

import csv
from datetime import date, datetime, time, timedelta
import io
import math
import os
from pathlib import Path
import re
import stat
import zipfile
import zlib

from .core import ET, check, decode, digest

_MB = 1024 * 1024
_EXTRA = {"README.md", "LICENSE.txt", "verify.py", "manifest.json"}
_NAME = re.compile(r"(day|minute)_by_symbol/([A-Z]{1,5})_\1(_delisted_\d{4}-\d\d-\d\d)?\.csv", re.ASCII)
_KEYS = ("open", "high", "low", "close", "volume")
_ACTION = ("dividend", "dividend_type", "split")
_COLUMNS = [*_KEYS, "vwap", "transactions", *("adj_" + k for k in _KEYS), "adj_vwap", *_ACTION]


def _read_private(path, expected):
    check(type(expected) is str and re.fullmatch("[a-f0-9]{64}", expected), "PIN")
    path = Path(path).absolute()
    check(path.resolve(strict=True) == path and Path(__file__).resolve().parents[2] not in path.parents,
          "PRIVATE_SOURCE")
    directory = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        parent = os.fstat(directory)
        check(parent.st_uid == os.getuid() and stat.S_IMODE(parent.st_mode) == 0o700, "PRIVATE_DIRECTORY")
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as file:
            attrs = os.fstat(fd)
            check(stat.S_ISREG(attrs.st_mode) and attrs.st_uid == os.getuid() and attrs.st_nlink == 1
                  and stat.S_IMODE(attrs.st_mode) == 0o600 and attrs.st_size <= 16 * _MB, "PRIVATE_FILE")
            raw = file.read(16 * _MB + 1)
            check(len(raw) == attrs.st_size and digest(raw) == expected, "ARCHIVE_DIGEST")
            return raw
    finally:
        os.close(directory)


def _members(archive):
    files = archive.infolist()
    names = {f.filename for f in files}
    check(len(names) == len(files) == 12 and _EXTRA <= names, "MEMBERS")
    check(sum(f.file_size for f in files) <= 48 * _MB, "EXPANSION")
    for item in files:
        name = item.filename
        check(name == item.orig_filename and (name in _EXTRA or _NAME.fullmatch(name)), "PATH")
        check(item.compress_type == zipfile.ZIP_DEFLATED and not item.flag_bits & 1
              and stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG), "MEMBER_TYPE")
        limit = _MB if name in _EXTRA else 16 * _MB
        check(0 < item.file_size <= min(limit, item.compress_size * 40), "MEMBER_SIZE")
    manifest = decode(archive.read("manifest.json"))
    entries = manifest["files"]
    check(manifest["product"] == "stock_sample_2022H2" and manifest["trading_days_missing"] == []
          and manifest["first_day"] == "2022-07-01" and manifest["last_day"] == "2022-12-31",
          "PRODUCT")
    check(type(entries) is list and len(entries) == manifest["files_count"] == 8
          and {entry["name"] for entry in entries} == names - _EXTRA, "MANIFEST_NAMES")
    check(sum(archive.getinfo(e["name"]).file_size for e in entries) == manifest["bytes_total"],
          "MANIFEST_BYTES")
    return entries


def _prices(fields, adjusted=False):
    values = tuple(float(x) for x in fields[:4])
    volume = float(fields[4]) if adjusted else int(fields[4])
    opening, high, low, close = values
    check(all(math.isfinite(x) and x > 0 for x in (*values, volume))
          and low <= opening <= high and low <= close <= high, "OHLCV")
    return (*values, volume)


def _bar(stamp, prices, adjusted):
    prefix = "adj_" if adjusted else ""
    return dict(date=stamp, **{prefix + key: value for key, value in zip(_KEYS, prices[adjusted])})


class HistorySample:
    """Date-indexed raw and separately requested ex-post adjusted bars."""
    first_day = "2022-07-01"
    last_day = "2022-12-31"

    def __init__(self):
        self._days = {}
        self._minutes = {}
        self._actions = {}
        self._suffix = {}

    @property
    def symbols(self):
        return tuple(sorted(self._days))

    def _ingest(self, name, raw):
        kind, symbol, suffix = _NAME.fullmatch(name).groups()
        minute = kind == "minute"
        store = self._minutes if minute else self._days
        check(symbol not in store and self._suffix.setdefault(symbol, suffix) == suffix, "PAIR")
        index = store[symbol] = {}
        events = {}
        rows = csv.reader(io.StringIO(raw.decode("utf-8"), newline=""), strict=True)
        header = ["timestamp" if minute else "date", *_COLUMNS] + (["session"] if minute else [])
        check(next(rows, None) == header, "HEADER")
        previous = ""
        for row in rows:
            check(len(row) == len(header) and row[0] > previous, "ROW_ORDER")
            previous = row[0]
            day = previous[:10]
            check(self.first_day <= day <= self.last_day and day == date.fromisoformat(day).isoformat()
                  and (not suffix or day <= suffix[-10:]), "DATE")
            if minute:
                check(re.fullmatch(r" [0-9]{2}:[0-5][0-9]:00", previous[10:]), "MINUTE")
                wall = time.fromisoformat(previous[11:])
                slot = wall.hour * 60 + wall.minute
                session = row[-1]
                check((session == "pre" and 240 <= slot < 570)
                      or (session == "reg" and 570 <= slot < 960)
                      or (session == "post" and 780 <= slot <= 1200), "SESSION")
            else:
                check(previous == day, "DAY")
            if any(row[14:17]):
                check(day not in events, "DUPLICATE_ACTION")
                events[day] = tuple(row[14:17])
            prices = (_prices(row[1:6]), _prices(row[8:13], True))
            if minute:
                bucket = index.setdefault(day, {"reg": {}, "post": 1200})
                if session == "reg":
                    bucket["reg"][slot] = prices
                if session == "post":
                    bucket["post"] = min(slot, bucket["post"])
            else:
                index[day] = prices
        check(index and self._actions.setdefault(symbol, events) == events, "ACTION_MISMATCH")

    def _finish(self):
        check(len(self._days) == 4 and self._days.keys() == self._minutes.keys(), "SYMBOL_PAIRS")
        for symbol in self._days:
            check(self._days[symbol].keys() == self._minutes[symbol].keys(), "DATE_PAIRS")

    def _symbol(self, symbol):
        check(type(symbol) is str and symbol in self._days, "UNKNOWN_SYMBOL")
        return symbol

    def actions(self, symbol):
        return {day: dict(zip(_ACTION, action))
                for day, action in self._actions[self._symbol(symbol)].items()}

    def daily(self, symbol):
        return [_bar(day, values, False) for day, values in self._days[self._symbol(symbol)].items()]

    def adjusted_daily(self, symbol):
        return [_bar(day, values, True) for day, values in self._days[self._symbol(symbol)].items()]

    def minutes(self, symbol, day, *, close):
        return self._window(symbol, day, close, False)

    def adjusted_minutes(self, symbol, day, *, close):
        return self._window(symbol, day, close, True)

    def _window(self, symbol, day, close, adjusted):
        check(type(day) is str and self.first_day <= day <= self.last_day
              and date.fromisoformat(day).isoformat() == day, "OUTSIDE_SAMPLE")
        check(close in ("13:00", "16:00"), "SESSION_CLOSE")
        end = 780 if close == "13:00" else 960
        bucket = self._minutes[self._symbol(symbol)].get(day, {"reg": {}, "post": 1200})
        minutes = bucket["reg"]
        check(max(minutes, default=0) < end <= bucket["post"], "CALENDAR_CONFLICT")
        bars, missing = [], []
        stamp = datetime.combine(date.fromisoformat(day), time(9, 30), ET)
        for slot in range(570, end):
            start = stamp.isoformat()
            stamp += timedelta(minutes=1)
            if slot not in minutes:
                missing.append(start)
            else:
                bars.append(dict(_bar(day, minutes[slot], adjusted), start_at=start, end_at=stamp.isoformat()))
        return dict(bars=bars, missing=missing, complete=not missing)


def load_sample(path: Path, expected_sha256: str) -> HistorySample:
    """Verify all eight CSVs before returning a single in-memory sample."""
    try:
        sample = HistorySample()
        with zipfile.ZipFile(io.BytesIO(_read_private(path, expected_sha256))) as archive:
            for entry in _members(archive):
                raw = archive.read(entry["name"])
                check(len(raw) == entry["bytes"] and digest(raw) == entry["sha256"], "CSV_DIGEST")
                sample._ingest(entry["name"], raw)
        sample._finish()
        return sample
    except (OSError, KeyError, TypeError, AttributeError, RuntimeError, EOFError, OverflowError,
            csv.Error, zipfile.BadZipFile, zlib.error) as exc:
        raise ValueError("INVALID_SAMPLE") from exc
