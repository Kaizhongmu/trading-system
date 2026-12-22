"""Single manual anonymous daily range. Isolated from the desk's 100-bar route."""
from __future__ import annotations

from datetime import date, time, timedelta
import fcntl
import http.client
import os
from pathlib import Path
import re
import ssl
import sys
from time import monotonic_ns
from uuid import uuid4

from .core import ET, canonical, check, decode, digest, instant
from .market_feed import HOST, LIMIT, _directory, _guard, _parse, _read, _save
from .shadow_exchange import private_dir, timestamp
from .trading_clock import calendar_rows

_IMPORTED_NS = monotonic_ns()
_CLOCK = ("process-" + uuid4().hex if sys.platform == "darwin" and sys.version_info < (3, 10)
          else "system-" + sys.platform)
_ID = re.compile(r"range-([a-f0-9]{64})-([a-f0-9]{64})")
_BAD = (TypeError, KeyError, ValueError, OverflowError, RecursionError, IndexError)


def _error(reason, receipt_id=None):
    return dict(status="error", error=reason, receipt_id=receipt_id, bars=[], eligible=False)


def _parameters(symbol, start, end, exchange, at):
    check(not _guard(symbol, "1d"), "INVALID_SYMBOL")
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    check(start == first.isoformat() and end == last.isoformat(), "HISTORY_DATE")
    today = instant(at).astimezone(ET).date()
    try:
        earliest = today.replace(year=today.year - 2)
    except ValueError:  # leap day
        earliest = date(today.year - 2, 3, 1)
    check(earliest <= first <= last <= today, "HISTORY_RANGE")
    sessions = [row for row in calendar_rows(first, last, available_at=at, exchange=exchange)
                if row["open_at"]]
    check(sessions and instant(sessions[-1]["close_at"]) <= instant(at), "NOT_CLOSED")
    close = instant(sessions[-1]["close_at"]).astimezone(ET)
    check(close.date() < today or instant(at).astimezone(ET).time() >= time(16), "NOT_CLOSED")
    return dict(symbol=symbol, exchange=exchange, start=start, end=end, source=HOST,
                path=f"/api/v1/bars/stocks/us/{symbol}/1d?start={start}&end={end}",
                method="GET", interval="1d", calendar_version=sessions[0]["calendar_version"],
                adjusted=False, adjustment="raw", currency="USD", eligible=False), sessions


def _bars(raw, symbol, sessions, observed):
    lines = raw.splitlines()
    check(len(lines) == len(sessions), "HISTORY_LENGTH")
    identity = None
    bars = []
    for line, session in zip(lines, sessions):
        record = decode(line)
        code = record["symbol_id"]
        check(type(code) is int and code > 0 and identity in (None, code), "SYMBOL_CHANGE")
        identity = code
        check(type(record["gap_fill_method"]) is int, "GAP_METHOD")
        # Reuse all desk checks, including the conservative 16:00 ET close.
        bar, = _parse(line, symbol, instant(observed))
        check(bar["date"] == session["session_date"], "HISTORY_GAP")
        bars.append(bar)
    return bars


def _request(path):
    connection = http.client.HTTPSConnection(HOST, timeout=15, context=ssl.create_default_context())
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        if response.status != 200:
            return f"HTTP_{response.status}", None
        raw = response.read(LIMIT + 1)
        return ("OVERSIZE", None) if len(raw) > LIMIT else (None, raw)
    finally:
        connection.close()


def _prior(fd, stamp, tick):
    # One dedicated private directory per public egress. An unfinished request
    # blocks all further use, including retries after a crash.
    files = os.listdir(fd)
    starts = {n[:-4] for n in files if n.endswith(".req")}
    originals = {n[:-4] for n in files if n.endswith(".raw")}
    expected = set()
    ends = {}
    latest = None
    for name in files:
        if name.endswith(".json"):
            m = _ID.fullmatch(name[:-5])
            check(m and m[1] not in ends, "HISTORY_LEDGER")
            ends[m[1]] = (name, m[2])
    check(starts == ends.keys(), "UNFINISHED_REQUEST")
    for key, (name, sha) in ends.items():
        record = _read(fd, name)
        start = _read(fd, key + ".req")
        check(digest(record) == sha and digest(start) == key, "HISTORY_LEDGER")
        result = decode(record)
        check(result["request_sha256"] == key, "HISTORY_LEDGER")
        if result["sha256"] is not None:
            expected.add(key)
            check(key in originals, "HISTORY_LEDGER")
            try:
                raw = _read(fd, key + ".raw")
            except OSError as exc:
                raise ValueError("HISTORY_LEDGER") from exc
            check(digest(raw) == result["sha256"], "HISTORY_LEDGER")
        else:
            check(result["error"] and result["stored_at"] is None, "HISTORY_LEDGER")
        finished = instant(result["available_at"])
        check(instant(stamp) - finished >= timedelta(seconds=30), "RANGE_COOLDOWN")
        check(latest is None or latest[0] != finished, "HISTORY_LEDGER")
        if latest is None or finished > latest[0]:
            latest = (finished, result["finished_ns"], decode(start).get("clock_scope"))
    check(originals == expected, "HISTORY_LEDGER")
    if latest is not None:
        _, last, scope = latest
        # Older macOS Python clocks are process-relative. Never subtract
        # unrelated origins. For a legacy file require a full local interval.
        origin = last if scope == _CLOCK and last <= tick else _IMPORTED_NS
        check(tick - origin >= 30_000_000_000, "RANGE_COOLDOWN")


