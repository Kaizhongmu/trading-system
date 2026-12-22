"""LIVE-01 deterministic daily controls. Raw desk receipts never confer day credit."""
from __future__ import annotations

from datetime import date
from math import isfinite
import re

from .calibration import log_score
from .closed_session import market_rows
from .core import canonical, check, digest, instant
from .observations import log_bps
from .trading_clock import calendar_rows

_NAMES = ("zero_return", "previous_volatility", "market_beta")
_ENDS = ("open", "close")
_VERSION = "LIVE-01-daily-raw-1"


def _pin(obj):
    return digest(canonical(obj))


def _day(value):
    day = date.fromisoformat(value)
    check(value == day.isoformat(), "SESSION_DATE")
    return day


def _history(receipt, symbol, as_of, available, exchange, kind):
    # Raw byte and metadata hashes are verified by market_feed.load_latest upstream.
    check(receipt.get("symbol") == symbol and receipt.get("status") == "ok"
          and receipt.get("bars") and receipt.get("error") is None, "BENCHMARK_RECEIPT")
    check(re.fullmatch("[0-9a-f]{64}", receipt.get("sha256", ""))
          and re.fullmatch(re.escape(symbol) + "-[0-9]+-[0-9a-f]{64}", receipt["receipt_id"]),
          "BENCHMARK_PIN")
    bars = receipt["bars"]
    check(len(bars) <= 100 and all(set(b) == {"date", "open", "high", "low", "close", "volume"}
                                    for b in bars), "BENCHMARK_FIELDS")
    check(not {"currency", "price_basis", "adjustment_version", "halt_status",
               "venue_scope", "corporate_action_as_of"}.intersection(receipt), "BENCHMARK_BASIS")
    calendar = calendar_rows(_day(bars[0]["date"]), _day(bars[-1]["date"]),
                             available_at=available, exchange=exchange)
    mapped = market_rows(receipt, calendar, kind=kind, as_of=as_of)
    check(all(min(b[x] for x in _ENDS + ("low", "high")) > 0 for b in mapped),
          "NONPOSITIVE_PRICE")
    proof = dict(symbol=symbol, receipt_id=receipt["receipt_id"], sha256=receipt["sha256"],
                 receipt_digest=_pin(receipt), available_at=receipt["available_at"],
                 last_session=bars[-1]["date"], first_session=bars[0]["date"], count=len(bars))
    return {b["date"]: b for b in bars}, proof


def _proof(item, scope, kind, fields, as_of, earliest, verified):
    """Require an externally reviewed, pre-cutoff input. No inferred scale."""
    check(type(item) is dict and set(item) == set(scope) | set(fields) | {"kind", "available_at"}
          and item["kind"] == kind and all(item[k] == v for k, v in scope.items()),
          "CONTROL_SCOPE")
    check(instant(earliest) <= instant(item["available_at"]) <= instant(as_of), "CONTROL_CLOCK")
    check(_pin(item) in verified, "UNREVIEWED_CONTROL")
    check(all(type(item[k]) in (int, float) and isfinite(item[k]) for k in fields),
          "CONTROL_VALUE")


def _controls(scope, inputs, sigmas, market, market_forecast, verified, as_of):
    result = {}
    for name in _NAMES:
        point = 0. if name == "zero_return" else None
        issues = []
        sigma = sigmas.get(name)
        refs = {}
        if sigma is not None:
            _proof(sigma, dict(scope, benchmark=name), "sigma_bps", ("value",),
                   as_of, inputs["available_at"], verified)
            check(sigma["value"] > 0, "CONTROL_SIGMA")
            refs["sigma"] = _pin(sigma)
            if name == "previous_volatility":
                point = 0.
        else:
            issues.append("MISSING_SIGMA")
        if name == "market_beta":
            if (market is None or market["last_session"] != scope["previous_session"]
                    or market["count"] < 2):
                issues.append("MISSING_MARKET_HISTORY")
            if market_forecast is None:
                issues.append("MISSING_MARKET_FORECAST")
            else:
                check("MISSING_MARKET_HISTORY" not in issues, "MARKET_HISTORY")
                extra = dict(scope, market_digest=market["receipt_digest"], proxy="SPY")
                ready = max((inputs["available_at"], market["available_at"]), key=instant)
                _proof(market_forecast, extra, "preopen_market_forecast",
                       ("beta", "expected_market_bps"), as_of, ready, verified)
                point = market_forecast["beta"] * market_forecast["expected_market_bps"]
                check(isfinite(point), "MARKET_POINT")
                refs["market_forecast"] = _pin(market_forecast)
        result[name] = dict(mean_bps=point, sigma_bps=sigma["value"] if sigma else None,
                            issues=issues, evidence=refs)
    return result


