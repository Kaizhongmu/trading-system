"""Joint historical checks for a private set of explicitly licensed split-adjusted samples."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
import sys
from uuid import uuid4

from .core import ET, SafeParser, canonical, check, decode, digest, instant
from .shadow_exchange import private_dir, private_read, store_new, timestamp
from .split_sample import read_sample
from .split_windows import compare_day
from .trading_clock import calendar_rows

_COUNTS = ("exact", "different", "missing")


def _calendar(first, last, clock):
    """Use both exchanges. Never shift a night row to an inferred trading date."""
    rows = calendar_rows(first, last, available_at=clock)
    other = calendar_rows(first, last, available_at=clock, exchange="NASDAQ")
    fields = ("session_date", "session_type", "calendar_version", "open_at", "close_at")
    check(len(other) == len(rows) and all(a[k] == b[k] for a, b in zip(rows, other) for k in fields),
          "SPLIT_SESSION_CONFLICT")
    return rows, dict(first=first.isoformat(), last=last.isoformat(),
                      version=rows[0]["calendar_version"], available_at=clock,
                      sha256=digest(canonical([rows, other])))


def _partition(entries, sessions):
    by_date = {s["session_date"]: s for s in sessions}
    joined = defaultdict(dict)
    outside = {}
    for name, item in entries.items():
        excluded = {}
        for frequency in ("1min", "5min"):
            counts = Counter()
            for t, bar in item[frequency].items():
                key = t.astimezone(ET).date().isoformat()
                session = by_date[key]
                if not session["open_at"]:
                    counts["closed_date"] += 1
                elif t < instant(session["open_at"]):
                    counts["before_open"] += 1
                elif t >= instant(session["close_at"]):
                    counts["at_or_after_close"] += 1
                elif session["session_type"] != "regular":
                    counts["short_session"] += 1
                else:
                    joined[key].setdefault(name, {"1min": {}, "5min": {}})[frequency][t] = bar
            excluded[frequency] = dict(counts)
        outside[name] = excluded
    return joined, outside


def _daily(entries, sessions):
    panels, outside = _partition(entries, sessions)
    results = []
    skipped = {}
    for session in sessions:
        day = session["session_date"]
        if session["session_type"] != "regular":
            skipped[day] = session["session_type"]
            continue
        check(instant(session["close_at"]) <= instant(session["available_at"]), "INCOMPLETE_DAY")
        by_name = {n: panels[day].get(n, {"1min": {}, "5min": {}}) for n in entries}
        results.append(compare_day(by_name, session))
    check(results, "NO_REGULAR_SESSION")
    summary = dict(regular_days=len(results), joint_days=sum(r["joint"] is not None for r in results),
                   joint_slots=sum(r["joint"]["slots"] for r in results if r["joint"]))
    for key in _COUNTS:
        summary[key] = sum(p["comparison"][key] for r in results for p in r["panels"].values())
    summary["gaps"] = {frequency: sum(len(p["missing_" + frequency])
                                      for r in results for p in r["panels"].values())
                       for frequency in ("1min", "5min")}
    return dict(days=results, skipped=skipped, outside=outside, summary=summary)


def _replay(directory, pins, clock):
    check(type(pins) is dict and len(pins) == 4 and len(set(pins.values())) == 4, "SAMPLE_GROUP")
    entries = {symbol: read_sample(directory, symbol, pins[symbol]) for symbol in sorted(pins)}
    check(Counter(e["meta"]["kind"] for e in entries.values()) == {"stock": 2, "etf": 2}
          and all(instant(e["meta"]["stored_at"]) <= instant(clock) for e in entries.values()),
          "SAMPLE_SCOPE")
    bounds = [dt.date() for e in entries.values() for f in ("1min", "5min")
              for dt in (next(iter(e[f])), next(reversed(e[f])))]
    first, last = min(bounds), max(bounds)
    # Two published weeks may include the prior evening. Reject mixed vintages.
    check(last - first <= timedelta(days=14), "SAMPLE_SPAN")
    sessions, calendar = _calendar(first, last, clock)
    provenance = {s: dict(pin=pins[s], meta=e["meta"], members=e["members"],
                          coverage=e["coverage"]) for s, e in entries.items()}
    return dict(schema="split-replay-v1", calendar=calendar, sources=provenance,
                adjustment="split_adjusted", point_in_time=False, effective_sessions=0,
                training=False, prediction=False, eligible=False, **_daily(entries, sessions))


def evaluate(directory: Path, pins: dict) -> dict:
    private_dir(directory)
    clock = timestamp()
    data = _replay(directory, pins, clock)
    completed = timestamp()
    check(instant(clock) <= instant(completed), "REPLAY_CLOCK")
    return dict(data, verified_at=completed)


def verify(directory: Path, report: Path, pin: str):
    private_dir(directory)
    check(type(pin) is str and len(pin) == 64, "REPLAY_PIN")
    raw = private_read(report, pin)
    data = decode(raw)
    start, finish = data["calendar"]["available_at"], data["verified_at"]
    check(instant(start) <= instant(finish) <= instant(timestamp()), "REPLAY_CLOCK")
    pins = {s: info["pin"] for s, info in data["sources"].items()}
    rebuilt = dict(_replay(directory, pins, start), verified_at=finish)
    check(raw == canonical(rebuilt), "REPLAY_MISMATCH")
    return rebuilt["summary"]


def main():
    parser = SafeParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="private sample directory")
    parser.add_argument("destination", type=Path, help="private output folder, or report to verify")
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    try:
        if args.verify:
            verify(args.directory, args.destination, sys.stdin.readline(67).strip())
            print("VERIFIED PRIVATE EVALUATION ONLY")
        else:
            private_dir(args.destination)
            data = evaluate(args.directory, decode(sys.stdin.buffer.read(4096)))
            path = args.destination / ("split-" + uuid4().hex + ".json")
            pin = store_new(path, canonical(data))
            print("SEALED", path.name, pin, "NO SESSION CREDIT")
        return 0
    except (TypeError, KeyError, IndexError, ValueError, OSError, OverflowError, AttributeError,
            ImportError, ArithmeticError):
        print("SPLIT_REPLAY_BLOCKED", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
