"""Daily observations keep one price edition and present the exact decision-time inputs."""
from copy import deepcopy
from math import log
from pathlib import Path
from statistics import mean, stdev
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system.runtime.book import Book
from trading_system.runtime import desk
from trading_system.runtime.clock import et
from trading_system.runtime.engine import Engine
from trading_system.runtime.research_market import observation_inputs
from test_application import FIRST, LAST, SETTINGS, fill
import test_research_runtime as lab


def selected(r):
    return next(x for x in r["observations"] if x["symbol"] == "UNIT")


class Observations(TestCase):
    def test_same_day_facts_survive_without_cross_source_returns(self):
        panel = lab.market()
        old = panel[lab.DAY]["UNIT"]
        v = selected(lab.run([], panel=panel))["days"][-1]
        self.assertAlmostEqual(
            v["return_bps"], 10000 * log(old["close"] / panel["2026-12-23"]["UNIT"]["close"])
        )
        for change in (
            dict(source="other"),
            dict(adjustment_version="other"),
            dict(adjustment="raw"),
            dict(venue_scope="other"),
        ):
            panel[lab.DAY]["UNIT"] = dict(old, **change)
            for k in ("open", "high", "low", "close"):
                panel[lab.DAY]["UNIT"][k] *= 2
            now = selected(lab.run([], panel=panel))
            partial = now["days"][-1]
            for k in ("return_bps", "gap_bps", "ma_distance_sigma", "volume_ratio"):
                self.assertIsNone(partial[k])
            for k in ("open_position", "close_position"):
                self.assertAlmostEqual(partial[k], v[k])
            self.assertEqual(now["history"]["sample_count"], 0)
            self.assertFalse(now["inferences"])

    def test_price_change_in_middle_does_not_mix_historical_windows(self):
        panel = lab.market()

        def observe():
            return selected(
                lab.run([], panel=panel, at=lab.clock("23:59", "2026-11-05"), target="2026-11-06")
            )

        complete = observe()["days"][-1]
        self.assertGreater(complete["volume_ratio"], 0)
        panel["2026-10-30"]["UNIT"]["source"] = "other"
        short = observe()
        last = short["days"][-1]
        self.assertEqual(last["return_bps"], complete["return_bps"])
        self.assertIsNone(last["ma_distance_sigma"])
        self.assertIsNone(last["volume_ratio"])
        self.assertEqual(short["history"]["reason"], "INCOMPLETE_FEATURES")

    def test_attached_snapshot_and_day_edge_do_not_change_the_issued_card(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "fixture"
            b = Book(path, "fixture")
            try:
                b.select(et(FIRST, "00:00").isoformat(), **SETTINGS)
                e = Engine(b, FIRST, LAST)
                fill(e, n=4)
                at = et(FIRST, "09:32:08").isoformat()
                e.run(through=at)
                live = desk.project(b, at=at)
                r = live["research"]
                obs = next(x for x in r["observations"] if x["symbol"] == "AAA")["days"][-1]
                details = r["observation_inputs"]["AAA"][obs["day"]]
                self.assertEqual(details["volume_count"], 20)
                panel = e.feed.panel(SETTINGS, r["at"], r["target"])
                candles = [v["AAA"] for d, v in sorted(panel.items()) if d <= obs["day"]][-21:]
                self.assertEqual(details["snapshot_ref"], obs["snapshot_ref"])
                self.assertAlmostEqual(details["ma20"], mean(x["close"] for x in candles[1:]), places=12)
                sigma = stdev(log(y["close"] / x["close"]) for x, y in zip(candles, candles[1:]))
                self.assertAlmostEqual(sigma, details["sigma"])
                self.assertAlmostEqual(
                    obs["volume_ratio"], candles[-1]["volume"] / mean(x["volume"] for x in candles[:-1])
                )
                self.assertAlmostEqual(
                    obs["ma_distance_sigma"], (1 - details["ma20"] / details["close"]) / sigma
                )
                self.assertEqual(live["card"]["version"], live["live"]["prediction"]["card_version"])
                altered = deepcopy(r)
                for group in altered["observations"]:
                    if group["symbol"] == "AAA":
                        group["days"][-1]["snapshot_ref"] = "0" * 64
                self.assertNotIn(obs["day"], observation_inputs(e.feed, altered).get("AAA", {}))
                correction = dict(candles[-1], available_at=et(FIRST, "10:00").isoformat(), volume=400000)
                e.feed.put(correction)
                revised = desk.project(b, at=et(FIRST, "10:01").isoformat())
                self.assertEqual(r["observation_inputs"], revised["research"]["observation_inputs"])
                self.assertEqual(live["card"]["version"], revised["card"]["version"])
                b.verify()
            finally:
                b.close()
            b = Book(path, "fixture", readonly=True)
            try:
                self.assertEqual(
                    desk.project(b, at=at)["research"]["observation_inputs"], r["observation_inputs"]
                )
            finally:
                b.close()
