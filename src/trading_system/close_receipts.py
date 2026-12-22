"""Audit one sealed, post-close desktop refresh. No fetch, mutation or day credit."""
from datetime import date
from decimal import Decimal
import json
from math import isfinite
from pathlib import Path
import re

from . import desk_inputs, market_feed, refresh_sources
from .core import ET, canonical, check, digest, instant
from .shadow_exchange import timestamp
from .trading_clock import calendar_rows

_FIELDS = ("open", "high", "low", "close", "volume")
_STOPS = {"HTTP_429", "HTTP_401", "HTTP_403", "TLS_CERTIFICATE", "NETWORK", "STORAGE"}
_STATES = ("arrived", "cached", "stale", "failed", "suspended", "not_attempted", "invalid")


def _session(day, available):
    d = date.fromisoformat(day)
    row, = calendar_rows(d, d, available_at=available)
    check(row["open_at"] and row["session_date"] == day, "CLOSE_SESSION")
    return row


def _window(report, available, stamp):
    day = _session(report["target_session"], available)
    following = _session(day["next_session"], available)
    gate = instant(day["close_at"]).astimezone(ET).replace(hour=16).isoformat()
    check(instant(available) <= instant(report["started_at"])
          and instant(day["close_at"]) <= instant(gate) <= instant(report["started_at"])
          <= instant(report["finished_at"]) <= instant(stamp) < instant(following["open_at"]),
          "CLOSE_WINDOW")
    return dict(target_session=day["session_date"], session_type=day["session_type"],
                close_at=day["close_at"], earliest_fetch_at=gate, next_open_at=following["open_at"],
                calendar_available_at=available, calendar_version=day["calendar_version"])


def _material(receipt, prices, window):
    """Rebind original bytes. Decimal comparison preserves changes below float resolution."""
    if receipt["status"] != "ok":
        check(receipt["error"] in ("NO_RECEIPT", "INVALID_ARCHIVE"), "CLOSE_ARCHIVE")
        return None, {}
    rid = receipt["receipt_id"]
    seconds = receipt["request_seconds"]
    check(type(seconds) in (int, float) and isfinite(seconds) and seconds >= 0
          and receipt["adjusted"] is False and receipt["adjustment"] == "raw"
          and receipt["published_at"] is None, "CLOSE_RECEIPT")
    with market_feed._directory(prices) as fd:
        raw = market_feed._read(fd, rid.rsplit("-", 1)[0] + ".raw")
    check(digest(raw) == receipt["sha256"], "CLOSE_RAW")
    original = [json.loads(line, parse_float=Decimal) for line in raw.splitlines()]
    dates = [bar["date"] for bar in receipt["bars"]]
    check(len(dates) == len(original), "CLOSE_LENGTH")
    identity = original[0].get("symbol_id")
    check(type(identity) is int and identity > 0 and all(
        type(r.get("symbol_id")) is int and r["symbol_id"] == identity for r in original),
        "CLOSE_INSTRUMENT")
    days = calendar_rows(date.fromisoformat(dates[0]), date.fromisoformat(window["target_session"]),
                         available_at=window["calendar_available_at"])
    sessions = [d["session_date"] for d in days if d["open_at"]]
    unexpected = sorted(set(dates) - set(sessions))
    gaps = sorted(d for d in sessions if d <= dates[-1] and d not in dates)
    lag = sum(d > dates[-1] for d in sessions) if not unexpected else None
    info = {k: receipt[k] for k in ("receipt_id", "sha256", "observed_at", "stored_at",
                                    "available_at", "request_seconds")}
    info.update(symbol_id=identity, first_session=dates[0], latest_session=dates[-1],
                bars=len(dates), lag_sessions=lag, gaps=gaps, unexpected=unexpected)
    return info, {d: tuple(r[k] for k in _FIELDS) for d, r in zip(dates, original)}


def _compare(old, new, previous, current):
    if not old or not new or old["symbol_id"] != new["symbol_id"]:
        return None, None
    overlap = sorted(previous.keys() & current.keys())
    changed = {}
    for day in overlap:
        names = [k for k, a, b in zip(_FIELDS, previous[day], current[day]) if a != b]
        if names:
            changed[day] = names
    return len(overlap), changed


