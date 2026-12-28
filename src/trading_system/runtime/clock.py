"""The same New York job stream drives a mounted archive and the foreground app."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from ..core import ET, instant
from ..slots import HORIZON, step
from ..trading_clock import calendar_rows, _plan

# Public schedule issued in 2024, not an assertion about live feed receipt.
SCHEDULE_NOTICE = "2024-12-31T23:59:59-05:00"
DAY = timedelta(days=1)


def et(day, clock):
    return datetime.combine(date.fromisoformat(day), time.fromisoformat(clock), ET)


def date_at(at):
    return instant(at).astimezone(ET).date().isoformat()


def calendar(first, last):
    return calendar_rows(
        date(2025, 1, 1),
        min(date(2027, 12, 31), date.fromisoformat(last) + 25 * DAY),
        available_at=SCHEDULE_NOTICE,
    )


def fortnight(as_of):
    local = instant(as_of).astimezone(ET)
    rows = calendar_rows(local.date() - 14 * DAY, local.date(), available_at=SCHEDULE_NOTICE)
    end = max(
        date.fromisoformat(x["session_date"])
        for x in rows
        if x["close_at"] and instant(x["close_at"]) <= local
    )
    return (end - 13 * DAY).isoformat(), end.isoformat()


@dataclass(frozen=True)
class Task:
    when: datetime
    name: str
    target: str
    part: str = ""

    @property
    def key(self):
        return "/".join((self.when.isoformat(), self.name, self.target, self.part))


def day_tasks(day, dates, width, *, deploy=False, research_night=False, discovery_only=False):
    session = dates[day]
    opened = bool(session["open_at"])
    target = session["next_session"]
    result = [Task(et(day, "00:00"), "calendar", day)]
    if deploy:
        result.append(Task(et(day, "00:01"), "prepare", day if opened else target, "initialization"))
    result.append(Task(et(day, "07:10"), "intake", day))
    if opened and not discovery_only:
        previous = date.fromisoformat(session["previous_session"])
        for point in _plan(previous, date.fromisoformat(day), session["open_at"]):
            if point.version == "v2":
                result.append(Task(instant(point.cutoff_at).astimezone(ET), "prepare", day, "v2"))
        result.append(Task(et(day, "09:00"), "activate", day))
        start, end = (instant(session[k]).astimezone(ET) for k in ("open_at", "close_at"))
        size = step(width)
        # Reserve 2 s for calculation and persistence within the 10 s service deadline.
        for i in range((end - start) // size):
            close = start + (i + 1) * size
            if close + HORIZON <= end:
                result.append(Task(close + timedelta(seconds=8), "slot", day, str(i)))
            else:
                result.append(Task(close + timedelta(seconds=8), "settle", day, str(i)))
        result.append(Task(end + timedelta(minutes=1), "review", day))
    result.append(Task(et(day, "23:50"), "intake", day))
    if target in dates:
        # Stable sort keeps this independent receipt before a same-clock preparation.
        if research_night:
            result.append(Task(et(day, "23:59"), "agent3", target))
        nxt = dates[target]
        plan = _plan(
            date.fromisoformat(nxt["previous_session"]), date.fromisoformat(target), nxt["open_at"]
        )
        for point in plan:
            if point.version != "v2" and date_at(point.cutoff_at) == day:
                result.append(
                    Task(instant(point.cutoff_at).astimezone(ET), "prepare", target, point.version)
                )
    result.append(Task(et(day, "23:59:45"), "end", day))
    if discovery_only:
        result = [t for t in result if t.name in ("intake", "agent3")]
    return sorted(result, key=lambda x: x.when)
