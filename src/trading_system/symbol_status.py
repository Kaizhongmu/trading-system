"""Anonymous Nasdaq Trader snapshots for research. Never a trade permission."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
import fcntl
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import re
import stat
import xml.etree.ElementTree as XML

from .core import ET, check, decode, digest, instant

_HOST = "www.nasdaqtrader.com"
_PATHS = {
    "listed": "/dynamic/SymDir/nasdaqlisted.txt",
    "other": "/dynamic/SymDir/otherlisted.txt",
    "halts": "/rss.aspx?feed=tradehalts",
}
_LIMIT = 4 * 1024 * 1024


def _now():
    return datetime.now(ET).isoformat()


@contextmanager
def _vault(root):
    path = Path(root).absolute()
    repo = Path(__file__).resolve().parents[2]
    check(path.resolve(strict=True) == path and repo not in (path, *path.parents), "PRIVATE_ROOT")
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        attrs = os.fstat(fd)
        check(attrs.st_uid == os.getuid() and stat.S_IMODE(attrs.st_mode) == 0o700, "PRIVATE_ROOT")
        yield fd
    finally:
        os.close(fd)


def _save(fd, name, raw):
    with os.fdopen(os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd), "wb") as file:
        file.write(raw)
        file.flush()
        os.fsync(file.fileno())
    os.fsync(fd)


def _read(fd, name):
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb") as file:
        attrs = os.fstat(file.fileno())
        check(stat.S_ISREG(attrs.st_mode) and attrs.st_nlink == 1 and attrs.st_uid == os.getuid()
              and stat.S_IMODE(attrs.st_mode) == 0o600 and attrs.st_size <= _LIMIT, "PRIVATE_FILE")
        return file.read(_LIMIT + 1)


def _reserve(fd):
    now = instant(_now())
    for name in os.listdir(fd):
        if name.startswith("rss-"):
            check(now - instant(_read(fd, name).decode()) >= timedelta(seconds=80), "RSS_RATE")
    _save(fd, "rss-" + os.urandom(16).hex(), now.isoformat().encode())


def _download(path):
    client = HTTPSConnection(_HOST, timeout=12)
    try:
        client.request("GET", path)
        reply = client.getresponse()
        check(reply.status == 200, "HTTP_FAILURE")
        raw = reply.read(_LIMIT + 1)
        check(0 < len(raw) <= _LIMIT, "RESPONSE_SIZE")
        return raw
    finally:
        client.close()


def capture(root: Path) -> str:
    """Return the sealed manifest digest. Raise on partial acquisition; never retry."""
    with _vault(root) as fd:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        batch = os.urandom(16).hex()
        sources = {}
        for key, path in _PATHS.items():
            if key == "halts":
                _reserve(fd)
            start = _now()
            raw = _download(path)
            end = _now()
            _save(fd, batch + "." + key, raw)
            sources[key] = dict(url="https://" + _HOST + path, requested_at=start, observed_at=end,
                                stored_at=_now(), sha256=digest(raw))
        raw = json.dumps(dict(batch=batch, sources=sources, sealed_at=_now()), sort_keys=True).encode()
        _save(fd, digest(raw) + ".json", raw)
        return digest(raw)


_HEADERS = {
    "listed": "Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares",
    "other": "ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol",
}
_NS = "{http://www.nasdaqtrader.com/}"


def _directory(raw, key, observed):
    lines = raw.decode("utf-8-sig").splitlines()
    check(len(lines) > 2 and lines[0] == _HEADERS[key], "DIRECTORY_SCHEMA")
    footer = re.fullmatch(r"File Creation Time: ([0-9]{10}:[0-9]{2})\|+", lines[-1])
    check(footer, "DIRECTORY_TIME")
    stamp = datetime.strptime(footer[1], "%m%d%Y%H:%M").replace(tzinfo=ET)
    check(stamp.date() == observed.astimezone(ET).date()
          and timedelta() <= observed - stamp <= timedelta(hours=2), "DIRECTORY_TIME")
    rows = {}
    for line in lines[1:-1]:
        fields = line.split("|")
        check(len(fields) == 8 and fields[0].strip() and fields[0] not in rows, "DIRECTORY_ROW")
        rows[fields[0]] = dict(zip(lines[0].split("|"), fields))
    return stamp.isoformat(), rows


def _single(parent, name):
    nodes = parent.findall(name)
    check(len(nodes) == 1 and not len(nodes[0]), "RSS_SCHEMA")
    return (nodes[0].text or "").strip()


def _halts(raw, observed):
    text = raw.decode("utf-8-sig")
    check("<!DOCTYPE" not in text and "\0" not in text, "RSS_SCHEMA")
    doc = XML.fromstring(text)
    check(doc.tag == "rss" and len(doc) == 1 and doc[0].tag == "channel", "RSS_SCHEMA")
    channel = doc[0]
    check(_single(channel, "description") == "NASDAQ Trade Halts", "RSS_ORIGIN")
    published = parsedate_to_datetime(_single(channel, "pubDate"))
    check(published.tzinfo and timedelta() <= observed - published <= timedelta(seconds=120), "RSS_TIME")
    items = channel.findall("item")
    check(str(len(items)) == _single(channel, _NS + "numItems"), "RSS_COUNT")
    halts = {}
    for item in items:
        symbol = _single(item, _NS + "IssueSymbol")
        check(symbol, "RSS_SYMBOL")
        fields = {name: _single(item, _NS + name) for name in (
            "HaltDate", "HaltTime", "ReasonCode", "ResumptionDate",
            "ResumptionQuoteTime", "ResumptionTradeTime")}
        halts.setdefault(symbol, []).append(fields)
    return published.astimezone(ET).isoformat(), halts


def _event_time(day, wall):
    fmt = "%m/%d/%Y %H:%M:%S" + (".%f" if "." in wall else "")
    return datetime.strptime(day + " " + wall, fmt).replace(tzinfo=ET)


def _halt_issue(events, published):
    if not events:
        return None
    for event in events:
        halt = _event_time(event["HaltDate"], event["HaltTime"])
        check(halt <= published and event["ReasonCode"], "HALT_TIME")
        day = event["ResumptionDate"]
        quote = event["ResumptionQuoteTime"]
        trade = event["ResumptionTradeTime"]
        if quote:
            check(_event_time(day, quote) >= halt.replace(microsecond=0), "QUOTE_BEFORE_HALT")
        if not trade:
            return "NO_TRADE_RESUMPTION"
        resume = _event_time(day, trade)
        check(resume >= halt and (not quote or resume >= _event_time(day, quote)), "RESUMPTION_ORDER")
        if resume > published:
            return "SCHEDULED_ONLY"
    return "RESUMPTION_UNCONFIRMED"


def _screen(symbol, etf, directories, events, published):
    matches = [(key, rows[symbol]) for key, rows in directories.items() if symbol in rows]
    if len(matches) != 1:
        return dict(symbol=symbol, status="unknown", issues=["LISTING_NOT_UNIQUE"])
    key, row = matches[0]
    issues = []
    if row["Test Issue"] != "N":
        issues.append("TEST_OR_UNKNOWN")
    if row["ETF"] != ("Y" if etf else "N"):
        issues.append("TYPE_MISMATCH")
    if key == "listed" and row["Financial Status"] != "N":
        issues.append("FINANCIAL_FLAG")
    venue = row.get("Exchange", row.get("Market Category"))
    if venue not in ({"Q", "G", "S"} if key == "listed" else {"N", "P", "A", "Z", "V"}):
        issues.append("UNKNOWN_VENUE")
    reason = _halt_issue(events, published)
    if reason:
        issues.append(reason)
    return dict(symbol=symbol, status="blocked" if issues else "observed", issues=issues,
                source=key, venue_code=venue, etf_flag=row["ETF"], test_flag=row["Test Issue"],
                financial_flag=row.get("Financial Status"), halt_count=len(events))


def _verify(fd, batch_id, cutoff):
    check(type(batch_id) is str and re.fullmatch("[a-f0-9]{64}", batch_id), "BATCH_ID")
    manifest = _read(fd, batch_id + ".json")
    check(digest(manifest) == batch_id, "MANIFEST_DIGEST")
    record = decode(manifest)
    batch, sources = record["batch"], record["sources"]
    sealed = instant(record["sealed_at"])
    check(re.fullmatch("[a-f0-9]{32}", batch) and sources.keys() == _PATHS.keys(), "BATCH")
    check(sealed <= cutoff, "FUTURE_BATCH")
    previous = sealed - timedelta(minutes=2)
    data = {}
    for key, path in _PATHS.items():
        info = sources[key]
        check(info["url"] == "https://" + _HOST + path, "SOURCE")
        requested, observed, stored = (instant(info[k]) for k in ("requested_at", "observed_at", "stored_at"))
        check(previous <= requested <= observed <= stored <= sealed, "REQUEST_ORDER")
        previous = stored
        raw = _read(fd, batch + "." + key)
        check(digest(raw) == info["sha256"], "SOURCE_DIGEST")
        data[key] = _halts(raw, observed) if key == "halts" else _directory(raw, key, observed)
    return record, data


def review(root: Path, batch_id: str, expected: dict[str, bool], *, as_of=None) -> dict:
    """Replay a sealed batch at an explicit cutoff. Missing evidence never clears a security."""
    try:
        check(type(expected) is dict and expected and all(
            type(k) is str and re.fullmatch("[A-Z]{1,5}", k) and type(v) is bool
            for k, v in expected.items()), "EXPECTED_TYPES")
        cutoff = instant(_now() if as_of is None else as_of)
        check(cutoff <= instant(_now()), "FUTURE_CUTOFF")
        with _vault(root) as fd:
            record, data = _verify(fd, batch_id, cutoff)
        dates = {key: pair[0] for key, pair in data.items()}
        published = instant(dates["halts"])
        check(cutoff - published <= timedelta(seconds=120)
              and all(instant(d).astimezone(ET).date() == cutoff.astimezone(ET).date()
                      for d in dates.values()), "STALE_BATCH")
        directories = {key: data[key][1] for key in _HEADERS}
        rows = [_screen(symbol, etf, directories, data["halts"][1].get(symbol, []), published)
                for symbol, etf in expected.items()]
        return dict(status="screened", batch_id=batch_id, sealed_at=record["sealed_at"],
                    generated_at=dates, sources=record["sources"], rows=rows,
                    issues=[row["symbol"] for row in rows if row["issues"]])
    except (OSError, XML.ParseError, TypeError, ValueError, OverflowError, IndexError,
            AttributeError, KeyError, RuntimeError) as exc:
        code = str(exc)
        return dict(status="unknown", rows=[], issues=[
            code if type(exc) is ValueError and re.fullmatch("[A-Z_]+", code) else "INVALID_EVIDENCE"])
