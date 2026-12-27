"""Offline market returns available to the original six-minute issue. No fit or score."""
from __future__ import annotations

from collections import Counter
from datetime import date

from ..core import ET, check, instant
from ..slots import HORIZON, MINUTE, latency_status
from ..trading_clock import calendar_rows
from . import approved_source, restrictions
from .clock import SCHEDULE_NOTICE
from .inputs import is_index_bar, market_observation_ref, validate_bar
from .integrity import price_scope, raw_action, require_environment
from .signal_factors import _minutes, bounds, number, pin

VERSION = "opening-market/1"
HALF = 30 * MINUTE


def _observed(feed, settings, bar, cutoff):
    """Check the stored bridge clocks, including receipt, independently of bar time."""
    require_environment(bar, feed.book.mode)
    check(
        is_index_bar(bar)
        and bar["instrument_kind"] == "market_index"
        and bar.get("instrument_id") == bar["symbol"] == settings["market"],
        "MARKET_INDEX_REQUIRED",
    )
    check(
        bar["kind"] == "minute"
        and not restrictions.interrupted(bar)
        and not raw_action(bar)
        and bar.get("adjustment") == "index_points"
        and bar.get("currency") == "USD"
        and bar.get("adjustment_version") is None
        and bar.get("corporate_action_as_of") is None
        and approved_source._id(bar.get("venue_scope")),
        "MARKET_BASIS",
    )
    validate_bar(bar)
    check(approved_source._pin(bar.get("approval")), "MARKET_APPROVAL")
    approved_source._imported_bar(feed, bar["approval"], bar)
    check(
        feed.db.execute(
            "SELECT kind,count FROM imports WHERE ref=?", (market_observation_ref(settings, bar),)
        ).fetchone()
        == ("observed_market", 1),
        "MISSING_OBSERVED_IMPORT",
    )
    clocks = ("received_at", "upstream_at", "effective_from", "stored_at", "checked_at")
    check(all(bar.get(k) for k in clocks) and "valid_until" in bar, "MARKET_RECEIPT_CLOCK")
    end, ready = instant(bar["end"]), instant(bar["available_at"])
    check(
        end
        <= instant(bar["received_at"])
        <= instant(bar["upstream_at"])
        <= instant(bar["effective_from"])
        <= instant(bar["stored_at"])
        <= instant(bar["checked_at"])
        <= ready
        <= cutoff
        and latency_status(ready - end) == "READY"
        and (bar["valid_until"] is None or ready < instant(bar["valid_until"])),
        "MARKET_RECEIPT_CLOCK",
    )


def _previous(feed, settings, session, opening, at):
    day = session["previous_session"]
    when = date.fromisoformat(day)
    (previous,) = calendar_rows(when, when, available_at=SCHEDULE_NOTICE)
    end = instant(previous["close_at"])
    market = settings["market"]
    # Use only the final minute of the immediately preceding exchange session.
    # Its scheduled close can be 13:00. Never substitute a stale or daily proxy.
    # A later contradiction can veto this window but cannot revise the opening anchor.
    bars = feed.prices(market, day, at, end=end.isoformat())
    check(len(bars) == 1, "MISSING_PREVIOUS_CLOSE" if not bars else "PREVIOUS_CLOSE_CONFLICT")
    bar = bars[0]
    check(instant(bar["end"]) == end and bar["day"] == day, "PREVIOUS_CLOSE_CLOCK")
    check(instant(bar["available_at"]) <= opening, "PREVIOUS_CLOSE_LATE")
    _observed(feed, settings, bar, opening)
    check(
        not restrictions.window_interrupted(feed, market, day, at, end - MINUTE, end, settings["peers"]),
        "PREVIOUS_CLOSE_INTERRUPTED",
    )
    return bar


