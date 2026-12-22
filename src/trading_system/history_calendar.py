"""Verified calendar for the isolated second-half 2022 evaluation only."""
from bisect import bisect_left, bisect_right
from datetime import date, datetime, time, timedelta

from .core import ET, check, instant
from .sessions import trading_days

_START, _STOP = date(2022, 7, 1), date(2022, 12, 31)
_HOLIDAYS = {"2022-07-04", "2022-09-05", "2022-11-24", "2022-12-26"}


def evaluation_sessions(*, available_at):
    """Materialize calendar facts at verification time. Never backdate a receipt."""
    check(instant(available_at).astimezone(ET).date() > _STOP, "HISTORICAL_CHECK_ONLY")
    days = [_START + timedelta(i) for i in range((_STOP - _START).days + 1)]
    opens = [date(2022, 6, 30), *(d for d in days if d.weekday() < 5
                                and d.isoformat() not in _HOLIDAYS), date(2023, 1, 3)]
    result = []
    for d in days:
        a, b = bisect_left(opens, d), bisect_right(opens, d)
        half = d == date(2022, 11, 25)
        result.append(dict(
            exchange="NYSE", calendar_version="historical-H2-2022-v1",
            calendar_source_ref="milestones/M6/minute-audit.md#calendar",
            available_at=available_at, time_zone=ET.key, session_date=d.isoformat(),
            session_type="closed" if a == b else "early_close" if half else "regular",
            open_at=datetime.combine(d, time(9, 30), ET).isoformat() if a != b else None,
            close_at=datetime.combine(d, time(13 if half else 16), ET).isoformat() if a != b else None,
            previous_session=opens[a - 1].isoformat(), next_session=opens[b].isoformat()))
    check(len(trading_days(result, available_at)) == 127, "ARCHIVE_CALENDAR_COUNT")
    return result
