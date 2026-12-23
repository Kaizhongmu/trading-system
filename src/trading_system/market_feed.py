"""Read-only, anonymous daily bars. No fallback to a billed route."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, time
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
import stat
import ssl
import time as clock

from .core import ET, decode, instant

HOST = "getmarkethistory.com"
LIMIT = 512 * 1024


def _error(symbol, interval, reason):
    return dict(status="error", error=reason, symbol=symbol, interval=interval, bars=[])


def _guard(symbol, interval):
    if type(symbol) is not str or not re.fullmatch(r"[A-Z]{1,5}(?:[.-][A-Z])?", symbol):
        return _error(None, interval, "INVALID_SYMBOL")
    if interval != "1d":
        return _error(symbol, interval, "NO_FREE_MINUTE_SOURCE" if interval == "1m" else "INVALID_INTERVAL")


@contextmanager
def _directory(root):
    root = Path(root).absolute()
    if root.resolve(strict=True) != root or Path(__file__).resolve().parents[2] in (root, *root.parents):
        raise OSError
    fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise OSError
        yield fd
    finally:
        os.close(fd)


def _save(fd, name, data):
    with os.fdopen(os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd), "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _read(fd, name):
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb") as f:
        info = os.fstat(f.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > LIMIT):
            raise OSError
        return f.read(LIMIT + 1)


def daily_gate(day):
    """Earliest admissible raw daily receipt, distinct from exchange close."""
    return datetime.fromisoformat(day + "T16:00:00").replace(tzinfo=ET)


def _parse(data, symbol, observed):
    bars = []
    for line in data.splitlines():
        row = decode(line)
        if (not isinstance(row, dict) or row["symbol"] != symbol or row["is_gap"] is not False
                or row["gap_fill_method"] != 0):
            raise ValueError
        stamp = instant(row["timestamp"])
        local = stamp.astimezone(ET)
        day = local.date().isoformat()
        if (local.time() != time() or local.weekday() >= 5 or daily_gate(day) > observed
                or (bars and day <= bars[-1]["date"])):
            raise ValueError
        bar = {k: row[k] for k in ("open", "high", "low", "close", "volume")}
        if not all(type(x) in (float, int) and math.isfinite(x) and x > 0 for x in bar.values()):
            raise ValueError
        if (not float(bar["volume"]).is_integer()
                or not all(bar["low"] <= bar[k] <= bar["high"] for k in ("open", "close"))):
            raise ValueError
        bars.append(dict(bar, date=day))
    if not 1 <= len(bars) <= 100:
        raise ValueError
    return bars


def _request(symbol):
    connection = http.client.HTTPSConnection(HOST, timeout=15)
    try:
        connection.request("GET", f"/api/v1/bars/stocks/us/{symbol}/1d")
        response = connection.getresponse()
        if response.status != 200:
            return f"HTTP_{response.status}", None
        data = response.read(LIMIT + 1)
        if len(data) > LIMIT:
            return "OVERSIZE", None
        return None, data
    finally:
        connection.close()


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _result(meta, receipt_id, bars):
    return dict(meta, receipt_id=receipt_id, bars=bars, status="ok", error=None,
                adjusted=False, adjustment="raw", published_at=None)


def fetch(symbol: str, interval: str, root: Path) -> dict:
    """Fetch a single approved ticker into an existing owner-only directory."""
    problem = _guard(symbol, interval)
    if problem:
        return problem
    try:
        with _directory(root) as fd:
            started = clock.monotonic()
            try:
                error, data = _request(symbol)
            except ssl.SSLCertVerificationError:
                return _error(symbol, interval, "TLS_CERTIFICATE")
            except (OSError, http.client.HTTPException):
                return _error(symbol, interval, "NETWORK")
            if error:
                return _error(symbol, interval, error)
            observed = datetime.now(ET)
            elapsed = clock.monotonic() - started
            key = f"{symbol}-{clock.time_ns()}"
            _save(fd, key + ".raw", data)
            stored = datetime.now(ET)
            bars = _parse(data, symbol, observed)
            available = datetime.now(ET)
            if not observed <= stored <= available:
                raise ValueError
            meta = dict(symbol=symbol, interval=interval, source=HOST, sha256=_digest(data),
                        observed_at=observed.isoformat(), stored_at=stored.isoformat(),
                        available_at=available.isoformat(), request_seconds=elapsed)
            record = json.dumps(meta, sort_keys=True).encode()
            receipt_id = key + "-" + _digest(record)
            _save(fd, receipt_id + ".json", record)
            os.fsync(fd)
            return _result(meta, receipt_id, bars)
    except OSError:
        return _error(symbol, interval, "STORAGE")
    except (ValueError, OverflowError, TypeError, KeyError, RecursionError):
        return _error(symbol, interval, "INVALID_DATA")


def load_latest(symbol: str, interval: str, root: Path, *, as_of=None) -> dict:
    """Read a verified receipt available at or before the supplied offset timestamp."""
    problem = _guard(symbol, interval)
    if problem:
        return problem
    try:
        now = datetime.now(ET)
        cutoff = instant(as_of) if as_of is not None else now
        if cutoff.tzinfo is None or cutoff > now:
            raise ValueError
    except (ValueError, TypeError):
        return _error(symbol, interval, "INVALID_AS_OF")
    try:
        with _directory(root) as fd:
            pattern = re.compile(rf"({re.escape(symbol)}-[0-9]+)-([0-9a-f]{{64}})\.json")
            for name in sorted(os.listdir(fd), reverse=True):
                match = pattern.fullmatch(name)
                if not match:
                    continue
                record = _read(fd, name)
                if _digest(record) != match[2]:
                    raise ValueError
                meta = decode(record)
                observed, stored, available = (instant(meta[k])
                                                for k in ("observed_at", "stored_at", "available_at"))
                if (meta["symbol"] != symbol or meta["interval"] != interval or meta["source"] != HOST
                        or not observed <= stored <= available <= now):
                    raise ValueError
                if available > cutoff:
                    continue
                data = _read(fd, match[1] + ".raw")
                if _digest(data) != meta["sha256"]:
                    raise ValueError
                return _result(meta, name[:-5], _parse(data, symbol, observed))
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        return _error(symbol, interval, "INVALID_ARCHIVE")
    return _error(symbol, interval, "NO_RECEIPT")
