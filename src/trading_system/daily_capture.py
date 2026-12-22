"""Local daily diagnostics. Only the caller can durably preregister and deduplicate."""
from __future__ import annotations

from datetime import date
from pathlib import Path
import re

from . import market_feed
from .core import ET, canonical, check, digest, instant
from .daily_benchmark import _history, freeze_daily, reconcile_daily
from .shadow_exchange import private_dir, timestamp
from .trading_clock import calendar_rows

_VERSION = "LIVE-01-daily-capture-1"
_FAILURES = (ValueError, TypeError, KeyError, OverflowError, OSError)


def _pin(value):
    return digest(canonical(value))


def _plan(codes, exchange, target, market, calendar_available_at, stamp):
    check(type(codes) in (tuple, list) and codes
          and all(type(c) is str and re.fullmatch(r"[A-Z]{1,5}(?:[.-][A-Z])?", c)
                  for c in codes)
          and len(set(codes)) == len(codes), "CAPTURE_CODES")
    check(market in (None, "SPY") and market not in codes, "CAPTURE_PROXY")
    venues = dict.fromkeys(codes, exchange) if type(exchange) is str else exchange
    check(type(venues) is dict and set(venues) == set(codes)
          and all(x in ("NYSE", "NASDAQ") for x in venues.values()), "CAPTURE_EXCHANGE")
    now = instant(stamp)
    check(instant(calendar_available_at) <= now, "FUTURE_CALENDAR")
    scheduled = date.fromisoformat(target)
    session, = calendar_rows(scheduled, scheduled, available_at=calendar_available_at)
    check(target == scheduled.isoformat() and session["open_at"]
          and now < instant(session["open_at"]), "TARGET_NOT_FUTURE")
    # A weekend/holiday links directly to the next open. During an open session
    # the next target may be planned even if today's close is still unavailable.
    today = now.astimezone(ET).date()
    live, = calendar_rows(today, today, available_at=calendar_available_at)
    adjacent = (live["session_date"] if live["open_at"] and now < instant(live["open_at"])
                else live["next_session"])
    check(target == adjacent, "NONADJACENT_TARGET")
    return dict(version=_VERSION, phase="freeze", codes=list(codes), exchange=venues.copy(),
                target=target, open_at=session["open_at"], close_at=session["close_at"],
                market=market, calendar_available_at=calendar_available_at,
                calendar_version=session["calendar_version"], as_of=stamp,
                day_credit=0, eligible=False)


def _failure(exc):
    reason = str(exc)
    return reason if isinstance(exc, ValueError) and re.fullmatch("[A-Z_0-9]{1,60}", reason) else "INVALID_RECEIPT"


def _load(root, symbol, stamp):
    receipt = market_feed.load_latest(symbol, "1d", root, as_of=stamp)
    if receipt.get("status") != "ok":
        raise ValueError(receipt.get("error") or "NO_RECEIPT")
    return receipt


def _proxy(root, plan):
    if plan["market"] is None:
        return None, "NO_PROXY_SELECTED"
    try:
        proxy = _load(root, plan["market"], plan["as_of"])
        _history(proxy, plan["market"], plan["as_of"], plan["calendar_available_at"],
                 "NYSE", "etf")
        return proxy, None
    except _FAILURES as exc:
        return None, _failure(exc)


def _entry(plan, symbol, reason, result=None):
    return dict(status="gap" if reason else "ok", reason=reason, result=result,
                day_key=_pin(["daily-raw", plan["target"], symbol]))


def _freeze_one(root, plan, symbol, proxy):
    try:
        receipt = _load(root, symbol, plan["as_of"])
        frozen = freeze_daily(receipt, symbol=symbol, as_of=plan["as_of"],
                              target=plan["target"], exchange=plan["exchange"][symbol],
                              calendar_available_at=plan["calendar_available_at"], market=proxy)
        reason = "MISSING_PREVIOUS_CLOSE" if frozen["previous_close"] is None else None
        return _entry(plan, symbol, reason, frozen)
    except _FAILURES as exc:
        return _entry(plan, symbol, _failure(exc))


def capture_daily(root, *, codes, exchange, target, market, calendar_available_at):
    """Snapshot the most recent available receipts. No caller-supplied runtime clock."""
    root = private_dir(Path(root))
    plan = _plan(codes, exchange, target, market, calendar_available_at, timestamp())
    proxy, issue = _proxy(root, plan)
    entries = {code: _freeze_one(root, plan, code, proxy) for code in plan["codes"]}
    finished = timestamp()
    check(instant(plan["as_of"]) <= instant(finished) < instant(plan["open_at"]),
          "CAPTURE_CLOCK")
    return dict(plan, entries=entries, market_issue=issue, finished_at=finished)


def _mature_one(root, plan, symbol, prior, proxy, stamp):
    try:
        check(_pin(_freeze_one(root, plan, symbol, proxy)) == _pin(prior), "CAPTURE_REPLAY")
        frozen = prior["result"]
        if frozen is None:
            return _entry(plan, symbol, prior["reason"])
        outcome = _load(root, symbol, stamp)
        result = reconcile_daily(frozen, outcome, as_of=stamp, frozen_sha256=_pin(frozen))
        reason = prior["reason"]
        if not result["mature"]:
            reason = result["issues"][-1]
        return _entry(plan, symbol, reason, result)
    except _FAILURES as exc:
        return _entry(plan, symbol, _failure(exc))


def mature_daily(root, *, frozen, frozen_sha256):
    """Caller supplies an independently preserved batch digest and its exact packet."""
    stamp = timestamp()
    check(type(frozen) is dict and _pin(frozen) == frozen_sha256, "CAPTURE_CHANGED")
    root = private_dir(Path(root))
    plan = _plan(frozen["codes"], frozen["exchange"], frozen["target"], frozen["market"],
                 frozen["calendar_available_at"], frozen["as_of"])
    check(set(frozen) == set(plan) | {"entries", "market_issue", "finished_at"}
          and _pin({k: frozen[k] for k in plan}) == _pin(plan)
          and set(frozen["entries"]) == set(plan["codes"]), "CAPTURE_SCOPE")
    check(instant(plan["as_of"]) <= instant(frozen["finished_at"])
          < instant(plan["open_at"]) <= instant(stamp), "MATURITY_CLOCK")
    proxy, issue = _proxy(root, plan)
    check(issue == frozen["market_issue"], "PROXY_REPLAY")
    entries = {code: _mature_one(root, plan, code, frozen["entries"][code], proxy, stamp)
               for code in plan["codes"]}
    finished = timestamp()
    check(instant(stamp) <= instant(finished), "MATURITY_CLOCK")
    return dict(plan, phase="reconcile", as_of=stamp, finished_at=finished, entries=entries,
                market_issue=issue, frozen_sha256=frozen_sha256)
