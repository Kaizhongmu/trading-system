"""ET clock and exchange-session checks. No trading dates inferred from weekdays."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta

from .core import ET, check, instant, validate


def validate_session(row: dict, as_of: str) -> None:
    validate("markets.session", row)
    check(instant(row["available_at"]) <= instant(as_of), "FUTURE_CALENDAR")
    day = row["session_date"]
    check(row["previous_session"] < day < row["next_session"], "SESSION_LINKS")
    check(row["calendar_version"].strip() and row["calendar_source_ref"].strip(),
          "CALENDAR_REFERENCE")
    if row["session_type"] == "closed":
        return
    start = instant(row["open_at"]).astimezone(ET)
    end = instant(row["close_at"]).astimezone(ET)
    check(start.date().isoformat() == day == end.date().isoformat(), "SESSION_DATE")
    check(start.time() == time(9, 30) and start < end, "SESSION_OPEN")
    if row["session_type"] == "regular":
        check(end.time() == time(16), "REGULAR_CLOSE")
    else:
        check(end.time() < time(16), "EARLY_CLOSE")


def trading_days(sessions, as_of: str) -> tuple[str, ...]:
    calendar = {}
    versions = set()
    for row in sessions:
        validate_session(row, as_of)
        day = row["session_date"]
        versions.add((row["exchange"], row["calendar_version"]))
        check(day not in calendar, "DUPLICATE_SESSION")
        calendar[day] = row
    check(len(versions) == 1, "CALENDAR_MIX_OR_MISSING")
    dates = tuple(d for d in sorted(calendar) if calendar[d]["session_type"] != "closed")
    check(dates, "NO_OPEN_SESSION")
    for left, right in zip(dates, dates[1:]):
        check(calendar[left]["next_session"] == right
              and calendar[right]["previous_session"] == left, "SESSION_GAP")
    previous = None
    for day in sorted(calendar):
        row = calendar[day]
        if previous:
            left, following = previous
            check((row["previous_session"], day if day in dates else row["next_session"])
                  == (left, following), "CLOSED_SESSION_LINK")
        previous = (day if day in dates else row["previous_session"], row["next_session"])
    return dates


def period(at: datetime, *, day: date, close: time | None) -> str:
    """Use only with an explicitly supplied exchange day. None means verified closure."""
    check(at.tzinfo is not None and at.utcoffset() is not None, "NAIVE_TIME")
    local = at.astimezone(ET)
    check(day == local.date(), "CALENDAR_MISMATCH")
    if close is None:
        return "closed"
    check(time(9, 30) < close <= time(16), "INVALID_CLOSE")
    wall = local.time()
    if time(4) <= wall < time(9, 30):
        return "premarket"
    if time(9, 30) <= wall < close:
        return "intraday"
    if close <= wall < time(20):
        return "postmarket"
    return "overnight"


def classify(at: str, session: dict, as_of: str) -> str:
    validate_session(session, as_of)
    check(instant(at) <= instant(as_of), "LATE_EVENT")
    close = session["close_at"]
    return period(instant(at), day=date.fromisoformat(session["session_date"]),
                  close=instant(close).astimezone(ET).time() if close else None)


def full_window(at: datetime, *, day: date, close: time | None) -> bool:
    if period(at, day=day, close=close) != "intraday":
        return False
    return at + timedelta(minutes=6) <= datetime.combine(day, close, ET)
