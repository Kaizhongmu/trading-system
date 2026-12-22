"""Read-only HIST-01 raw holdout. No source calls, selection by return or day credit.

audit_pair(root, *, params, expected, boundary, target, as_of) reads the complete
private short-window archive. Caller authenticates params and expected against
the same independently anchored source_run and rechecks the frozen long panel.
Pass canonical ISO session dates and an offset timestamp no later than now.

The returned private dict contains status, ready, as_of, training_end, boundary,
target, close_at by day, original scope_sha256, panel_sha256, rows and closes.
rows[symbol] retains origin, receipts (raw digest, ID, clocks and coverage),
first_available_at by required date, missing ISO dates, conflicts, issues and
selected (earliest available single receipt containing both holdout dates).
A GAP may have no missing dates if the two dates have only separate receipts.
The earliest pair must also contain the frozen training end, or the row has
NO_TRAINING_OVERLAP. Later receipts never repair this boundary. Every symbol's
raw and metadata names must pair one-to-one, even when replaying an old cutoff.
Any intersecting raw OHLCV change, future clock, identity mismatch or invalid
receipt blocks the panel as CONFLICT. Only READY emits closes[symbol][ISO date] for all three
sessions and all frozen members. Otherwise closes is empty. Receipt availability
is not provider publication time. No historical point-in-time or trading credit.
"""
from datetime import date
import os
from pathlib import Path
import re

from . import close_receipts, market_feed
from .core import canonical, check, decode, digest, instant
from .shadow_exchange import private_dir, timestamp
from .trading_clock import calendar_rows

_BAD = (ValueError, KeyError, TypeError, AttributeError, IndexError, OSError, ArithmeticError, RecursionError)
_FIELDS = {"symbol", "interval", "source", "sha256", "observed_at", "stored_at",
           "available_at", "request_seconds"}


def _scope(params, panel, boundary, target, at):
    """The caller independently authenticates the complete frozen HIST-01 panel."""
    market, sectors = params["market"], params["sectors"]
    peers = list(params.get("comparators", ()))
    proxies = {market, *sectors.values()}
    members = set(sectors) | proxies
    check(market == "SPY" and sectors and market not in sectors.values()
          and proxies.isdisjoint(sectors) and members.isdisjoint(peers)
          and len(peers) == len(set(peers)), "PAIR_UNIVERSE")
    members.update(peers)
    check(all(not market_feed._guard(s, "1d") for s in members), "PAIR_SYMBOL")
    def expanded(value):
        return value if type(value) is dict else dict.fromkeys(members, value)
    venues = expanded(params["exchange"])
    cutoffs = expanded(params["as_of"] if params.get("daily_as_of") is None
                       else params["daily_as_of"])
    for mapping in (venues, cutoffs, params["history_ids"], params["daily_ids"], panel["symbols"]):
        check(type(mapping) is dict and mapping.keys() == members, "PAIR_MEMBERS")
    available, cutoff = params["calendar_available_at"], params["as_of"]
    check(instant(available) <= instant(cutoff) <= instant(at) <= instant(timestamp())
          and all(instant(v) <= instant(cutoff) for v in cutoffs.values()), "PAIR_AS_OF")
    binding = dict(history_ids=params["history_ids"], daily_ids=params["daily_ids"],
                   daily_as_of=cutoffs, market=market, sectors=sectors, comparators=peers,
                   calendar=venues, as_of=cutoff, available=available)
    check(digest(canonical(binding)) == panel["scope_sha256"] and panel["as_of"] == cutoff
          and panel["calendar_available_at"] == available and panel["daily_as_of"] == cutoffs
          and panel["sectors"] == sectors and panel["market"] == market
          and panel["comparators"] == peers and panel["adjusted"] is False
          and panel["point_in_time"] is False and panel["eligible"] is False, "PAIR_SCOPE")
    common = panel["common"]
    end = common["end"]
    calendar = calendar_rows(date.fromisoformat(end), date.fromisoformat(target), available_at=available)
    sessions = [s for s in calendar if s["open_at"]]
    dates = [end, boundary, target]
    check([s["session_date"] for s in sessions] == dates
          and instant(sessions[0]["close_at"]) <= instant(cutoff) < instant(sessions[1]["close_at"])
          and common["calendar_version"] == sessions[0]["calendar_version"], "PAIR_DATES")
    for symbol in members:
        r = panel["symbols"][symbol]
        check(venues[symbol] in ("NYSE", "NASDAQ") and r["calendar"] == venues[symbol]
              and r["history"]["receipt_id"] == params["history_ids"][symbol]
              and r["daily"]["receipt_id"] == params["daily_ids"][symbol]
              and r["daily"]["end"] == r["history"]["end"] == end and not r["issues"]
              and r["overlap"] == r["matched"] == r["daily"]["count"] > 0,
              "PAIR_TRAINING_REFERENCE")
    return dates, {s["session_date"]: s["close_at"] for s in sessions}


