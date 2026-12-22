"""Offline label writer. Never imported by Page 2, feature or real-time modules.

The caller must first verify the exact event version and restricted, adjusted
snapshots via communicate. No fallback benchmark, inferred calendar or data feed.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from math import isfinite
from typing import Optional

from .core import ET, canonical, check, instant, validate
from .observations import log_bps, volume_ratio
from .sessions import classify, trading_days


@dataclass(frozen=True)
class BetaSnapshot:
    """Resolved Q16 input. The reference binds the benchmark mapping and excluded windows."""
    snapshot_ref: str
    instruments: tuple[str, str, str]  # security, market ETF, sector ETF in this order
    available_at: str
    fit_days: tuple[str, ...]
    excluded_days: tuple[str, ...]
    market: float
    sector: float


@dataclass(frozen=True)
class Point:
    """One synchronized, executable observation in the same order as the source snapshot."""
    at: str
    available_at: str
    adjusted: tuple[float, float, float]


@dataclass(frozen=True)
class PriceDay:
    """A single resolved, immutable snapshot including gaps and any preverified flags.

    trades is an ordered, complete series of qualified observations for the partial
    session. A gap or halt must be reported via missing_reason, never bridged.
    prior_volumes contains exactly same-time observations indexed by trading date.
    """
    trading_date: str
    snapshot_ref: str
    instruments: tuple[str, str, str]
    adjustment_version: str
    available_at: str
    previous_close: Optional[Point]
    opening: Optional[Point]
    closing: Optional[Point]
    trades: tuple[Point, ...] = ()
    missing_reason: Optional[str] = None
    overnight_gap: Optional[str] = None
    intraday_gap: Optional[str] = None
    volume: Optional[float] = None
    prior_volumes: tuple[tuple[str, float], ...] = ()
    gap_flag: Optional[bool] = None
    gap_rule_ref: Optional[str] = None


def _check_fit_days(prior, fit_days, excluded_days):
    # Q16 uses the last 60 trading dates before the event, minus documented windows.
    window = prior[-60:]
    excluded = set(excluded_days)
    check(len(window) == 60 and len(excluded) == len(excluded_days)
          and excluded <= set(window) and fit_days
          and fit_days == tuple(day for day in window if day not in excluded), "BETA_WINDOW")


def _check_beta(beta, prior, event):
    check(len(beta.instruments) == len(set(beta.instruments)) == 3
          and beta.instruments[0] == event["instrument_id"], "BETA_SCOPE")
    check(all(type(v) in (int, float) and isfinite(v) for v in (beta.market, beta.sector)),
          "BETA_VALUE")
    check(instant(beta.available_at) < instant(event["first_published_at"]), "POST_EVENT_BETA")
    _check_fit_days(prior, beta.fit_days, beta.excluded_days)


def _segment(start, end, beta, unavailable):
    if unavailable:
        return dict(state="unobservable", start_at=None, end_at=None, residual_bps=None,
                    reason=unavailable)
    check(start and end and instant(start.at) < instant(end.at), "SEGMENT_ENDPOINTS")
    equity, market, sector = (log_bps(a, b) for a, b in zip(start.adjusted, end.adjusted))
    return dict(state="observed", start_at=start.at, end_at=end.at, reason=None,
                residual_bps=equity - beta.market * market - beta.sector * sector)


def _first_eligible(times, opening, closing, usable):
    first = last = None
    for i, at in enumerate(times):
        check(opening <= at < closing and (last is None or last < at), "TRADE_ORDER")
        last = at
        if at > usable and first is None:
            first = i
    return first


def _day_segments(day, beta, session, previous, usable, partial):
    opening = instant(session["open_at"])
    closing = instant(session["close_at"])
    ready = instant(day.available_at)
    check(day.instruments == beta.instruments and ready >= closing, "PRICE_SCOPE")
    for gap in (day.missing_reason, day.overnight_gap, day.intraday_gap):
        check(gap is None or (isinstance(gap, str) and gap.strip()), "GAP_REASON")
    for point, expected in ((day.previous_close, instant(previous["close_at"])),
                            (day.opening, opening), (day.closing, closing)):
        if point is not None:
            check(instant(point.at) == expected, "FIXING_TIME")
    for point in (day.previous_close, day.opening, day.closing, *day.trades):
        if point is not None:
            check(instant(point.at) <= instant(point.available_at) <= ready, "FIXING_CLOCK")
            check(len(point.adjusted) == 3 and all(type(v) in (float, int) and isfinite(v)
                  and v > 0 for v in point.adjusted), "FIXING_VALUES")

    reason = day.missing_reason or day.intraday_gap
    if partial:
        overnight = dict(state="not_applicable", reason="pre_event")
        first = _first_eligible((instant(p.at) for p in day.trades), opening, closing, usable)
        begin = day.trades[first] if first is not None else None
        if begin is None and not reason:
            check(usable >= closing, "MISSING_FIRST_TRADE_REASON")
            reason = "known_after_close"
    else:
        # Overnight is a response label, never a claim about tradable P&L.
        late = "unknown_at_open" if usable > opening else None
        overnight = _segment(day.previous_close, day.opening, beta,
                             day.missing_reason or day.overnight_gap or late)
        begin, reason = day.opening, reason or late
    return overnight, _segment(begin, day.closing, beta, reason)


def _check_eligibility(membership, eligible):
    check(membership == "regular" and eligible is True, "INELIGIBLE_EVENT")


def _event_clock(event, calendar, as_of):
    public = instant(event["first_published_at"])
    known = instant(event["first_known_at"])
    available = instant(event["available_at"])
    effective = instant(event["effective_from"])
    check(public <= known <= available <= effective, "EVENT_CLOCK")
    if event["revised_at"] is not None:
        check(known <= instant(event["revised_at"]) <= available, "REVISION_CLOCK")
    _check_eligibility(event["membership"], event["model_eligible"])
    check(event["review_status"] == "passed" and event["review_ref"].strip(), "UNREVIEWED_EVENT")
    reviewed = instant(event["reviewed_at"])
    check(available <= reviewed, "REVIEW_CLOCK")
    day = public.astimezone(ET).date().isoformat()
    check(day in calendar, "MISSING_EVENT_SESSION")
    origin = calendar[day]
    check(classify(event["first_published_at"], origin, as_of) == event["session_type"],
          "EVENT_SESSION")
    same_day = origin["close_at"] and public < instant(origin["close_at"])
    check(event["first_affected_session"] == (day if same_day else origin["next_session"]),
          "RESET_EVENT_AGE")
    return max(effective, reviewed)


def _event_days(dates, first):
    check(first in dates, "FIRST_SESSION")
    index = dates.index(first)
    return index, dates[index:index + 11]


def matured_labels(event, *, sessions, as_of, beta: BetaSnapshot, prices, backfill_version):
    """Offline-only daily increments. Missing dates must have their own explicit gaps."""
    validate("news.event", event)
    cutoff = instant(as_of)
    dates = trading_days(sessions, as_of)
    calendar = {s["session_date"]: s for s in sessions}
    usable = _event_clock(event, calendar, as_of)
    first = event["first_affected_session"]
    index, window = _event_days(dates, first)
    _check_beta(beta, dates[:index], event)
    check(instant(calendar[beta.fit_days[-1]]["close_at"]) <= instant(beta.available_at),
          "BETA_NOT_MATURE")
    if len(window) < 11:
        check(calendar[window[-1]]["next_session"] > cutoff.astimezone(ET).date().isoformat(),
              "STALE_CALENDAR")
    supplied = {}
    for day in prices:
        check(day.trading_date in window and day.trading_date not in supplied, "LABEL_DATE")
        supplied[day.trading_date] = day

    labels = []
    for k, date in enumerate(window):
        session = calendar[date]
        if usable > cutoff or instant(session["close_at"]) > cutoff:
            break
        check(date in supplied, "MISSING_DAILY_STATUS")
        day = supplied[date]
        ready = instant(day.available_at)
        if ready > cutoff:
            continue
        # Appending future sessions to a replay must not change a matured prior row.
        calendar_ready = max(instant(s["available_at"]) for d, s in calendar.items()
                             if dates[index - 60] <= d <= date)
        partial = k == 0 and event["session_type"] == "intraday"
        overnight, intraday = _day_segments(
            day, beta, session, calendar[session["previous_session"]], usable, partial)
        history = dict(day.prior_volumes)
        prior = dates[:index + k][-20:]
        check(len(history) == len(day.prior_volumes) and set(history) <= set(prior),
              "VOLUME_DATES")
        ratio = volume_ratio(day.volume, [history.get(d) for d in prior])
        check(day.gap_flag is None or (day.gap_rule_ref and day.gap_rule_ref.strip()),
              "GAP_RULE")
        missing = [key for key, value in (("volume_ratio", ratio), ("gap_flag", day.gap_flag))
                   if value is None]
        for name, item in (("overnight", overnight), ("intraday", intraday)):
            if item["state"] == "unobservable":
                missing.append(name)
        row = dict(
            event_id=event["event_id"], instrument_id=event["instrument_id"],
            event_revision=event["revision"], event_session_type=event["session_type"],
            first_affected_session=first, k=k, trading_date=date, partial=partial,
            overnight=overnight, intraday=intraday, volume_ratio=ratio, gap_flag=day.gap_flag,
            missing_fields=missing, market_ref=beta.instruments[1], sector_ref=beta.instruments[2],
            beta_snapshot_ref=beta.snapshot_ref, price_snapshot_ref=day.snapshot_ref,
            adjustment_version=day.adjustment_version,
            matured_at=max(ready, usable, calendar_ready).isoformat(),
            backfill_version=backfill_version,
        )
        validate("news.label", row)
        labels.append(row)
    return labels


class LabelStore:
    """Dedicated in-memory database. No attach, shared connection or online read API."""

    def __init__(self):
        self.__db = sqlite3.connect(":memory:")
        self.__db.execute("""
            CREATE TABLE labels (
                event_id TEXT NOT NULL,
                instrument TEXT NOT NULL,
                revision INTEGER NOT NULL,
                k INTEGER NOT NULL,
                backfill_version TEXT NOT NULL,
                content BLOB NOT NULL,
                PRIMARY KEY (event_id, instrument, revision, k, backfill_version)
            )""")

    def backfill(self, event, **inputs) -> int:
        """Return only new rows. Retrying a batch must never rewrite earlier evidence."""
        rows = matured_labels(event, **inputs)
        return self._write((
            (tuple(row[f] for f in ("event_id", "instrument_id", "event_revision",
                                    "k", "backfill_version")), canonical(row))
            for row in rows
        ))

    def _write(self, items):
        added = 0
        with self.__db as db:
            for key, content in items:
                old = db.execute("""
                    SELECT content FROM labels
                     WHERE event_id=? AND instrument=? AND revision=? AND k=? AND backfill_version=?
                """, key).fetchone()
                if old:
                    check(old[0] == content, "LABEL_REVISION_CONFLICT")
                    continue
                db.execute("INSERT INTO labels VALUES (?, ?, ?, ?, ?, ?)", (*key, content))
                added += 1
        return added

    def close(self):
        self.__db.close()