def freeze_daily(receipt, *, symbol, target, as_of, calendar_available_at,
                 market=None, market_forecast=None, sigmas=None, exchange="NYSE",
                 verified_inputs=frozenset()):
    """Freeze before target open. Optional inputs are independently verified by digest."""
    check(re.fullmatch(r"[A-Z]{1,5}(?:[.-][A-Z])?", symbol), "BENCHMARK_SYMBOL")
    target_day = _day(target)
    session, = calendar_rows(target_day, target_day, available_at=calendar_available_at,
                             exchange=exchange)
    check(session["open_at"] and instant(calendar_available_at) <= instant(as_of)
          < instant(session["open_at"]), "BENCHMARK_CLOCK")
    previous = session["previous_session"]
    bars, source = _history(receipt, symbol, as_of, calendar_available_at, exchange, "equity")
    check(source["last_session"] <= previous, "FUTURE_DATA")
    issues = ["RAW_UNADJUSTED", "HALT_STATUS_UNKNOWN", "VENUE_UNKNOWN"]
    anchor = bars.get(previous)
    if anchor is None:
        issues.append("MISSING_PREVIOUS_CLOSE")
    proxy = None
    if market is not None:
        check(symbol != "SPY", "SELF_PROXY")
        _, proxy = _history(market, "SPY", as_of, calendar_available_at, "NYSE", "etf")
        check(proxy["last_session"] <= previous, "FUTURE_MARKET")
    sigmas = {} if sigmas is None else sigmas
    market_forecast = {} if market_forecast is None else market_forecast
    check(type(sigmas) is dict and type(market_forecast) is dict
          and set(sigmas) | set(market_forecast) <= set(_ENDS)
          and all(type(v) is dict and set(v) <= set(_NAMES) for v in sigmas.values())
          and isinstance(verified_inputs, (set, frozenset)), "CONTROL_KEYS")
    if market_forecast:
        check(proxy and proxy["first_session"] == source["first_session"],
              "UNALIGNED_MARKET_HISTORY")
    if sigmas or market_forecast:
        check(anchor and len(bars) >= 2, "MISSING_HISTORY")
    horizons = {}
    for end in _ENDS:
        scope = dict(symbol=symbol, previous_session=previous, target=target, horizon=end,
                     receipt_digest=source["receipt_digest"], price_basis="raw", currency="USD")
        horizons[end] = _controls(scope, source, sigmas.get(end, {}), proxy,
                                  market_forecast.get(end), verified_inputs, as_of)
    return dict(version=_VERSION, symbol=symbol, target=target, as_of=as_of,
                previous_session=previous, previous_close=anchor["close"] if anchor else None,
                previous_bar_digest=_pin(anchor) if anchor else None, session=session,
                source=source, market=proxy, horizons=horizons, issues=issues, eligible=False,
                price_basis="raw", currency="USD", mode="diagnostic")


def reconcile_daily(frozen, receipt, *, as_of, frozen_sha256):
    """Compare a separately pinned preregistration to a later full-day receipt."""
    check(_pin(frozen) == frozen_sha256 and frozen["version"] == _VERSION, "FROZEN_CHANGED")
    session = frozen["session"]
    target, previous = frozen["target"], frozen["previous_session"]
    expected, = calendar_rows(_day(target), _day(target), available_at=session["available_at"],
                              exchange=session["exchange"])
    check(session == expected and session["previous_session"] == previous
          and instant(frozen["as_of"]) < instant(session["open_at"]) <= instant(as_of),
          "RECONCILIATION_CLOCK")
    bars, source = _history(receipt, frozen["symbol"], as_of, session["available_at"],
                            session["exchange"], "equity")
    prior = frozen["source"]
    check(source["receipt_id"] != prior["receipt_id"]
          or source["receipt_digest"] == prior["receipt_digest"], "RECEIPT_CONFLICT")
    issues = list(frozen["issues"])
    mature = target in bars and previous in bars
    if target not in bars:
        issues.append("MISSING_TARGET_BAR")
    if previous not in bars:
        issues.append("MISSING_OUTCOME_ANCHOR")
    if previous in bars and frozen["previous_bar_digest"] is not None:
        check(_pin(bars[previous]) == frozen["previous_bar_digest"], "PREVIOUS_BAR_REVISED")
    horizons = {}
    for end in _ENDS:
        actual = log_bps(bars[previous]["close"], bars[target][end]) if mature else None
        row = dict(actual_bps=actual)
        for name in _NAMES:
            control = frozen["horizons"][end][name]
            point, sigma = control["mean_bps"], control["sigma_bps"]
            residual = actual - point if mature and point is not None else None
            row[name] = dict(**control, residual_bps=residual,
                             absolute_error_bps=abs(residual) if residual is not None else None,
                             squared_error_bps2=residual**2 if residual is not None else None,
                             log_score=log_score(actual, point, sigma)
                             if residual is not None and sigma is not None else None)
        horizons[end] = row
    return dict(version=_VERSION, symbol=frozen["symbol"], target=target, as_of=as_of,
                frozen_sha256=frozen_sha256, source=source, previous_session=previous,
                previous_close=bars[previous]["close"] if previous in bars else None,
                issues=issues, horizons=horizons, mature=mature, eligible=False,
                price_basis="raw", currency="USD", mode="diagnostic")
