"""M6 offline diagnostics. No incident closure, model changes or release authority."""
from __future__ import annotations

from datetime import date
from fractions import Fraction

from .baseline import _number, _references
from .core import canonical, check, digest, instant
from .health import source_faults
from .shadow import _FIRST, _true_ofi
from .slots import latency_status, step
from .training import day_test


def slot_block(*, health, slot_end, at, slot_minutes):
    """Q30/R09 for one scheduled, eligible slot. Independent of daily trial limits.

    Use the current M3 health snapshot. Report simultaneous local faults separately
    so an index outage cannot erase a stock-specific fault. A clean observation
    never closes a previous incident. The verified Q38 journal remains necessary.
    """
    step(slot_minutes)
    end, now = instant(slot_end), instant(at)
    state = latency_status(now - end)
    faults = source_faults(health, end, now, slot_minutes)
    global_faults = tuple(f for f in faults if not f.startswith("equity_"))
    local = tuple(f for f in faults if f.startswith("equity_"))
    if state != "READY":
        if global_faults:
            global_faults += ("LATENCY", state)
        else:
            local += ("LATENCY", state)
    return dict(affected_scope="ALL" if global_faults else "INSTRUMENT" if local else None,
                reason_codes=global_faults or local, instrument_reasons=local,
                cleared=False, production_changed=False)


def _trial(candidate):
    if candidate is None:
        return
    fields = {"version", "T16_gap_pp", "T16_min_days", "T17_windows", "T17_t",
              "T18_missing_pct", "T18_inclusive"}
    check(type(candidate) is dict and set(candidate) == fields, "TRIAL_FIELDS")
    _references(candidate["version"])
    check(5 <= _number(candidate["T16_gap_pp"]) <= 20 and
          type(candidate["T16_min_days"]) is int and candidate["T16_min_days"] == 60,
          "T16_TRIAL")
    check(type(candidate["T17_windows"]) is int and 2 <= candidate["T17_windows"] <= 6
          and _number(candidate["T17_t"]) == -2, "T17_TRIAL")
    check(0.5 <= _number(candidate["T18_missing_pct"]) <= 5 and
          type(candidate["T18_inclusive"]) is bool, "T18_TRIAL")


def _counts(pair):
    if pair is None:
        return None
    check(type(pair) in (tuple, list) and len(pair) == 2 and
          all(type(n) is int for n in pair) and 0 <= pair[0] <= pair[1], "SAFETY_COUNTS")
    return pair


def _coverage(counts, trial):
    # S22 counts sessions before dropping unmatured outcomes. Pool actual issued
    # interval counts, so a thin session cannot receive the weight of a full one.
    window = counts[-120:]
    pairs = [pair for pair in window if pair and pair[1]]
    covered, mature = sum(p[0] for p in pairs), sum(p[1] for p in pairs)
    rate = Fraction(100 * covered, mature) if mature else None
    alert = None
    if trial and len(pairs) >= trial["T16_min_days"]:
        alert = rate < 90 - Fraction(str(trial["T16_gap_pp"]))
    return dict(sessions=len(window), mature_sessions=len(pairs), covered=covered,
                mature=mature, coverage_pct=float(rate) if rate is not None else None,
                would_alert=alert)


def _quality(day, counts, trial):
    missing, expected = counts if counts is not None else (None, None)
    rate = Fraction(100 * missing, expected) if expected else None
    alert = None
    if trial and rate is not None:
        limit = Fraction(str(trial["T18_missing_pct"]))
        alert = rate >= limit if trial["T18_inclusive"] else rate > limit
    return dict(session_date=day, missing=missing, expected=expected,
                missing_pct=float(rate) if rate is not None else None, would_alert=alert)


def _windows(pairs, trial):
    """One benchmark at a time. All ten planned days must be paired and testable."""
    windows, run = [], 0
    complete = len(pairs) // 10 * 10
    for start in range(0, complete, 10):
        block = pairs[start:start + 10]
        gaps = tuple(d for d, delta in block if delta is None)
        t = below = alert = None
        reason = "MISSING_PAIRS" if gaps else None
        if not gaps:
            test = day_test({d: (v,) for d, v in block}, aggregation="sum", alternative="less")
            reason, t = test.get("reason"), test.get("t")
        if trial and t is not None:
            below = t < trial["T17_t"]
            run = run + 1 if below else 0
            alert = run >= trial["T17_windows"]
        else:
            # An untestable block proves neither a win nor a consecutive loss.
            run = 0
        windows.append(dict(start=block[0][0], end=block[-1][0], missing_sessions=gaps,
                            reason=reason, t=t, below=below, would_alert=alert))
    return dict(windows=tuple(windows), pending_sessions=tuple(d for d, _ in pairs[complete:]),
                missing_sessions=tuple(d for d, delta in pairs if delta is None))


def diagnose(*, part, daily, candidate, verified_digest):
    """Review one frozen version/target and its preregistered daily evidence.

    The independent caller pins canonical([part, daily, candidate]), verifies
    the chronological exchange calendar starting on a fixed S38 block boundary,
    completeness, as-of maturity, versions, pair masks and daily aggregation.
    Include every closed session even when every measurement is None.

    Each session_date has coverage90=(covered, mature), quality=(missing,
    expected instrument-slots) and deltas mapping each Q33 benchmark to the
    daily paired log score difference (model minus benchmark), or None per
    missing measurement. PART2 requires ofi_mode. Expected counts use actual
    close, excluding halts, warmup and short horizons, never source outages.

    Candidate is None or the complete versioned T16–18 proposal in _trial.
    Rates are percentages, gaps are percentage points. The T18 equality rule
    must be explicit. Digests bind reviewed inputs but never confer approval.
    A None comparison is undecided. No result certifies a win or a recovery.
    """
    check(verified_digest == digest(canonical([part, daily, candidate])), "SAFETY_BINDING")
    check(part in _FIRST and type(daily) in (list, tuple), "SAFETY_SCOPE")
    _trial(candidate)
    series = {name: [] for name in _FIRST[part]}
    fields = {"session_date", "coverage90", "quality", "deltas"}
    if part == "PART2":
        fields.add("ofi_mode")
    coverage, quality, last = [], [], ""
    for row in daily:
        check(type(row) is dict and set(row) == fields, "SAFETY_FIELDS")
        day = row["session_date"]
        check(type(day) is str and date.fromisoformat(day).isoformat() == day and last < day,
              "SAFETY_ORDER")
        last = day
        deltas = row["deltas"]
        check(type(deltas) is dict and set(deltas) == set(series), "SAFETY_CONTROLS")
        if part == "PART2":
            _true_ofi(row["ofi_mode"], deltas["ofi_only"] is not None)
        for name, delta in deltas.items():
            series[name].append((day, None if delta is None else _number(delta)))
        coverage.append(_counts(row["coverage90"]))
        quality.append(_quality(day, _counts(row["quality"]), candidate))
    return dict(part=part, verified_digest=verified_digest,
                candidate_version=candidate["version"] if candidate else None,
                candidate_digest=digest(canonical(candidate)) if candidate else None,
                T16=_coverage(coverage, candidate),
                T17={name: _windows(rows, candidate) for name, rows in series.items()},
                T18=tuple(quality), production_changed=False, cleared=False, released=False)