def _row(symbol, kind, report, prices, days, window, stopped):
    row = report["daily"][symbol]
    start, finish = report["started_at"], report["finished_at"]
    before = market_feed.load_latest(symbol, "1d", prices, as_of=start)
    after = market_feed.load_latest(symbol, "1d", prices, as_of=finish)
    initial = refresh_sources._issue(before, days)
    eligible = initial in ("NO_RECEIPT", "TARGET_MISSING", "DAILY_GAP")
    attempted = eligible and not stopped
    old, previous = _material(before, prices, window)
    fresh = attempted and row["receipt_id"] is not None
    new, current = None, {}
    if fresh:
        new, current = _material(after, prices, window)
        check(new and instant(start) <= instant(new["observed_at"])
              and instant(start) < instant(new["available_at"]) <= instant(finish), "CLOSE_BATCH")
        chosen = after
        error = refresh_sources._issue(chosen, days)
        status = "stale" if error == "TARGET_MISSING" else "arrived"
    else:
        check(canonical(before) == canonical(after), "CLOSE_CACHE_CHANGED")
        if attempted:
            # A failed fetch did not return the original cache to _daily.
            error = row["error"]
            check(type(error) is str and (error in _STOPS | {"OVERSIZE", "INVALID_DATA"}
                  or re.fullmatch(r"HTTP_[1-5][0-9]{2}", error) and error != "HTTP_200"),
                  "CLOSE_FAILURE")
            chosen, status = {"bars": []}, "failed"
        else:
            chosen = before
            error = "SOURCE_SUSPENDED" if eligible and stopped else initial
            status = "suspended" if error == "SOURCE_SUSPENDED" else "not_attempted"
            if error is None:
                new, status = old, "cached"
    expected = dict(status="unknown" if error else "ok", error=error, cache_issue=initial,
                    attempted=attempted, source=market_feed.HOST, timeout_seconds=15,
                    request_seconds=chosen.get("request_seconds"), receipt_id=chosen.get("receipt_id"),
                    latest_session=chosen["bars"][-1]["date"] if chosen["bars"] else None,
                    available_at=chosen.get("available_at"))
    check(canonical(row) == canonical(expected), "CLOSE_BINDING")
    overlap, differences = _compare(old, new, previous, current) if fresh else (None, None)
    issues = []
    if new:
        if new["unexpected"] or new["gaps"] or error == "DAILY_GAP":
            issues.append("SESSION_SEQUENCE")
        if old and old["symbol_id"] != new["symbol_id"]:
            issues.append("INSTRUMENT_CHANGED")
        if issues:
            status = "invalid"
        if old and new["latest_session"] < old["latest_session"]:
            issues.append("WINDOW_REGRESSED")
        if differences:
            issues.append("OVERLAP_REVISED")
    return dict(kind=kind, status=status, error=error, cache_issue=initial, attempted=attempted,
                previous=old, receipt=new, overlap=overlap, differences=differences,
                latest_session=new["latest_session"] if new else None,
                lag_sessions=new["lag_sessions"] if new else None, issues=issues)


def _screen(directory):
    check(directory["status"] in ("screened", "unknown")
          and type(directory["issues"]) is list, "CLOSE_SCREEN")
    return dict(status=directory["status"], sha256=digest(canonical(directory)),
                resolved=directory["status"] == "screened" and not directory["issues"])


def audit_close(path, *, pin, calendar_available_at, observed_at=None):
    """Use observed_at only to replay an externally sealed historical cutoff."""
    now = timestamp()
    stamp = now if observed_at is None else observed_at
    check(instant(stamp) <= instant(now), "CLOSE_FUTURE")
    # load_plan binds the refresh to its original file, universe, session and directory.
    data = desk_inputs.load_plan(Path(path), pin, stamp)
    report = data["refresh"]
    check(report is not None, "CLOSE_REFRESH_REQUIRED")
    window = _window(report, calendar_available_at, stamp)
    days = refresh_sources._sessions(report["started_at"], window["calendar_version"])
    rows, stopped = {}, False
    for symbol in sorted(report["daily"]):
        kind = "equity" if symbol in data["groups"] else "etf"
        row = _row(symbol, kind, report, data["prices"], days, window, stopped)
        rows[symbol] = row
        stopped |= row["attempted"] and row["error"] in _STOPS
    counts = {k: sum(r["status"] == k for r in rows.values()) for k in _STATES}
    check(sum(counts.values()) == len(rows), "CLOSE_COUNTS")
    counts.update(total=len(rows), attempted=sum(r["attempted"] for r in rows.values()),
                  with_revisions=sum(bool(r["differences"]) for r in rows.values()))
    directory = _screen(report["directory"])
    expected_issues = []
    if any(r["error"] for r in rows.values()):
        expected_issues.append("DAILY_INCOMPLETE")
    if not directory["resolved"]:
        expected_issues.append("DIRECTORY_UNRESOLVED")
    check(report["issues"] == expected_issues, "CLOSE_ISSUES")
    if observed_at is None:
        check(instant(stamp) <= instant(timestamp()) < instant(window["next_open_at"]), "CLOSE_CLOCK")
    return dict(**window, observed_at=stamp, started_at=report["started_at"],
                finished_at=report["finished_at"], plan_pin=pin, origin_pin=report["origin"][1],
                source=market_feed.HOST, interval="1d", adjusted=False, published_at=None,
                directory=directory,
                counts=counts, rows=rows, eligible=False, day_credit=0)
