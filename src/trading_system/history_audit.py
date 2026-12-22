"""Reconcile a real public evaluation sample, never a prediction or training run."""
from __future__ import annotations

from collections import Counter
from datetime import timedelta
from math import fsum, isclose, log
from pathlib import Path
import sys
from uuid import uuid4

from .core import ET, SafeParser, canonical, check, digest, instant
from .historical_factors import historical_features, historical_labels
from .historical_rv import evaluate_history
from .history_calendar import evaluation_sessions
from .history_sample import load_sample
from .shadow_exchange import private_dir, store_new, timestamp
from .slots import slot_schedule


def _assert_close(x, y, name):
    check(isclose(x, y, rel_tol=1e-10, abs_tol=1e-8), name)


def _rv_check(rows, entry, history):
    if entry["minutes_missing"]:
        check(entry["rv_5min_bps2"] is None, "RV_ACROSS_GAP")
    else:
        # Independent endpoint traversal. No daily overnight jump or range proxy.
        levels = [rows[0]["open"], *(r["close"] for r in rows[4::5])]
        realized = fsum((1e4 * (log(b) - log(a))) ** 2 for a, b in zip(levels, levels[1:]))
        _assert_close(realized, entry["rv_5min_bps2"], "RV_DRIFT")
    history.append(entry["rv_5min_bps2"])
    window = history[-22:]
    har = entry["har_inputs"]
    if len(window) != 22 or None in window:
        check(har is None and entry["profile_30m"] is None, "HAR_WITH_GAP")
        return
    check(har is not None, "HAR_MISSING")
    for n in (1, 5, 22):
        _assert_close(har[f"rv_{n}_bps2"], fsum(window[-n:]) / n, "HAR_DRIFT")
    if entry["profile_30m"] is not None:
        profile = entry["profile_30m"]
        check(len(profile) == 13 and min(profile) >= 0, "PROFILE_SHAPE")
        _assert_close(fsum(profile), 1.0, "PROFILE_SUM")


def _day_check(bars, session, as_of, *, test_prefix):
    day = session["session_date"]
    kwargs = dict(day=day, close=instant(session["close_at"]).astimezone(ET).strftime("%H:%M"))
    feature = historical_features(bars, **kwargs)
    slots = set(slot_schedule(session, slot_minutes=2, as_of=as_of))
    check(feature.keys() <= slots, "UNSCHEDULED_FEATURE")
    for t, row in feature.items():
        check(row["normalization"] is None, "INELIGIBLE_REFERENCE")
        check(all(group is None or group["end_at"] <= t for group in row["periods"].values()),
              "OPEN_BAR")
    if test_prefix:
        prefix = bars[:len(bars) // 2]
        partial = historical_features(prefix, **kwargs)
        check(partial == {t: f for t, f in feature.items() if prefix and t <= prefix[-1]["end_at"]},
              "PREFIX_DRIFT")
    # Only the frozen feature result is retained before the outcome pass starts.
    feature_hash = digest(canonical(feature))
    labels = historical_labels(bars, **kwargs)
    check(labels.keys() <= feature.keys(), "UNPAIRED_LABEL")
    closes = {instant(r["end_at"]): r["close"] for r in bars}
    for t, row in labels.items():
        end = instant(t)
        target = end + timedelta(minutes=6)
        check(instant(row["horizon_end"]) == target and all(
            end + timedelta(minutes=j) in closes for j in range(-1, 7)), "HORIZON_GAP")
        _assert_close(row["return_bps"], 1e4 * (log(closes[target]) - log(closes[end])),
                      "LABEL_DRIFT")
    return dict(features=len(feature), labels=len(labels), feature_hash=feature_hash,
                label_hash=digest(canonical(labels)), unobserved=len(slots) - len(labels),
                prefix_checked=test_prefix)


def verify_calendar(report):
    """Check the original clock, never a reconstruction using the end of the run."""
    stamp = report["calendar_available_at"]
    check(instant(report["cutoff"]) < instant(stamp) <= instant(report["verified_at"]),
          "HISTORY_CLOCK")
    calendar = evaluation_sessions(available_at=stamp)
    check(calendar[0]["calendar_version"] == report["calendar_version"] and
          digest(canonical(calendar)) == report["calendar_hash"] and
          report["cutoff"] == next(row["close_at"] for row in reversed(calendar) if row["close_at"]),
          "CALENDAR_RECEIPT")


def evaluate(path, pin):
    """One offline engineering QA context. No registered business message or signal."""
    private_dir(path.parent)
    sample = load_sample(path, pin)
    stamp = timestamp()
    calendar = evaluation_sessions(available_at=stamp)
    sessions = {s["session_date"]: s for s in calendar if s["open_at"]}
    cutoff = list(sessions.values())[-1]["close_at"]
    results, totals = [], Counter()
    for symbol in sample.symbols:
        days = {r["date"] for r in sample.daily(symbol)}
        check(days <= sessions.keys(), "HOLIDAY_BAR")
        actions = sample.actions(symbol)
        history = []
        rv = evaluate_history(sample, symbol, calendar, cutoff=cutoff, evaluated_at=stamp)
        check(not rv["eligible"] and not rv["point_in_time"], "HISTORICAL_ONLY")
        for v in rv["days"]:
            day = v["session_date"]
            session = sessions[day]
            close = instant(session["close_at"]).astimezone(ET).strftime("%H:%M")
            raw = sample.minutes(symbol, day, close=close)
            check(len(raw["missing"]) == v["minutes_missing"], "MINUTE_COUNTS")
            _rv_check(raw["bars"], v, history)
            if day not in days:
                check(not raw["bars"], "ABSENT_DAY")
                totals["absent_symbol_days"] += 1
                continue
            totals["symbol_days"] += 1
            daily = _day_check(raw["bars"], session, stamp, test_prefix=True)
            totals.update(dict(features=daily["features"], labels=daily["labels"],
                               minutes=len(raw["bars"]), gaps=v["minutes_missing"],
                               incomplete_targets=daily["unobserved"],
                               realized=int(v["rv_5min_bps2"] is not None),
                               har=int(v["har_inputs"] is not None),
                               profiles=int(v["profile_30m"] is not None),
                               action_days=int(day in actions)))
            results.append(dict(instrument=symbol, day=day, action=day in actions,
                                missing=raw["missing"], rv=v, factors=daily))
    report = dict(status="ENGINEERING_ONLY", point_in_time=False, eligible=False, effective_sessions=0,
                  cutoff=cutoff, verified_at=timestamp(), calendar_hash=digest(canonical(calendar)),
                  calendar_version=calendar[0]["calendar_version"], calendar_available_at=stamp,
                  archive_pin=pin, source="HistoricalData.net", counts=dict(totals), days=results,
                  limits=["NO_RECEIPT_TIMES", "NO_VERIFIED_HALTS", "NO_DEPTH", "NO_FILLS",
                          "SHORT_NORMALIZATION_HISTORY", "NO_MODEL_RELEASE"])
    verify_calendar(report)
    return report


def main():
    app = SafeParser(description=__doc__)
    app.add_argument("sample", type=Path)
    app.add_argument("output", type=Path)
    args = app.parse_args()
    try:
        private_dir(args.output)
        report = evaluate(args.sample, sys.stdin.readline(67).strip())
        target = args.output / ("evaluation-" + uuid4().hex + ".json")
        store_new(target, canonical(report))
        print("VERIFIED", "ENGINEERING_ONLY", "NO_SESSION_CREDIT")
        return 0
    except (OSError, IndexError, KeyError, TypeError, ValueError, RuntimeError, OverflowError):
        print("AUDIT_BLOCKED", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
