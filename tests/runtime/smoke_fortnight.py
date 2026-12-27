"""RT91-F. Run with .venv/bin/python -B tests/runtime/smoke_fortnight.py.

Anonymous engineering exercise only. No live prices, source rights or shadow credit.
"""
from collections import Counter
from contextlib import ExitStack, closing
from datetime import timedelta
from math import log, sin, isclose
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
import test_application as app
from test_application import fill as seed
from test_bar_clock import ArchivedClock
from trading_system.core import canonical, decode, digest, instant
from trading_system.runtime import result, workspace
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et
from trading_system.runtime.inputs import names
from trading_system.slots import MINUTE

FIRST, LAST = "2026-12-11", "2026-12-24"
AS_OF = et(LAST, "23:59:59").isoformat()
RUN = "synthetic-rt91-f"
KEY = FIRST + "/0"
SYMBOLS = names(app.SETTINGS)[:3]


def fill(engine, n):
    """Use the existing daily history and first session, extending only the missing bars."""
    seed(engine, n=390)
    with engine.b.transaction():
        for day, row in engine.dates.items():
            if not FIRST < day <= LAST or not row["open_at"]:
                continue
            start, end = instant(row["open_at"]), instant(row["close_at"])
            for i in range(8 if day == LAST else 0, (end - start) // MINUTE):
                t = start + i * MINUTE
                for j, symbol in enumerate(SYMBOLS):
                    # Hold out one sector input at 12:54 and one stock outcome at 12:58.
                    if day == LAST and (j, i) in ((2, 203), (0, 207)):
                        continue
                    p = 75 + j + 0.1 * sin(i * 0.12 + j)
                    engine.feed.put(
                        dict(
                            kind="minute",
                            fixture=True,
                            source="fixture",
                            day=day,
                            symbol=symbol,
                            start=t.isoformat(),
                            end=(t + MINUTE).isoformat(),
                            available_at=(t + MINUTE + timedelta(seconds=2)).isoformat(),
                            open=p - 0.003,
                            close=p,
                            low=p - 0.005,
                            high=p + 0.007,
                            volume=101 + i,
                        )
                    )


def pause(home, folder):
    # The tagged research-bars test adapter is the only simulated receipt clock in replay.
    sample = ArchivedClock()
    sample.home, sample.received = home, et(LAST, "13:05").isoformat()
    with ExitStack() as stack:
        stack.callback(sample.doCleanups)
        with patch.multiple(app, FIRST=FIRST, LAST=LAST, fill=fill):
            ref = sample.catalog()
        reading = None

        def begin(day):
            nonlocal reading
            if day == FIRST:
                reading = stack.enter_context(closing(Book(folder, "replay", readonly=True)))

        def stop():
            return reading is not None and bool(reading.read("slot", KEY))

        paused = workspace.replay(
            home,
            RUN,
            settings=app.SETTINGS,
            bar_study=ref,
            publish=False,
            stop=stop,
            start=FIRST,
            end=LAST,
            as_of=AS_OF,
            on_day=begin,
        )
        assert paused == dict(run=RUN, stopped=True)
        assert not (folder / "report.json").exists()
        row = reading.read("slot", KEY)
        p = row["prediction"]
        assert p["mean_bps"] is not None and instant(p["issued_at"]) == et(FIRST, "09:32:08")
        assert reading.recorded("slot", KEY, AS_OF) is None
        assert instant(p["horizon_end"]) == et(FIRST, "09:38")
        assert p["digest"] == digest(canonical({k: v for k, v in p.items() if k != "digest"}))
        print(
            f"paused {p['issued_at']} prior={p['card_version'][:12]} prediction={p['digest']} labels=0",
            flush=True,
        )
        return p, (folder / "plan.json").read_bytes()


def run():
    os.umask(0o077)
    started = monotonic()
    with TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        folder = home / "replays" / RUN
        print(f"{RUN} {FIRST}..{LAST} synthetic OHLCV, simulated receipts, ET", flush=True)
        prediction, plan = pause(home, folder)
        cmd = [
            str(ROOT / "trade"),
            "resume",
            "--root",
            str(home),
            "--archive",
            str(home / "empty"),
            "--run",
            RUN,
        ]
        print(f"new process at {monotonic() - started:.1f}s", flush=True)
        response = subprocess.check_output(cmd, cwd=ROOT)
        summary = decode(response)
        print(f"resume and evaluation completed in {monotonic() - started:.1f}s", flush=True)
        report = workspace.read_report(home, RUN)
        assert summary["plan"] == report["plan"] == digest(plan)
        print("plan", digest(plan), "runtime", report["code"], flush=True)
        assert plan == (folder / "plan.json").read_bytes() and summary["counts"] == report["counts"]
        assert (folder / "evaluation.md").is_file()
        assert not (home / "latest.json").exists() and not (home / "local").exists()
        with closing(Book(folder, "replay", readonly=True)) as book:
            audit(book, report, prediction)
    print(f"elapsed={monotonic() - started:.1f}s")


def audit(book, report, prediction):
    assert report["mode"] == "replay" and not (
        report["production"] or report["orders"] or report["live_shadow_days"]
    )
    bundle = report["initialization"]["bar_study"]
    assert bundle["actual_latency"] is False and bundle["shadow_credit"] == 0
    assert book.read("slot", KEY)["prediction"] == prediction
    assert book.recorded("slot", KEY, et(FIRST, "09:38:07").isoformat()) is None
    label = book.recorded("slot", KEY, AS_OF)
    assert instant(label["available_at"]) == et(FIRST, "09:38:08")
    expected = 10000 * log((75 + 0.1 * sin(7 * 0.12)) / (75 + 0.1 * sin(0.12)))
    assert isclose(label["actual_bps"], expected, abs_tol=1e-8)
    print(
        f"resumed {label['available_at']} prediction={prediction['digest']} mean={prediction['mean_bps']:.6f} actual={expected:.6f} bps"
    )

    # Check every target against its own time and journal key, not the report totals alone.
    seen, matured = set(), Counter()
    for key, row, outcome in book.rows("slot", AS_OF, labeled=True):
        assert key not in seen
        seen.add(key)
        assert (
            instant(row["end"]) + 6 * MINUTE
            == instant(outcome["end"])
            <= instant(outcome["available_at"])
        )
        matured[row["day"]] += 1
    counts = report["counts"]
    assert KEY in seen and len(seen) == counts["labeled"]
    assert counts["sessions"] == 10 and counts["planned"] == counts["checked"] == 1830
    assert len(report["days"]) == 14
    assert counts["daily"] == counts["settled"] == 10
    weekends = {"2026-12-12", "2026-12-13", "2026-12-19", "2026-12-20"}
    print("day planned stock_bars market_bars sector_bars observed_slots issued labeled scored withheld")
    table = []
    for row in report["days"]:
        day = row["day"]
        review = book.read("review", day)
        n = review["six_minutes"]["model"]["n"] if review else 0
        assert n == matured[day] - row["clock_warmup_labeled"]
        bars = [bundle["counts"][s].get(day, 0) for s in SYMBOLS]
        values = [
            row["planned"],
            *bars,
            row["observed_slots"],
            row["issued"],
            row["labeled"],
            n,
            row["checked"] - row["issued"],
        ]
        if day in weekends:
            assert values == [0] * 9
        elif day == LAST:
            assert values == [102, 209, 210, 209, 101, 101, 100, 100, 1]
        else:
            assert values == [192, 390, 390, 390, 192, 192, 192, 192, 0]
        print(day, *values)
        table.append(values)
    total = [sum(column) for column in zip(*table)]
    print("total", *total)
    minute = report["accuracy"]["six_minutes"]
    assert total == [1830, 3719, 3720, 3719, 1829, 1829, 1828, 1828, 1]
    assert total[7] == minute["model"]["n"]
    assert minute["paired"] == 0
    print(
        "common_pairs",
        minute["paired"],
        "daily_issued",
        counts["daily"],
        "daily_labeled",
        counts["settled"],
    )
    stop = book.read("slot", LAST + "/101")["prediction"]
    print("early_close", stop["status"], stop["gaps"])
    assert stop["mean_bps"] is None and stop["status"] == "NO_PREDICTION"
    assert any("SECTOR" in gap for gap in stop["gaps"])
    assert book.recorded("slot", LAST + "/100", AS_OF) is None
    detail = result.project(book, AS_OF, symbol=SYMBOLS[0], day=FIRST, slot=0)
    train, activation = detail["training"], detail["next_activation"]
    assert detail["prediction_ref"] == prediction["digest"] and train["label_known"]
    following = book.read("slot", activation["day"] + "/0")["prediction"]
    assert activation["day"] == "2026-12-14"
    assert train["samples"] == 192 and train["learning_reason"] == "NO_ELIGIBLE_NEW_EVIDENCE"
    assert not train["active"] and not train["shadow"]
    assert following["model_version"] == activation["model_version"] == prediction["model_version"]
    assert following["card_version"] != prediction["card_version"]
    assert following["card_version"] == activation["card_version"]
    print(
        f"learned {train['at']} samples={train['samples']} reason={train['learning_reason']} "
        f"decisions={train['decisions']} active={train['active']} shadow={train['shadow']}"
    )
    print(
        f"next {following['issued_at']} prior={following['card_version'][:12]} "
        f"model={prediction['model_version'][:12]}->{following['model_version'][:12]} "
        f"shadow_days={report['live_shadow_days']}"
    )


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O to enable the verification checks.")
    run()