def _read(root, fd, match, symbol, at, calendar_at):
    key, pin = match.groups()
    raw = market_feed._read(fd, match[0])
    check(digest(raw) == pin, "PAIR_META")
    meta = decode(raw)
    check(meta.keys() == _FIELDS and meta["symbol"] == symbol and meta["source"] == market_feed.HOST
          and meta["interval"] == "1d", "PAIR_SOURCE")
    ready = instant(meta["available_at"])
    seen, stored = instant(meta["observed_at"]), instant(meta["stored_at"])
    check(seen <= stored <= ready <= instant(timestamp()), "PAIR_CLOCK")
    if ready > at:
        return None
    data = market_feed._read(fd, key+".raw")
    check(digest(data) == meta["sha256"], "PAIR_RAW")
    bars = market_feed._parse(data, symbol, seen)
    receipt = market_feed._result(meta, match[0][:-5], bars)
    window = dict(target_session=bars[-1]["date"], calendar_available_at=calendar_at)
    # Same original bytes, calendar and exact decimal checks used by the close audit.
    info, values = close_receipts._material(receipt, root, window)
    return info, values


# A hyphen followed by a share-class letter belongs to the symbol. Do not
# treat another ticker's archive (including A-B versus A) as damage to this one.
_OWNER = re.compile(r"(?:\._?)?([A-Z]{1,5}(?:[.-][A-Z])?)-", re.IGNORECASE | re.ASCII)


def _references(root, fd, names, symbol, at, calendar_at):
    key = rf"({re.escape(symbol)}-(?:0|[1-9][0-9]*))"
    raw = re.compile(key + r"\.raw")
    metadata = re.compile(key + r"-([a-f0-9]{64})\.json")
    raw_keys, meta_keys, errors, rows = set(), set(), set(), []
    for name in names:
        owner = _OWNER.match(name)
        if not owner or owner[1].upper() != symbol:
            continue
        data = raw.fullmatch(name)
        if data:
            raw_keys.add(data[1])
            continue
        match = metadata.fullmatch(name)
        if not match:
            errors.add("INVALID_RECEIPT_NAME")
            continue
        if match[1] in meta_keys:
            errors.add("REUSED_RECEIPT_KEY")
        meta_keys.add(match[1])
        try:
            pair = _read(root, fd, match, symbol, at, calendar_at)
            if pair is not None:
                rows.append(pair)
        except _BAD:
            errors.add("INVALID_RECEIPT")
    if raw_keys - meta_keys:
        errors.add("ORPHAN_RAW")
    if meta_keys - raw_keys:
        errors.add("ORPHAN_METADATA")
    rows.sort(key=lambda pair: (instant(pair[0]["available_at"]), pair[0]["receipt_id"]))
    return rows, errors


