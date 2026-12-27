"""The W6 candidate uses one unbroken, same-issue prefix of closed R1 packets."""
from contextlib import closing
from copy import deepcopy
from math import log
from pathlib import Path
from statistics import NormalDist
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system.core import canonical, instant
from trading_system.runtime import minute_residual, minute_window
from trading_system.runtime.book import Book
from trading_system.runtime.engine import Engine
from trading_system.slots import HORIZON
from test_application import FIRST, LAST, SETTINGS, fill
from test_minute_residual import reseal
from test_recovery import stamp


def refresh(item, daily):
    """Create an internally consistent alternate packet for cross-issue tests."""
    f, p = item["features"], item["prediction"]
    reseal(f)
    p["features_digest"] = f["digest"]
    reseal(p)
    trial = minute_residual.residual_comparison(
        "fixture", p, daily["card"], f, at=item["at"], parameters=daily["minute_residual_parameters"]
    )
    if trial is None:
        raise AssertionError("expected valid individual receipt")
    item["residual_comparison"] = trial


class MinuteWindow(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = {}
        for width in (1, 2, 3, 6):
            with TemporaryDirectory() as folder, closing(Book(Path(folder) / "fixture", "fixture")) as b:
                b.select(stamp(), **dict(SETTINGS, minutes=width))
                engine = Engine(b, FIRST, LAST)
                fill(engine, n=12)
                at = stamp(t="09:42:08")
                engine.run(through=at)
                day = b.read("daily", FIRST)
                rows = [b.read("slot", FIRST + "/" + str(i)) for i in range(12 // width)]
                minutes = engine.feed.minutes(day["settings"], at, FIRST, stamp(t="09:42"))
                cls.cases[width] = day, rows, minutes

    def test_closed_window_against_independent_prices_all_widths_and_later_starts(self):
        for width, (day, rows, minutes) in self.cases.items():
            card = day["card"]
            n = 6 // width
            for stop in (n, 2 * n):
                with self.subTest(width=width, stop=stop):
                    row = rows[stop - 1]
                    previous = rows[stop - n : stop - 1]
                    original = canonical([day, row, previous])
                    result = minute_window.comparison("fixture", row, day, previous)
                    self.assertEqual(result["status"], "research")
                    self.assertEqual(result["version"], "SV136-W6")
                    self.assertEqual(
                        instant(result["window_end"]) - instant(result["window_start"]), HORIZON
                    )
                    self.assertEqual(
                        instant(result["horizon_end"]) - instant(result["window_end"]), HORIZON
                    )
                    self.assertEqual(result["issued_at"], row["at"])
                    self.assertEqual(result["slots"], n)
                    returns = []
                    for k in ("symbol", "market", "sector"):
                        bars = minutes[day["settings"][k]]
                        start = bars[0]["open"] if stop == n else bars[5]["close"]
                        returns.append(10000 * log(bars[stop * width - 1]["close"] / start))
                    e = (
                        returns[0] - card["beta_market"] * returns[1] - card["beta_sector"] * returns[2]
                    ) / n
                    self.assertAlmostEqual(result["window_bps"], e, places=9)
                    p = row["prediction"]
                    risk = p["sigma_bps"]
                    # Opening window, rank unavailable. Use the frozen R1 prior.
                    shift = max(-0.5 * risk, min(0.5 * risk, -0.0625 * e))
                    mean = p["mean_bps"] - p["drift"] + shift
                    self.assertAlmostEqual(result["mean_bps"], mean, places=9)
                    self.assertAlmostEqual(result["p_up"], NormalDist().cdf(mean / risk))
                    self.assertEqual(result["sigma_bps"], risk)
                    if width == 6:
                        for k in ("mean_bps", "p_up", "drift"):
                            self.assertEqual(result[k], row["residual_comparison"][k])
                    self.assertEqual(original, canonical([day, row, previous]))

    def test_missing_slots_gaps_clock_scope_and_individual_receipts(self):
        day, rows, _ = self.cases[2]
        target = rows[2]
        for row in rows[:2]:
            trial = minute_window.comparison("fixture", row, day, [])
            self.assertEqual(trial["gap"], "SHORT_WINDOW")
            self.assertIsNone(trial["mean_bps"])
        for previous in ([], [rows[0], None], [rows[0], {}]):
            trial = minute_window.comparison("fixture", target, day, previous)
            self.assertEqual(trial["gap"], "WINDOW_GAP")
        for field in (
            "wrong_slot",
            "later",
            "cutoff",
            "symbol",
            "selection",
            "digest",
            "source",
            "basis",
            "model",
            "reset",
            "r1",
        ):
            with self.subTest(field=field):
                previous = deepcopy(rows[:2])
                first = previous[0]
                f = first["features"]
                if field == "wrong_slot":
                    previous.reverse()
                elif field == "later":
                    previous[0] = rows[3]
                elif field == "cutoff":
                    first["input_cutoff"] = stamp(t="09:32:30")
                elif field in ("symbol", "selection"):
                    first[field] = "OTHER"
                elif field == "digest":
                    f["raw"]["market_bps"] += 1
                elif field == "r1":
                    first["residual_comparison"]["mean_bps"] += 1
                else:
                    if field == "source":
                        f["quality"]["feeds"]["market"]["source"] = "different"
                    elif field == "basis":
                        f["quality"]["feeds"]["sector"]["basis"][0] = "other"
                    elif field == "model":
                        first["prediction"]["state_digest"] = "c" * 64
                    elif field == "reset":
                        f["quality"]["restart_minute"] = 1
                    refresh(first, day)
                trial = minute_window.comparison("fixture", target, day, previous)
                self.assertEqual(trial["status"], "blocked")
                self.assertEqual(
                    trial["gap"], "WINDOW_RESTART" if field == "reset" else "WINDOW_MISMATCH"
                )
                self.assertIsNone(trial["p_up"])

    def test_only_exactly_recorded_candidates_are_visible(self):
        day, rows, _ = self.cases[2]
        previous = rows[:2]
        trial = minute_window.comparison("fixture", rows[2], day, previous)
        row = dict(rows[2], window_comparison=trial)
        legacy = dict(row)
        del legacy["window_comparison"]
        self.assertEqual(minute_window.recorded("fixture", row, day, previous), trial)
        self.assertIsNone(minute_window.recorded("fixture", legacy, day, previous))
        self.assertIsNone(minute_window.recorded("replay", row, day, previous))
        self.assertIsNone(minute_window.comparison("local", row, day, previous))
        self.assertIsNone(
            minute_window.comparison("fixture", dict(row, residual_comparison=None), day, previous)
        )
        for k, v in (
            ("status", "blocked"),
            ("mean_bps", 0),
            ("inputs_digest", "changed"),
            ("p_up", float("nan")),
        ):
            bad = dict(row, window_comparison=dict(trial, **{k: v}))
            self.assertIsNone(minute_window.recorded("fixture", bad, day, previous))
        revised = deepcopy(previous)
        revised[0]["features"]["quality"]["feeds"]["symbol"]["available_at"] = stamp(t="09:32:05")
        refresh(revised[0], day)
        second = minute_window.comparison("fixture", row, day, revised)
        self.assertEqual(second["mean_bps"], trial["mean_bps"])
        self.assertNotEqual(second["inputs_digest"], trial["inputs_digest"])
        self.assertIsNone(minute_window.recorded("fixture", row, day, revised))

    def test_read_a_sealed_prefix_again_after_labels_and_late_correction(self):
        with TemporaryDirectory() as folder:
            root = Path(folder) / "fixture"
            with closing(Book(root, "fixture")) as b:
                b.select(stamp(), **SETTINGS)
                engine = Engine(b, FIRST, LAST)
                fill(engine, n=12)
                at = stamp(t="09:36:08")
                engine.run(through=at)
                row = b.read("slot", FIRST + "/2")
                day = b.read("daily", FIRST)
                earlier = minute_window.history(b, row, day)
                self.assertEqual([r["slot"] for r in earlier], [0, 1])
                issued = minute_window.comparison(b.mode, row, day, earlier)
                self.assertIsNone(b.recorded("slot", FIRST + "/2", at))
                observed = engine.feed.price("AAA", FIRST, at, end=stamp(t="09:32"))
                engine.feed.put(dict(observed, available_at=stamp(t="09:36:30"), high=84, close=83))
                engine.run(through=stamp(t="09:44:08"))
            with closing(Book(root, "fixture", readonly=True)) as b:
                self.assertIsNotNone(b.recorded("slot", FIRST + "/2", stamp(t="09:44:08")))
                row = b.read("slot", FIRST + "/2")
                day = b.read("daily", FIRST)
                self.assertEqual(
                    minute_window.comparison(b.mode, row, day, minute_window.history(b, row, day)), issued
                )
