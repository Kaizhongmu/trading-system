"""Retrospective ETF coverage only. No prices, factor, calendar credit or live route."""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
import re

from . import split_replay
from .core import ET, check, decode, instant
from .history_sample import _read_private
from .shadow_exchange import timestamp
from .split_sample import read_sample
from .trading_clock import calendar_rows

_MIN = timedelta(minutes=1)


def _coverage(minutes, start, stop):
    """Half-open ET interval. Only look up minute starts within this block."""
    expected = (stop - start) // _MIN
    observed = 0
    first = last = None
    for offset in range(expected):
        stamp = start + offset * _MIN
        if stamp in minutes:
            observed += 1
            last = stamp.isoformat()
            if first is None:
                first = last
    return dict(expected=expected, observed=observed, missing=expected - observed,
                first=first, last=last)


def _day(minutes, session, evidence):
    opening = instant(session["open_at"]).astimezone(ET)
    close = instant(session["close_at"]).astimezone(ET)
    return dict(
        pre=dict(**evidence,
                 premarket_coverage=_coverage(minutes, opening.replace(hour=4, minute=0), opening),
                 from_0830=_coverage(minutes, opening.replace(hour=8, minute=30), opening)),
        after_close=dict(**evidence, regular_coverage=_coverage(minutes, opening, close)))


def context(path: Path, pins: dict, *, symbol: str, calendar_available_at: str, as_of: str):
    """Pass independent SHA-256s for report and receipt, plus the externally selected ETF.

    path is the private evaluation root. as_of is an actual audit cutoff, never
    a historical market clock. The caller must bind symbol to the market mapping.
    Use only pre at the premarket stage. Both blocks are retrospective counts.
    """
    check(type(pins) is dict and set(pins) == {"report", "receipt"}
          and all(type(v) is str and re.fullmatch("[a-f0-9]{64}", v) for v in pins.values())
          and pins["report"] != pins["receipt"], "CONTEXT_PINS")
    check(type(symbol) is str and re.fullmatch("[A-Z]{1,5}", symbol), "CONTEXT_SYMBOL")
    check(instant(as_of) <= instant(timestamp()), "CONTEXT_FUTURE")
    report_path = path / "四档同步回放-01.json"
    samples = path / "拆股样件-01"
    report = decode(_read_private(report_path, pins["report"]))
    start = report["calendar"]["available_at"]
    verified = report["verified_at"]
    check(start == calendar_available_at and instant(start) <= instant(verified)
          <= instant(as_of), "CONTEXT_CLOCK")
    source = report["sources"].get(symbol)
    check(source and source["pin"] == pins["receipt"]
          and source["meta"]["kind"] == "etf", "CONTEXT_SCOPE")
    # Rebuild the pinned original, including skipped sessions and both venues.
    split_replay.verify(samples, report_path, pins["report"])
    sample = read_sample(samples, symbol, pins["receipt"])
    calendar = report["calendar"]
    sessions = calendar_rows(date.fromisoformat(calendar["first"]),
                             date.fromisoformat(calendar["last"]), available_at=start)
    meta = sample["meta"]
    evidence = dict(point_in_time=False, eligible=False, adjustment=meta["adjustment"],
                    received_at=meta["received_at"], stored_at=meta["stored_at"],
                    verified_at=verified)
    return {row["session_date"]: _day(sample["1min"], row, evidence)
            for row in sessions if row["session_type"] == "regular"}