def opening_returns(feed, settings, session, row):
    """Use only with a rechecked, signed slot from horizon_study._day."""
    check(
        feed.book.mode in ("fixture", "replay") and feed.db.execute("PRAGMA query_only").fetchone()[0],
        "HORIZON_READ_ONLY",
    )
    opening, close = bounds(session)
    end, cutoff = instant(row["end"]), instant(row["input_cutoff"])
    check(session["session_type"] == "regular", "EARLY_CLOSE")
    check(
        close - HALF <= end and end + HORIZON == instant(row["prediction"]["horizon_end"]) <= close,
        "OUTSIDE_TAIL",
    )
    finish = opening + HALF
    check(finish <= cutoff <= instant(row["at"]), "OPENING_NOT_CLOSED")
    check(
        row["day"] == session["session_date"]
        and row["features"]["duration"] * MINUTE == close - opening
        and end <= cutoff,
        "OPENING_SESSION",
    )
    market = settings["market"]
    bars = feed.minutes(
        settings, row["input_cutoff"], session["session_date"], finish.isoformat(), checked=True
    )[market]
    check(len(bars) == 30, "INCOMPLETE_OPENING")
    for bar in bars:
        _observed(feed, settings, bar, cutoff)
    _minutes(bars, market, opening, finish, cutoff, settings["minutes"], False)
    check(len({b["approval"] for b in bars}) == 1, "MARKET_APPROVAL_CHANGED")
    prior = _previous(feed, settings, session, opening, row["input_cutoff"])
    signed = row["features"]["quality"]["feeds"]["market"]
    check(
        price_scope(prior) == price_scope(bars[0]) == [signed["source"], *signed["basis"]],
        "MARKET_SOURCE_CHANGED",
    )
    p, o, first = prior["close"], bars[0]["open"], bars[-1]["close"]
    parts = dict(
        overnight=o / p - 1,
        open_to_1000=first / o - 1,
        previous_close_to_1000=first / p - 1,
    )
    check(all(map(number, parts.values())), "MARKET_SCALE")
    return dict(
        **parts,
        previous_close_at=instant(prior["end"]).astimezone(ET).isoformat(),
        previous_available_at=instant(prior["available_at"]).astimezone(ET).isoformat(),
        opening_end=finish.astimezone(ET).isoformat(),
        available_at=max(instant(b["available_at"]) for b in bars).astimezone(ET).isoformat(),
        inputs_ref=pin([VERSION, prior, *bars]),
    )


def summarize(feed, plan, session, active, issued):
    """Keep missing/withheld slots visible. The probability always belongs to the original."""
    _, close = bounds(session)
    early = session["session_type"] != "regular"
    archive = (plan.get("initialization") or {}).get("bar_study")
    originals, windows, reasons = [], [], Counter()
    available = 0
    for cell, features, row, _ in issued:
        pred = (row or {}).get("prediction") or {}
        warmup = (
            active
            and active.get("issued")
            and pred.get("mean_bps") is not None
            and pred.get("model_used") == "WARMUP_DRIFT"
        )
        original = pred if features or warmup else None
        if original:
            originals.append(original["digest"])
        end = instant(cell["at"])
        if early or not close - HALF <= end <= close - HORIZON:
            continue
        gap, parts = None, None
        if not original:
            gap = "PRIMARY_WITHHELD" if active and active.get("issued") else "NO_ACTIVE_CARD"
        elif warmup:
            gap = "WARMUP"
        elif archive:
            gap = "SIMULATED_BAR_CLOCK"
        else:
            try:
                parts = opening_returns(feed, plan["settings"], session, row)
            except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError) as exc:
                gap = approved_source.reason(exc)
        if gap:
            reasons[gap] += 1
        else:
            available += 1
        windows.append(
            dict(
                at=cell["at"],
                horizon_end=(end + HORIZON).astimezone(ET).isoformat(),
                original_ref=original and original["digest"],
                original_p_up=original and original.get("p_up"),
                issued_at=original and original["issued_at"],
                input_cutoff=original and original["input_cutoff"],
                feature=parts,
                reason=gap,
            )
        )
    return dict(
        scheduled=len(issued),
        original_issued=len(originals),
        originals_ref=pin(originals),
        previous_session=session["previous_session"],
        excluded="EARLY_CLOSE" if early else None,
        tail_scheduled=len(windows),
        tail_issued=sum(w["original_ref"] is not None for w in windows),
        available=available,
        gaps=reasons,
        windows=windows,
    )