def _symbol(root, fd, names, symbol, panel, dates, times, at):
    records, errors = _references(root, fd, names, symbol, at, panel["calendar_available_at"])
    frozen = panel["symbols"][symbol]["daily"]
    origin = frozen["receipt_id"]
    base = next((info for info, _ in records if info["receipt_id"] == origin), None)
    if base is None:
        errors.add("MISSING_FROZEN_RECEIPT")
    else:
        rebuilt = dict(count=base["bars"], start=base["first_session"], end=base["latest_session"],
                       available_at=base["available_at"], receipt_id=origin, sha256=base["sha256"])
        if (canonical(rebuilt) != canonical(frozen)
                or instant(base["available_at"]) > instant(panel["daily_as_of"][symbol])):
            errors.add("FROZEN_RECEIPT_MISMATCH")
    first, values, conflicts, refs = {}, {}, set(), []
    selected = selected_at = None
    no_overlap = False
    for info, series in records:
        relevant = [d for d in dates if d in series]
        if not relevant and info["receipt_id"] != origin:
            continue
        refs.append(info)
        if base and info["symbol_id"] != base["symbol_id"]:
            errors.add("INSTRUMENT_CHANGED")
            continue
        if info["unexpected"] or info["gaps"]:
            errors.add("SESSION_SEQUENCE")
            continue
        if any(instant(times[d]) > instant(info["observed_at"]) for d in relevant):
            errors.add("PRE_CLOSE")
            continue
        for d in relevant:
            first.setdefault(d, info["available_at"])
        for d, bar in series.items():
            if values.setdefault(d, bar) != bar:
                conflicts.add(d)
        if all(d in series for d in dates[1:]):
            ready = instant(info["available_at"])
            if selected is None:
                selected, selected_at = info["receipt_id"], ready
            if ready == selected_at and dates[0] not in series:
                no_overlap = True
    if conflicts:
        errors.add("OVERLAP_REVISED")
    missing = [d for d in dates if d not in first]
    issues = sorted(errors)
    if missing:
        issues.append("MISSING_DATES")
    elif selected is None:
        issues.append("NO_SINGLE_RECEIPT")
    if no_overlap:
        issues.append("NO_TRAINING_OVERLAP")
    row = dict(status="CONFLICT" if errors else "GAP" if issues else "READY",
               issues=issues, missing=missing, conflicts=sorted(conflicts), receipts=refs,
               first_available_at=first, origin=origin, selected=None if issues else selected)
    prices = {d: float(values[d][3]) for d in dates} if not issues else {}
    return row, prices, base["symbol_id"] if base else None


def audit_pair(root, *, params, expected, boundary, target, as_of):
    """Require external HIST-01 source authentication and a complete private short-window vault."""
    root = private_dir(Path(root))
    dates, times = _scope(params, expected, boundary, target, as_of)
    rows, closes, identities = {}, {}, {}
    with market_feed._directory(root) as fd:
        names = sorted(os.listdir(fd))
        for symbol in sorted(expected["symbols"]):
            row, prices, identity = _symbol(root, fd, names, symbol, expected, dates, times, instant(as_of))
            rows[symbol], closes[symbol] = row, prices
            if identity is not None:
                identities.setdefault(identity, []).append(symbol)
        check(sorted(os.listdir(fd)) == names, "PAIR_ARCHIVE_CHANGED")
    for group in identities.values():
        if len(group) > 1:
            for s in group:
                rows[s]["issues"].append("SHARED_INSTRUMENT_ID")
                rows[s].update(status="CONFLICT", selected=None)
    states = {row["status"] for row in rows.values()}
    status = "CONFLICT" if "CONFLICT" in states else "GAP" if "GAP" in states else "READY"
    return dict(status=status, ready=status == "READY", as_of=as_of, training_end=dates[0],
                boundary=boundary, target=target, close_at=times, scope_sha256=expected["scope_sha256"],
                panel_sha256=digest(canonical(expected)), rows=rows,
                closes=closes if status == "READY" else {}, adjusted=False,
                point_in_time=False, eligible=False, day_credit=0)
