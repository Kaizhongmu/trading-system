"""Point-in-time, no-key provider discovery. No quote request or follow-on URLs."""
from __future__ import annotations

from datetime import timedelta
import http.client
from math import isfinite
import re
from pathlib import Path
import time

from . import live_book, market_feed
from .core import ET, canonical, check, decode, digest, instant
from .shadow_exchange import private_dir, private_read, store_new, timestamp
from .trading_clock import calendar_rows

_LIMIT = 128 * 1024
_TIMEOUT = 15
_ROUTE = "/api/v1/stocks/us/"
# Reviewed public tariff notice, independent of the symbol, not a data or authentication token.
_NOTICE = ("d0bc2acb0ad688d6977f96b5eeb8bca4"
           "39088cf2f5115edeb7a1fac1aeebf3e7")


def _pin(value):
    check(type(value) is str and re.fullmatch(r"[a-f0-9]{64}", value), "DISCOVERY_PIN")
    return value


def _scope(source):
    params = source["data"]["params"]
    market = params["market"]
    check(type(params["daily_ids"]) is dict and type(params["history_ids"]) is dict
          and type(params["sectors"]) is dict and type(params.get("comparators", [])) is list
          and set(params["daily_ids"]) == {market, *params["sectors"],
                 *params["sectors"].values(), *params.get("comparators", [])}, "DISCOVERY_SCOPE")
    symbols = [market, *sorted(set(params["daily_ids"]) - {market})]
    check(source["kind"] == "source_run" and market in params["daily_ids"]
          and set(symbols) == set(params["history_ids"])
          and all(market_feed._guard(s, "1d") is None for s in symbols), "DISCOVERY_SCOPE")
    return symbols, digest(canonical(source))


def _call(symbol, scope, now):
    return dict(started_at=now, host=market_feed.HOST, path=_ROUTE+symbol,
                purpose="PUBLIC_METADATA_ONLY", source_scope=scope)


def _read_one(symbol):
    conn = http.client.HTTPSConnection(market_feed.HOST, timeout=_TIMEOUT)
    try:
        conn.request("GET", _ROUTE + symbol, headers={"Accept": "application/json"})
        reply = conn.getresponse()
        raw = reply.read(_LIMIT + 1)
        if not 0 < len(raw) <= _LIMIT:
            return "BAD_SIZE", None
        return reply.status, raw
    except (http.client.HTTPException, OSError):
        return "NETWORK", None
    finally:
        conn.close()

def _frame(payload, name):
    frames = payload["bars"]["timeframes"]
    records = [f for f in frames if f["timeframe"] == name and f.get("feed") == "consolidated"]
    check(type(frames) is list and len(records) == 1
          and records[0]["venue"] == "US consolidated tape", "CATALOG_FEED")
    return records[0]


def _detail(payload, symbol, observed):
    check(payload["dataset"] == "stocks/us" and payload["ticker"] == symbol
          and payload["currency"] == "USD" and payload["contract"]["asset_class"] == "us_equity"
          and digest(payload["billing"].strip().encode("utf-8")) == _NOTICE, "CATALOG_SCOPE")
    minute, daily = _frame(payload, "1m"), _frame(payload, "1d")
    first = instant(daily["first"]).astimezone(ET)
    local = instant(daily["last"]).astimezone(ET)
    end = instant(observed)
    check(daily["derived_from"] == "1m" and first <= local <= end
          and all(t == t.replace(hour=0, minute=0, second=0, microsecond=0)
                  and t.weekday() < 5 for t in (first, local)), "CATALOG_DATE")
    sessions = calendar_rows(local.date(), end.astimezone(ET).date(), available_at=observed)
    closed = [r for r in sessions if r["close_at"] and instant(r["close_at"]) <= end]
    check(closed and closed[0]["session_date"] == local.date().isoformat(), "CATALOG_SESSION")
    label, updated = instant(minute["last"]), instant(minute["updated"])
    check(instant(minute["first"]) <= label <= updated <= end
          and instant(closed[0]["close_at"]) <= updated
          and instant(daily["updated"]) == updated
          and label + timedelta(minutes=1) >= instant(closed[0]["close_at"]), "CATALOG_CLOCK")
    latest = payload["freshness"].get("updated")
    if latest is not None:
        check(instant(latest) <= end, "CATALOG_FRESHNESS")
    upcoming = payload["freshness"].get("next_refresh")
    if upcoming is not None:
        instant(upcoming)
    return dict(last_daily=local.date().isoformat(), expected_daily=closed[-1]["session_date"],
                lag_sessions=len(closed)-1, last_minute_label=minute["last"],
                feed_updated=minute["updated"], catalog_updated=latest, next_refresh_estimate=upcoming,
                estimate_elapsed=instant(upcoming) <= end if upcoming is not None else None)


def _parse(raw, symbol, observed):
    try:
        return _detail(decode(raw), symbol, observed)
    except (TypeError, ValueError, KeyError, IndexError, ArithmeticError, AttributeError,
            RecursionError):
        return None


def _clocks(start, seen, seconds):
    check(instant(start) <= instant(seen) and type(seconds) in (int, float)
          and isfinite(seconds) and seconds >= 0, "DISCOVERY_CLOCK")


