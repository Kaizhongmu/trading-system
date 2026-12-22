"""Historical execution calendar. Keep wall-clock proof separate from simulation time."""
from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime, time, timedelta

from . import flow, safety, slots, trading_clock
from .core import ET, canonical, check, digest, instant


def et(day, hhmm):
    return datetime.combine(date.fromisoformat(day), time.fromisoformat(hhmm), ET).isoformat()


def schedule(start, end, *, as_of, calendar_available_at, cycle_anchor):
    """Use the published project calendar including holidays and early closes."""
    check(instant(calendar_available_at) <= instant(as_of), "CLOCK_RECEIPT")
    plan = trading_clock.calendar_rows(date.fromisoformat(start), date.fromisoformat(end),
                                       available_at=calendar_available_at)
    calendar = {d["session_date"]: d for d in plan}
    opened = [r for r in plan if r["open_at"]]
    days = [r["session_date"] for r in opened]
    due = date.fromisoformat(cycle_anchor)
    check(days[0] == start and days[-1] == end and due == date.fromisoformat(start)-timedelta(days=1)
          and instant(opened[-1]["close_at"]) <= instant(as_of), "CLOCK_RANGE")
    result = []
    for n, row in enumerate(opened):
        d = days[n]
        previous = row["previous_session"]
        if n:
            history = trading_clock.calendar_rows(date.fromisoformat(previous), date.fromisoformat(d),
                                                   available_at=calendar_available_at)
            anchors = [asdict(x) for x in trading_clock.version_plan(
                date.fromisoformat(d), history, as_of=as_of)]
        else:
            # No receipt for the prior year. Allow the first evening intake
            # check but do not call it an authorized prior checkpoint.
            eve = date.fromisoformat(d)-timedelta(days=1)
            anchors = [dict(target_session=d, version="prehistory_gap",
                            cutoff_at=et(eve.isoformat(), "23:59"), open_at=row["open_at"])]
        prior = days[max(0,n-3):n]
        dates = []
        while due < date.fromisoformat(d):
            dates.append(et(due.isoformat(), "23:59"))
            due += timedelta(days=21)
        check(all(instant(x["cutoff_at"]) < instant(row["open_at"]) for x in anchors),
              "CLOCK_AFTER_OPEN")
        week_end = date.fromisoformat(d).isocalendar()[:2] != date.fromisoformat(previous).isocalendar()[:2]
        result.append(dict(session=row, checkpoints=anchors, agent12=dates, prior_days=prior,
                           week_end=week_end, previous_available=previous in calendar,
                           complete_window=len(prior)==3, mode="simulated", day_credit=0))
    return result


def slot_checks(session, *, as_of, health_by_end, instrument, quotes=(), trades=(), manifests=None):
    """Exercise each real two-minute decision boundary, never deliver an unpaired call.

    health_by_end comes only from a verified current-universe feed. No
    retrospectively downloaded ETF bar can stand in for an index or an equity.
    This missing-source path stops if feed conditions change.
    """
    schedule_ends = slots.slot_schedule(session, slot_minutes=2, as_of=as_of)
    check(set(health_by_end) <= set(schedule_ends), "CLOCK_SLOT_INDEX")
    rows, flags = [], {}
    for end in schedule_ends:
        decision = safety.slot_block(health=health_by_end.get(end, {}), slot_end=end,
                                     at=end, slot_minutes=2)
        mode = flow.choose_flow(slot_end=end, slot_minutes=2, frozen_at=end,
                                valid_from=session["open_at"], instrument_id=instrument,
                                quotes=quotes, trades=trades, manifests=manifests or {})
        check(decision["affected_scope"] == "ALL" and mode["ofi_mode"] == "MISSING",
              "ALIGNED_FEED_REQUIRES_FULL_REPLAY")
        reasons = dict(safety=decision, flow=mode)
        key = digest(canonical(reasons))
        flags[key] = reasons
        expiry = (instant(end)+slots.HORIZON).astimezone(ET).isoformat()
        check(instant(expiry) <= instant(session["close_at"]), "CLOCK_CROSS_CLOSE")
        rows.append((end, expiry, key))
    return dict(day=session["session_date"], slot_minutes=2, horizon_minutes=6,
                expected=len(rows), withheld=len(rows), issued=0, scored=0,
                global_reasons=flags, windows=rows, scope="SIMULATED_FEED_GATE",
                release=False, day_credit=0)


def calendar_pass(*, plan, calendar_available_at, output, verify=False):
    """Seal a replay calendar and a feed-availability trace without reading labels."""
    from .replay_session import _pinned
    save, finish = _pinned(output, verify)
    check(plan["version"] == "HIST-05" and plan["direction_cycle_days"] == 21
          and plan["slot_minutes"] == 2 and plan["horizon_minutes"] == 6
          and plan["day_credit"] == 0 and plan["orders"] is False, "CLOCK_PLAN")
    items = schedule(plan["start"], plan["end"], as_of=plan["locked_at"],
                     calendar_available_at=calendar_available_at,
                     cycle_anchor=plan["direction_anchor"])
    origin = save("schedule.json", dict(plan_sha256=digest(canonical(plan)), sessions=items))
    days = {}
    for d in items:
        trace = slot_checks(d["session"], as_of=plan["locked_at"], health_by_end={},
                            instrument="unbound_research_universe")
        day = trace["day"]
        key = save(day+".slots.json", trace)
        days[day] = dict(pin=key, count=trace["expected"])
    summary = dict(days=days, calendar=origin, issue="NO_ALIGNED_HISTORY_APPROVED",
                   expected=sum(x["count"] for x in days.values()), issued=0, day_credit=0)
    save("summary.json", summary)
    finish()
    return summary