def _result(request, receipt, rid, bars):
    if receipt["error"]:
        return _error(receipt["error"], rid)
    return dict(request, **receipt, status="ok", receipt_id=rid, bars=bars)


def _single(fd, symbol, start, end, exchange):
    started, tick = timestamp(), monotonic_ns()
    params, sessions = _parameters(symbol, start, end, exchange, started)
    _prior(fd, started, tick)
    request = dict(params, started_at=started, started_ns=tick, clock_scope=_CLOCK)
    key = digest(canonical(request))
    _save(fd, key + ".req", canonical(request))
    os.fsync(fd)
    try:
        error, raw = _request(params["path"])
    except ssl.SSLCertVerificationError:
        error, raw = "TLS_CERTIFICATE", None
    except (OSError, http.client.HTTPException):
        error, raw = "NETWORK", None
    observed = timestamp()
    bars, sha, stored = [], None, None
    if raw is not None:
        sha = digest(raw)
        _save(fd, key + ".raw", raw)
        stored = timestamp()
        try:
            bars = _bars(raw, symbol, sessions, observed)
        except _BAD:
            error = "INVALID_DATA"
    available, finished = timestamp(), monotonic_ns()
    check(instant(started) <= instant(observed) <= instant(stored or observed)
          <= instant(available) and tick <= finished, "HISTORY_CLOCK")
    receipt = dict(request_sha256=key, sha256=sha, error=error, observed_at=observed,
                   stored_at=stored, published_at=None, available_at=available,
                   finished_ns=finished, count=len(bars))
    rid = "range-" + key + "-" + digest(canonical(receipt))
    _save(fd, rid + ".json", canonical(receipt))
    os.fsync(fd)
    return _result(request, receipt, rid, bars)


def fetch_history(symbol, root, *, start, end, exchange="NYSE"):
    """One request at most. Never waits for quota, follows redirects or retries."""
    try:
        with _directory(private_dir(Path(root))) as fd:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return _error("RANGE_BUSY")
            return _single(fd, symbol, start, end, exchange)
    except OSError:
        return _error("STORAGE")
    except _BAD as exc:
        reason = str(exc)
        return _error(reason if re.fullmatch(r"[A-Z_]{1,50}", reason) else "INVALID_HISTORY")


def load_history(root, receipt_id, *, as_of=None):
    """Read exactly one pinned version without network or fallback."""
    try:
        now = instant(timestamp())
        cutoff = instant(as_of) if as_of is not None else now
        match = _ID.fullmatch(receipt_id)
        check(match and cutoff <= now, "HISTORY_LOOKUP")
        key, sha = match.groups()
        with _directory(private_dir(Path(root))) as fd:
            start = _read(fd, key + ".req")
            record = _read(fd, receipt_id + ".json")
            check(digest(start) == key and digest(record) == sha, "HISTORY_PIN")
            request, receipt = decode(start), decode(record)
            params, sessions = _parameters(request["symbol"], request["start"], request["end"],
                                           request["exchange"], request["started_at"])
            if "clock_scope" in request:
                check(re.fullmatch(r"system-[a-z0-9]+|process-[a-f0-9]{32}",
                                   request["clock_scope"]), "HISTORY_CLOCK")
                params["clock_scope"] = request["clock_scope"]
            check(request == dict(params, started_at=request["started_at"],
                                  started_ns=request["started_ns"])
                  and receipt["request_sha256"] == key and receipt["published_at"] is None
                  and request["started_ns"] <= receipt["finished_ns"], "HISTORY_SCOPE")
            check(instant(request["started_at"]) <= instant(receipt["observed_at"])
                  <= instant(receipt["stored_at"] or receipt["observed_at"])
                  <= instant(receipt["available_at"]) <= cutoff, "HISTORY_CLOCK")
            if receipt["sha256"] is not None:
                raw = _read(fd, key + ".raw")
                check(digest(raw) == receipt["sha256"] and receipt["stored_at"], "HISTORY_RAW")
            if receipt["error"]:
                return _error(receipt["error"], receipt_id)
            check(receipt["sha256"] is not None, "HISTORY_RAW")
            bars = _bars(raw, request["symbol"], sessions, receipt["observed_at"])
            check(len(bars) == receipt["count"], "HISTORY_COUNT")
            return _result(request, receipt, receipt_id, bars)
    except (OSError, *_BAD):
        return _error("INVALID_ARCHIVE")
