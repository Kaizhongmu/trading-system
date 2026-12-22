"""Offline raw daily cross-check. Neither a point-in-time history nor a model input."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import re

from . import daily_history, market_feed
from .core import canonical, check, digest, instant
from .shadow_exchange import private_dir, timestamp
from .trading_clock import calendar_rows

_FIELDS = ("open", "high", "low", "close", "volume")


def _calendar(start, end, exchange, available):
    rows = calendar_rows(date.fromisoformat(start), date.fromisoformat(end),
                         available_at=available, exchange=exchange)
    return [r["session_date"] for r in rows if r["open_at"]], rows[0]["calendar_version"]


def _material(root, symbol, rid, at, exchange, available, *, long):
    if rid is None:
        return None, {}, None, []
    if long:
        receipt = daily_history.load_history(root, rid, as_of=at)
    else:
        receipt = market_feed.load_latest(symbol, "1d", root, as_of=at)
    check(receipt["status"] == "ok" and receipt["receipt_id"] == rid, "RECEIPT_UNAVAILABLE")
    check(receipt["source"] == market_feed.HOST and receipt["interval"] == "1d"
          and receipt["symbol"] == symbol and receipt["adjusted"] is False
          and receipt["adjustment"] == "raw" and instant(receipt["available_at"]) <= instant(at),
          "RECEIPT_SCOPE")
    bars = receipt["bars"]
    dates = [bar["date"] for bar in bars]
    expected, version = _calendar(dates[0], dates[-1], exchange, available)
    check(dates == sorted(set(dates)) and set(dates) <= set(expected), "INVALID_SESSIONS")
    if long:
        check(receipt["exchange"] == exchange and receipt["calendar_version"] == version
              and receipt["currency"] == "USD" and expected == dates, "HISTORY_CALENDAR")
    # Both public loaders project numbers to floats and omit symbol_id. Rebind the
    # raw bytes before comparing decimals and checking the provider's identity.
    key = receipt["request_sha256"] if long else rid.rsplit("-", 1)[0]
    with market_feed._directory(root) as fd:
        raw = market_feed._read(fd, key + ".raw")
    check(digest(raw) == receipt["sha256"], "RAW_CHANGED")
    original = [json.loads(line, parse_float=Decimal) for line in raw.splitlines()]
    check(len(original) == len(dates), "LENGTH_CHANGED")
    identity = original[0]["symbol_id"]
    check(type(identity) is int and identity > 0
          and all(type(row["symbol_id"]) is int and row["symbol_id"] == identity
                  and row["symbol"] == symbol for row in original), "INSTRUMENT_CHANGED")
    series = {d: tuple(row[f] for f in _FIELDS) for d, row in zip(dates, original)}
    info = dict(count=len(series), start=dates[0], end=dates[-1],
                available_at=receipt["available_at"], receipt_id=rid, sha256=receipt["sha256"])
    return info, series, identity, sorted(set(expected) - series.keys())


def _symbol(symbol, history_root, daily_root, hid, did, exchange, at, short_at, available):
    issues = []
    sources = {}
    for label, root, rid, cutoff in (("history", history_root, hid, at),
                                      ("daily", daily_root, did, short_at)):
        try:
            item = _material(root, symbol, rid, cutoff, exchange, available, long=label == "history")
        except (KeyError, IndexError, ValueError, TypeError, OverflowError, OSError) as exc:
            reason = str(exc)
            issues.append(label.upper() + "_" + (
                reason if isinstance(exc, ValueError) and re.fullmatch("[A-Z_]+", reason)
                else "INVALID_RECEIPT"))
            item = None, {}, None, []
        if rid is None:
            issues.append(label.upper() + "_MISSING")
        sources[label] = item
    history, left, first, _ = sources["history"]
    daily, right, second, gaps = sources["daily"]
    overlap = sorted(left.keys() & right.keys())
    revisions = {}
    if gaps:
        issues.append("DAILY_GAP")
    if history and daily:
        if first != second:
            issues.append("INSTRUMENT_CHANGED")
            overlap = []
        elif not overlap:
            issues.append("NO_OVERLAP")
        if history["end"] != daily["end"]:
            issues.append("END_MISMATCH")
        if right.keys() - left.keys():
            issues.append("DAILY_OUTSIDE_HISTORY")
    for day in overlap:
        fields = [f for f, a, b in zip(_FIELDS, left[day], right[day]) if a != b]
        if fields:
            revisions[day] = fields
    if revisions:
        issues.append("VALUE_MISMATCH")
    report = dict(calendar=exchange, history=history, daily=daily, issues=issues,
                  overlap=len(overlap), matched=len(overlap)-len(revisions),
                  gaps=gaps, differences=revisions)
    return report, set(left), set(overlap) - revisions.keys(), set(right)


def audit_history_panel(history_root, daily_root, *, history_ids, daily_ids, market, sectors,
                        exchange, as_of, calendar_available_at, daily_as_of=None, comparators=()):
    """Audit every expected member; a missing ID must be explicitly represented by None."""
    cutoff = instant(as_of)
    check(instant(calendar_available_at) <= cutoff <= instant(timestamp()), "PANEL_CLOCK")
    history_root, daily_root = private_dir(Path(history_root)), private_dir(Path(daily_root))
    check(history_root != daily_root, "PANEL_ROOTS")
    check(type(sectors) is dict and sectors and market == "SPY"
          and all(not market_feed._guard(s, "1d") for s in (*sectors, *sectors.values())),
          "PANEL_SCOPE")
    proxies = {market, *sectors.values()}
    check(not proxies.intersection(sectors) and market not in sectors.values(), "SELF_PROXY")
    check(type(comparators) in (tuple, list)
          and all(not market_feed._guard(s, "1d") for s in comparators)
          and len(set(comparators)) == len(comparators)
          and not set(comparators).intersection(set(sectors) | proxies), "PANEL_COMPARATOR")
    symbols = sorted(set(sectors) | proxies | set(comparators))
    venues = exchange if type(exchange) is dict else dict.fromkeys(symbols, exchange)
    pinned = daily_as_of if daily_as_of is not None else as_of
    times = pinned if type(pinned) is dict else dict.fromkeys(symbols, pinned)
    for scope in (history_ids, daily_ids, venues, times):
        check(type(scope) is dict and set(scope) == set(symbols), "INCOMPLETE_SCOPE")
    check(all(v in ("NYSE", "NASDAQ") for v in venues.values()), "PANEL_CALENDAR")
    check(all(instant(t) <= cutoff for t in times.values()), "DAILY_CLOCK")
    reports, histories, matched, union = {}, [], [], set()
    for s in symbols:
        report, history, same, short = _symbol(
            s, history_root, daily_root, history_ids[s], daily_ids[s], venues[s],
            as_of, times[s], calendar_available_at)
        reports[s] = report
        histories.append(history)
        matched.append(same)
        union.update(history, short)
    days, version = (_calendar(min(union), max(union), "NYSE", calendar_available_at)
                     if union else ([], None))
    # US equity session labels only. Neither calendar mapping asserts a listing venue.
    all_long = set.intersection(*histories)
    confirmed = set.intersection(*matched)
    common = dict(start=days[0] if days else None, end=days[-1] if days else None,
                  calendar_version=version, sessions=len(days), history_count=len(all_long),
                  matched_count=len(confirmed),
                  mask="".join("2" if d in confirmed else "1" if d in all_long else "0"
                               for d in days))
    binding = digest(canonical(dict(history_ids=history_ids, daily_ids=daily_ids,
                                    daily_as_of=times, market=market, sectors=sectors,
                                    comparators=comparators, calendar=venues, as_of=as_of,
                                    available=calendar_available_at)))
    return dict(as_of=as_of, calendar_available_at=calendar_available_at, daily_as_of=times.copy(),
                scope_sha256=binding, market=market, sectors=sectors.copy(), symbols=reports,
                common=common, comparators=list(comparators), adjusted=False,
                point_in_time=False, eligible=False)
