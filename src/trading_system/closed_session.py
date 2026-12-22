"""RUN-01 closed-session diagnostics from verified daily receipts. No publication."""
from .core import canonical, check, digest, instant, validate
from .market_feed import HOST
from .observations import (historical_match, log_bps, range_position, validate_observation,
                           volume_ratio)
from .sessions import trading_days

_RULE = "RUN-01:no-mature-history"
_FIELDS = ("open", "high", "low", "close", "volume")
_UNKNOWN = ("adjustment_version", "corporate_action_as_of", "halt_status", "spread_bps",
            "venue_scope", "vwap")


def _check_bar(bar, session, symbol, as_of):
    validate("markets.bar", bar)
    check(bar["instrument_id"] == symbol and bar["kind"] in ("equity", "etf")
          and bar["session"] == "regular" and bar["currency"] == "USD"
          and bar["price_basis"] == "raw" and bar["halt_status"] == "unknown"
          and bar["adjustment_version"] is None and bar["corporate_action_as_of"] is None
          and not set(_FIELDS).intersection(bar["missing_fields"]), "RAW_SCOPE")
    check(bar["bar_start"] == session["open_at"] and bar["bar_end"] == session["close_at"]
          and instant(bar["bar_end"]) <= instant(bar["received_at"])
          <= instant(bar["available_at"]) <= instant(as_of), "DAILY_CLOCK")
    check(all(bar["low"] <= bar[k] <= bar["high"] for k in ("open", "close"))
          and bar["volume"] > 0 and float(bar["volume"]).is_integer(), "DAILY_OHLCV")
    canonical(bar)


def market_rows(receipt, sessions, *, kind, as_of):
    """Map one load_latest result. Calendar bounds describe scheduled hours only."""
    check(receipt.get("status") == "ok" and receipt["source"] == HOST
          and receipt["interval"] == "1d" and receipt["adjustment"] == "raw"
          and receipt["adjusted"] is False and kind in ("equity", "etf")
          and receipt["bars"], "DAILY_RECEIPT")
    check(instant(receipt["observed_at"]) <= instant(receipt["stored_at"])
          <= instant(receipt["available_at"]) <= instant(as_of), "RECEIPT_CLOCK")
    days = trading_days(sessions, as_of)
    calendar = {s["session_date"]: s for s in sessions}
    dates = tuple(b["date"] for b in receipt["bars"])
    check(dates[0] in days and dates == days[days.index(dates[0]):][:len(dates)], "DAILY_GAP")
    result = []
    for raw in receipt["bars"]:
        day = raw["date"]
        session = calendar[day]
        bar = dict(instrument_id=receipt["symbol"], kind=kind, session="regular",
                   session_date=day, bar_start=session["open_at"], bar_end=session["close_at"],
                   received_at=receipt["observed_at"], available_at=receipt["available_at"],
                   source_ref=receipt["receipt_id"], venue_scope="unknown", currency="USD",
                   halt_status="unknown", price_basis="raw", adjustment_version=None,
                   corporate_action_as_of=None, spread_bps=None, vwap=None,
                   missing_fields=list(_UNKNOWN), **{k: raw[k] for k in _FIELDS})
        _check_bar(bar, session, receipt["symbol"], as_of)
        result.append(bar)
    return result


def _diagnostic(day, prior, calendar, by_day, ready):
    bar = by_day[day]
    ref = "bar-" + digest(canonical(bar))
    ready[ref] = bar["available_at"]

    def duration(d):
        return instant(calendar[d]["close_at"]) - instant(calendar[d]["open_at"])

    # Never reach across an absent session or backfill a short session with an older one.
    history = [by_day.get(d, {}).get("volume") if duration(d) == duration(day) else None
               for d in prior[-20:]]
    previous = by_day.get(calendar[day]["previous_session"], {}).get("close")
    item = dict(trading_date=day, snapshot_ref=ref,
                volume_ratio=volume_ratio(bar["volume"], history),
                return_bps=log_bps(previous, bar["close"]) if previous else None,
                gap_bps=log_bps(previous, bar["open"]) if previous else None,
                open_position=range_position(bar["open"], bar["low"], bar["high"]),
                close_position=range_position(bar["close"], bar["low"], bar["high"]),
                after_hours_bps=None, ma_distance_sigma=None, pattern_text=None)
    item["missing_fields"] = sorted(k for k, v in item.items() if v is None)
    return item


def make_observation(symbol, category_id, list_version, bars, *, sessions, as_of, links=()):
    """Use one resolved receipt and caller-verified article links for a regular member."""
    days = trading_days(sessions, as_of)
    calendar = {s["session_date"]: s for s in sessions}
    closed = [d for d in days if instant(calendar[d]["close_at"]) <= instant(as_of)]
    by_day = {}
    scope = None
    for bar in bars:
        day = bar["session_date"]
        check(day in closed and day not in by_day, "DAILY_DATE")
        _check_bar(bar, calendar[day], symbol, as_of)
        current = tuple(bar[k] for k in ("kind", "source_ref", "venue_scope",
                                         "received_at", "available_at"))
        check(scope is None or scope == current, "MIXED_RECEIPTS")
        scope = current
        by_day[day] = bar

    ready = {_RULE: as_of}
    observations = [_diagnostic(d, closed[:closed.index(d)], calendar, by_day, ready)
                    for d in closed[-2:] if d in by_day]
    news = []
    for link in links:
        ref = link["article_ref"]
        check(ref not in ready, "DUPLICATE_REFERENCE")
        ready[ref] = link["available_at"]
        news.append(dict(article_ref=ref, credibility=link["credibility"],
                         event_revision_ref=None, direction=None, reason=None))
    missing = {"market_structure", "upcoming_refs", "invalidation_checks",
               "observed_inferences", "news_coverage", "intraday_coverage",
               "adjusted_prices:raw_log_bps_diagnostic_only", "halt_status", "venue_scope"}
    if len(observations) < 2:
        missing.add("observations")
    if not news:
        missing.add("news")
    row = dict(instrument_id=symbol, category_id=category_id, list_version=list_version,
               membership="regular", start_score_ref=None, as_of=as_of, news=news,
               upcoming_refs=[], market_structure=None, observations=observations,
               observed_inferences=[], invalidation_checks=[], missing_fields=sorted(missing),
               historical_match=historical_match(0, matching_rule_ref=_RULE))
    validate_observation(row, sessions=sessions, evidence_ready=ready)
    return row
