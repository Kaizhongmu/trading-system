"""Stage 2 offline diagnostics. No fitted h, prior, fallback or automatic R01 election."""
from __future__ import annotations

from collections import defaultdict
from math import isfinite

from .core import ET, canonical, check, digest, instant, validate
from .sessions import trading_days


def history_weight(age: int, half_life: float):
    """Age in sessions as of the fit. Caller supplies an approved T07."""
    check(type(age) is int and age >= 0, "HISTORY_AGE")
    check(type(half_life) is int and 63 <= half_life <= 756,
          "HISTORY_HALF_LIFE")
    return 2.0 ** (-age / half_life)


def _segment(segment, maturity):
    if segment["state"] != "observed":
        check(segment.get("residual_bps") is None, "MISSING_IS_NOT_ZERO")
        return None
    start, end = instant(segment["start_at"]), instant(segment["end_at"])
    check(start < end <= maturity and isfinite(segment["residual_bps"]), "LABEL_TIME")
    return start, end


def _age(index, first, day, k):
    check(day in index and first in index, "MISSING_SESSION")
    check(type(k) is int and 0 <= k <= 10 and index[day] - index[first] == k, "LABEL_AGE")


def _endpoints(side, interval, *, opening, closing, previous, partial, usable):
    start, end = interval
    if side == "overnight":
        check(not partial and previous is not None and (start, end) == (previous, opening)
              and usable <= opening, "OVERNIGHT_CLOCK")
    else:
        check(end == closing and (opening <= start and usable < start if partial
                                  else start == opening and usable <= opening), "INTRADAY_CLOCK")


def _point_counts(points):
    # Union across revisions of one event; missing and pre-event are not samples.
    return tuple(len(points.get(k, ())) for k in range(11))


def _check_tail(following, dates, cutoff):
    check(following > cutoff.astimezone(ET).date().isoformat() or following in dates,
          "STALE_CALENDAR")


def inspect_history(rows, *, as_of, sessions, approved, t07=None):
    """Inspect only a caller-authorized offline cohort of already deconflicted labels.

    approved binds (event, security, k) to (record hash, grouping tuple,
    independent canonical announcement ID shared across affected companies,
    earliest permitted use of this reviewed revision).
    A grouping tuple is (primary category, type, direction, surprise, regime, era).
    Identity, segment and overlap diagnostics are not estimates. No raw return
    or label row leaves this function, and the real-time path never calls it.
    """
    cutoff = instant(as_of)
    sessions = tuple(sessions)
    dates = trading_days(sessions, as_of)
    calendar = {s["session_date"]: s for s in sessions}
    closes = {s["session_date"]: instant(s["close_at"]) for s in sessions if s["close_at"]}
    index = {day: i for i, day in enumerate(dates) if closes[day] <= cutoff}
    check(index, "NO_MATURE_SESSION")
    _check_tail(calendar[max(index)]["next_session"], dates, cutoff)
    groups, instruments, segments, days = {}, {}, defaultdict(list), set()
    observed, seen = defaultdict(lambda: defaultdict(set)), set()
    for row in rows:
        validate("news.label", row)
        pair = (row["event_id"], row["instrument_id"])
        day, k = row["trading_date"], row["k"]
        key = (*pair, k)
        check(key not in seen and key in approved, "DUPLICATE_OR_UNAPPROVED")
        sha, group, announcement, usable_at = approved[key]
        check(isinstance(announcement, str) and announcement.strip(), "ANNOUNCEMENT")
        check(digest(canonical(row)) == sha and type(group) is tuple and len(group) == 6
              and all(isinstance(v, str) and v.strip() for v in group), "GROUP_BINDING")
        seen.add(key)
        _age(index, row["first_affected_session"], day, k)
        maturity = instant(row["matured_at"])
        usable = instant(usable_at)
        check(max(closes[day], usable) <= maturity <= cutoff, "IMMATURE")
        session = calendar[day]
        previous = closes.get(session["previous_session"])
        primary = group[:4]
        for side in ("overnight", "intraday"):
            check((side in row["missing_fields"]) == (row[side]["state"] == "unobservable"),
                  "LABEL_MISSING_FIELDS")
            interval = _segment(row[side], maturity)
            if interval is None:
                continue
            _endpoints(side, interval, opening=instant(session["open_at"]), closing=closes[day],
                       previous=previous, partial=row["partial"], usable=usable)
            days.add(day)
            for counts, scope in ((groups, primary), (instruments, (*primary, pair[1]))):
                counts.setdefault(scope, set()).add(announcement)
            observed[(group, side)][k].add(announcement)
            segments[pair[1], day, side].append(interval)
    check(seen == set(approved), "INCOMPLETE_HISTORY")
    overlap = 0
    for intervals in segments.values():
        latest = None
        for start, end in sorted(intervals):
            if latest and start < latest:
                overlap += 1
            latest = max(latest, end) if latest else end
    blockers = ["R01_UNRESOLVED"]
    if not days:
        blockers.append("NO_LABELS")
    if overlap:
        blockers.append("JOINT_FIT_REQUIRED")
    if t07 is None:
        blockers.append("T07_UNRESOLVED")
    weights = {} if t07 is None else {
        day: history_weight(len(index) - 1 - index[day], t07) for day in sorted(days)}
    return {"mature_sessions": len(days), "group_events": {k: len(v) for k, v in groups.items()},
            "instrument_events": {k: len(v) for k, v in instruments.items()},
            "eligible_by_k": {k: _point_counts(v) for k, v in observed.items()},
            "overlapping_segments": overlap, "history_weights": weights,
            "blockers": tuple(blockers), "response": None}
