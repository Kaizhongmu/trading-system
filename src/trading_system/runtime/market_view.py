"""User-facing, read-only coverage of the selected securities, including days off."""
from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache
from ..core import decode, instant
from ..trading_clock import calendar_rows
from ..observations import log_bps
from .clock import SCHEDULE_NOTICE, date_at, et
from .inputs import utc, names, validate_bar
from .daily_refresh import close_checks
from .integrity import adjustment_kind, missing_adjustment_version, price_scope, raw_action, scope_ok


@lru_cache(maxsize=16)
def _sessions(day):
    return calendar_rows(day - timedelta(days=55), day, available_at=SCHEDULE_NOTICE)


def _values(latest, bar, day, symbol, close):
    if not bar or bar.get("halted") or bar.get("is_gap"):
        return None
    try:
        validate_bar(bar)
        if not scope_ok(bar, symbol, day) or instant(bar["available_at"]) < instant(close):
            return None
        if price_scope(bar) != price_scope(latest) or (
            day != latest["day"] and missing_adjustment_version(latest)
        ):
            return None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return bar


def snapshot(book, settings, at):
    """No stale-price substitution, imputation, mixed series or intraday extrapolation."""
    now = instant(at)
    sessions = _sessions(date.fromisoformat(date_at(at)))
    current = sessions[-1]
    opens = current["open_at"]
    phase = (
        "closed"
        if not opens
        else "before"
        if now < instant(opens)
        else "during"
        if now < instant(current["close_at"])
        else "after"
    )
    closed = [r for r in sessions if r["close_at"] and instant(r["close_at"]) <= now][-21:]
    if not closed:
        return None
    days = [r["session_date"] for r in closed]
    symbols = names(settings)
    values = {}
    for sym, d, body in book.conn.execute(
        """SELECT symbol,day,data FROM (
               SELECT symbol,day,data,row_number() OVER (PARTITION BY symbol,day ORDER BY ready DESC,sha DESC) AS ix
               FROM inputs WHERE kind='daily' AND day>=? AND day<=? AND ready<=?
           ) WHERE ix=1""",
        (days[0], days[-1], utc(at)),
    ):
        if sym in symbols:
            values[sym, d] = decode(body)
    table = []
    for index, symbol in enumerate(symbols):
        role = ("target", "market", "sector")[index] if index < 3 else "peer"
        last = next((values[symbol, d] for d in reversed(days) if (symbol, d) in values), None)
        base = dict(symbol=symbol, role=role, as_of=last.get("day") if last else None, prices=[])
        table.append(base)
        if not last:
            base["state"] = "missing"
            continue
        bars = [
            _values(last, values.get((symbol, d)), d, symbol, r["close_at"]) for d, r in zip(days, closed)
        ]
        ix = next(i for i, d in reversed(list(enumerate(days))) if (symbol, d) in values)
        bar = bars[ix]
        if not bar:
            base.update(state="halted" if last.get("halted") else "unusable")
            continue
        base.update(
            state="current" if ix == len(days) - 1 else "late",
            received=bar["available_at"],
            closed_at=closed[ix]["close_at"],
            source=bar["source"],
            basis=adjustment_kind(bar) or "unknown",
            edition_missing=missing_adjustment_version(bar),
            open=bar["open"],
            high=bar["high"],
            low=bar["low"],
            close=bar["close"],
            volume=bar.get("volume"),
            sessions=sum(x is not None for x in bars),
        )
        base["action_days"] = [d for d, v in zip(days, bars) if raw_action(v)]
        for n in (1, 5, 20):
            if ix >= n and all(bars[ix - n : ix + 1]) and not any(map(raw_action, bars[ix - n : ix + 1])):
                base["return_" + str(n)] = log_bps(bars[ix - n]["close"], bar["close"])
        if index == 0:
            # The display may overlay today's regular-session prices only on
            # exactly the same price basis and venue as the closed series.
            base.update(
                currency=bar.get("currency"),
                venue_scope=bar.get("venue_scope"),
                edition=bar.get("adjustment_version"),
            )
            base["prices"] = [
                dict(
                    day=d,
                    close=x["close"] if x else None,
                    high=x["high"] if x else None,
                    low=x["low"] if x else None,
                    open=x["open"] if x else None,
                    volume=x.get("volume") if x else None,
                )
                for d, x in zip(days, bars)
            ]
    # The desk may stay open through a weekend, an early close or a new
    # activation. Retire that view on the real exchange clock, including DST.
    day = current["session_date"]
    times = [et(day, "23:59"), et((date.fromisoformat(day) + timedelta(days=1)).isoformat(), "00:00")]
    checks = []
    if phase == "after" and any(r["state"] != "current" for r in table):
        checks = [t for t in (*close_checks(current), et(day, "23:50")) if t > now]
        times.extend(checks)
    if opens:
        times.extend(
            [
                et(day, "08:30"),
                et(day, "09:00"),
                instant(opens),
                instant(current["close_at"]),
                instant(current["close_at"]) + timedelta(minutes=1),
            ]
        )
    return dict(
        as_of=at,
        refresh_at=min(t for t in times if t > now).isoformat(),
        last_close=days[-1],
        next_close_check=checks[0].isoformat() if checks else None,
        phase=phase,
        session_type=current["session_type"],
        next_market=current["session_date"] if phase == "before" else current["next_session"],
        selection=settings["symbol"],
        instruments=table,
        complete=sum(r["state"] == "current" for r in table),
    )
