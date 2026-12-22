"""HIST-02 raw daily research only. No adjusted panel, score, or publication."""
from __future__ import annotations

from datetime import date
from typing import NamedTuple

from .baseline import _number, recent_third
from .core import check
from .observations import log_bps, range_position
from .segment_baseline import _common_moments, _segment_parameters
from .trading_clock import calendar_rows


class _Returns(NamedTuple):
    overnight: tuple
    intraday: tuple


def _window(window, calendar_available_at):
    check(type(window) in (list, tuple) and len(window) == 22
          and all(type(d) is str for d in window), "SESSION_WINDOW")
    check(list(window) == sorted(set(window)), "SESSION_SEQUENCE")
    calendar = calendar_rows(date.fromisoformat(window[0]), date.fromisoformat(window[-1]),
                             available_at=calendar_available_at)
    check(list(window) == [r["session_date"] for r in calendar if r["open_at"]], "SESSION_SEQUENCE")
    return tuple(window)


def _raw(bars, symbol, day):
    bar = bars.get(symbol, {}).get(day)
    check(type(bar) is dict and {"open", "high", "low", "close", "volume"} <= bar.keys(),
          "INCOMPLETE_PANEL")
    check(bar.get("date", day) == day and bar.get("symbol", symbol) == symbol
          and bar.get("is_gap", False) is False and bar.get("adjusted", False) is False
          and bar.get("adjustment", "raw") == "raw", "RAW_BASIS")
    check(_number(bar["low"]) > 0 and _number(bar["volume"]) > 0, "RAW_RANGE")
    for price in ("open", "close"):
        range_position(bar[price], bar["low"], bar["high"])
    return bar["open"], bar["close"]


def fit_window(bars, groups, market, sectors, window, *, calendar_available_at):
    """Fit the last 21 transitions in an independently verified 22-session raw window.

    Caller verifies source identity, raw basis, completed closes and membership.
    Only the supplied dates are inspected. Extra comparator series are not fitted.
    Return per-target estimates and precision diagnostics or fail the whole window.
    """
    window = _window(window, calendar_available_at)
    check(type(groups) is dict and groups and type(sectors) is dict and groups.keys() == sectors.keys()
          and type(bars) is dict and all(type(v) is str and v and v.strip() == v
          for v in (market, *groups, *groups.values(), *sectors.values())), "SEGMENT_SCOPE")
    proxies = set(sectors.values())
    check(market not in proxies and not set(groups).intersection(proxies | {market}), "SELF_PROXY")
    mapping = {}
    for s, g in groups.items():
        check(mapping.setdefault(g, sectors[s]) == sectors[s], "SECTOR_CONFLICT")
    universe = sorted(set(groups) | proxies | {market})
    check(all(type(bars.get(s)) is dict for s in universe), "INCOMPLETE_PANEL")
    dates = window[1:]
    recent = recent_third(dates)
    prices = {s: [_raw(bars, s, d) for d in window] for s in universe}
    rows = {}
    for i, day in enumerate(dates, 1):
        on = {s: log_bps(p[i-1][1], p[i][0]) for s, p in prices.items()}
        for s in groups:
            rows[s, day] = _Returns((on[s], on[market], on[sectors[s]]),
                                    (log_bps(*prices[s][i]),))
    result = {}
    for s in sorted(groups):
        peers = tuple(sorted(p for p in groups if p != s and groups[p] == groups[s]))
        check(peers, "NO_PEERS")
        vectors, moments = _common_moments(peers, dates, rows)
        params, precision, failure = _segment_parameters(
            rows, s, peers, dates, recent, vectors, moments, 1)
        if failure:
            raise ValueError(failure)
        result[s] = dict({k: v["estimate"] for k, v in params.items()}, peer_count=len(peers),
                         warnings=["SINGLE_PEER"] if len(peers) == 1 else [], precision=precision)
    return result