def capture(folder, *, book, anchor):
    """Once per symbol from a pinned source_run. Stop the batch on a failed or changed reply."""
    rows = live_book.read(book, anchor=anchor)
    source = next((r for r in reversed(rows) if r["kind"] == "source_run"), None)
    check(source is not None, "DISCOVERY_NO_SOURCE")
    names, scope = _scope(source)
    folder = private_dir(Path(folder), create=True)
    pins = []
    prior = rows[-1]["recorded_at"]
    for index, name in enumerate(names, 1):
        prefix = f"{index:02}"
        req = _call(name, scope, timestamp())
        check(instant(prior) <= instant(req["started_at"]), "DISCOVERY_CLOCK")
        request_pin = store_new(folder / (prefix+".req"), canonical(req))
        start = time.monotonic()
        status, raw = _read_one(name)
        seen = timestamp()
        pin = store_new(folder / (prefix+".raw"), raw) if raw else None
        meta = dict(status=status, observed_at=seen, sha256=pin, request_pin=request_pin,
                    elapsed_seconds=time.monotonic()-start)
        pins.append(store_new(folder / (prefix+".json"), canonical(meta)))
        _clocks(req["started_at"], seen, meta["elapsed_seconds"])
        prior = seen
        if status != 200 or _parse(raw, name, seen) is None:
            break
    summary = dict(pins=pins, source_scope=scope, finished_at=timestamp())
    check(instant(prior) <= instant(summary["finished_at"]), "DISCOVERY_CLOCK")
    return store_new(folder / "batch.json", canonical(summary))


def _read(folder, number, key, symbol, scope, prior, end):
    prefix = f"{number:02}"
    entry = decode(private_read(folder / (prefix+".json"), _pin(key)))
    request = decode(private_read(folder / (prefix+".req"), _pin(entry["request_pin"])))
    start, seen = request["started_at"], entry["observed_at"]
    check(canonical(request) == canonical(_call(symbol, scope, start))
          and instant(prior) <= instant(start) <= instant(seen) <= instant(end), "DISCOVERY_CLOCK")
    seconds = entry["elapsed_seconds"]
    _clocks(start, seen, seconds)
    check(set(entry) == {"status", "observed_at", "sha256", "request_pin", "elapsed_seconds"},
          "DISCOVERY_FORMAT")
    status = entry["status"]
    extra = {prefix+".json", prefix+".req"}
    info = None
    if type(status) is int:
        check(100 <= status < 600, "DISCOVERY_CODE")
        raw = private_read(folder / (prefix+".raw"), _pin(entry["sha256"]))
        check(0 < len(raw) <= _LIMIT and digest(raw) == entry["sha256"], "DISCOVERY_BODY")
        extra.add(prefix+".raw")
        if status == 200:
            info = _parse(raw, symbol, seen)
    else:
        check(status in ("NETWORK", "BAD_SIZE") and entry["sha256"] is None, "DISCOVERY_CODE")
    state = "catalog" if info else ("invalid" if status == 200 else "failed")
    return dict(status=state, response=status, started_at=start, observed_at=seen,
                elapsed_seconds=seconds, detail=info), extra


def verify(folder, *, pin, source):
    """The external operator checks the scope against a live-book anchor, and retains the pin."""
    names, scope = _scope(source)
    folder = private_dir(Path(folder))
    batch = decode(private_read(folder/"batch.json", _pin(pin)))
    end, pins = batch["finished_at"], batch["pins"]
    check(set(batch) == {"pins", "source_scope", "finished_at"} and batch["source_scope"] == scope
          and type(pins) is list and 0 < len(pins) <= len(names)
          and instant(end) <= instant(timestamp()), "DISCOVERY_BATCH")
    previous, files, reports = source["recorded_at"], {"batch.json"}, {}
    halted = False
    for i, name in enumerate(names):
        if halted:
            check(i >= len(pins), "DISCOVERY_HALT")
            reports[name] = dict(status="not_requested", response=None, observed_at=None,
                                 started_at=None, elapsed_seconds=None, detail=None)
            continue
        check(i < len(pins), "DISCOVERY_INCOMPLETE")
        row, extra = _read(folder, i+1, pins[i], name, scope, previous, end)
        previous = row["observed_at"]
        halted = row["status"] != "catalog"
        reports[name] = row
        files.update(extra)
    check(files == {f.name for f in folder.iterdir()}, "DISCOVERY_FILES")
    counts = {k: sum(row["status"] == k for row in reports.values())
              for k in ("catalog", "invalid", "failed", "not_requested")}
    return dict(source_scope=scope, batch_pin=pin, finished_at=end, counts=counts, rows=reports,
                received_bars=0, published_at=None, realtime=False, day_credit=0)


def reconcile(folder, *, pin, source, prices):
    """Compare as-of receipts from the same provider, without fetching a replacement."""
    report = verify(folder, pin=pin, source=source)
    prices = private_dir(Path(prices))
    for symbol, row in report["rows"].items():
        row.update(cache_state="unavailable", daily_receipt=None, daily_session=None)
        if row["status"] != "catalog":
            continue
        item = market_feed.load_latest(symbol, "1d", prices, as_of=row["observed_at"])
        if item["status"] != "ok":
            continue
        check(item["source"] == market_feed.HOST and item["symbol"] == symbol
              and item["adjustment"] == "raw" and item["adjusted"] is False
              and instant(item["available_at"]) <= instant(row["observed_at"]), "CATALOG_CACHE")
        local = item["bars"][-1]["date"]
        declared = row["detail"]["last_daily"]
        state = "same_date" if local == declared else (
            "cache_behind" if local < declared else "catalog_behind")
        row.update(cache_state=state, daily_receipt=item["receipt_id"], daily_session=local)
    report["compared"] = {k: sum(r["cache_state"] == k for r in report["rows"].values())
                          for k in ("same_date", "cache_behind", "catalog_behind", "unavailable")}
    return report
