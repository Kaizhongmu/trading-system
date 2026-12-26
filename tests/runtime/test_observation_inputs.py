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

    def test_lagged_prior_return_changes_only_dependent_times_and_weak_update(self):
        from trading_system.runtime.daily_data import parameters
        from trading_system.runtime.daily_factors import weak
        from trading_system.core import instant

        a, b = lab.article(), lab.article(lab.APPLE)
        rule = dict(
            metric="return_bps",
            op="gt",
            threshold=50,
            condition="synthetic",
            horizon=2,
            unit="bps",
            source_ref=lab.ref(a),
        )
        rules = [rule, dict(rule, metric="close_position", threshold=0.8, unit="ratio")]
        source = lab.checked(a) + lab.checked(b) + lab.checked(lab.company([a, b], invalidations=rules))
        panel = lab.market()
        panel["2026-12-22"]["UNIT"].update(open=69, close=69, high=70, low=68)
        panel["2026-12-23"]["UNIT"].update(
            open=70, close=73.5, high=74.25, low=69, available_at=lab.clock("18:00")
        )
        panel[lab.DAY]["UNIT"].update(open=73, close=73.9, high=74, low=71)
        before = selected(lab.run(source, panel=panel, at=lab.clock("17:59")))
        self.assertIsNone(before["days"][-1]["return_bps"])
        self.assertFalse(before["inferences"])
        self.assertEqual([x["state"] for x in before["invalidation"]], ["unknown", "unknown"])
        result = lab.run(source, panel=panel, at=lab.clock("18:01"))
        obs = selected(result)
        stamps = obs["days"][-1]["field_at"]
        for k in ("gap_bps", "return_bps", "ma_distance_sigma"):
            self.assertEqual(stamps[k], lab.clock("18:00"))
        self.assertEqual(instant(stamps["close_position"]), instant(lab.clock("13:00")))
        self.assertEqual(obs["inferences"][0]["available_at"], lab.clock("18:00"))
        alerts = {x["rule"]["metric"]: x for x in obs["invalidation"]}
        self.assertEqual(alerts["close_position"]["state"], "unknown")
        self.assertEqual(alerts["return_bps"]["state"], "triggered")
        self.assertIn("REASSESS", result["gaps"])

        def components(t):
            return weak(
                result,
                lab.SETTINGS,
                panel,
                (0.5, 0.5),
                parameters(lab.SETTINGS)["defaults"],
                100,
                instant(lab.clock(t)),
            )["components"]

        self.assertNotIn("inference", components("17:59"))
        self.assertGreater(components("18:00")["inference"], 0)
        panel["2026-12-22"]["UNIT"].update(available_at=lab.clock("19:00"))
        latest = selected(lab.run(source, panel=panel, at=lab.clock("19:30")))
        self.assertEqual(latest["days"][-1]["field_at"]["return_bps"], lab.clock("18:00"))
        self.assertEqual(latest["days"][-1]["field_at"]["ma_distance_sigma"], lab.clock("19:00"))
        self.assertEqual(latest["inferences"][0]["available_at"], lab.clock("19:00"))

    def test_market_window_receipts_are_independent(self):
        panel = lab.market()
        stamp = lab.clock("18:30", "2026-11-05")
        panel["2026-10-30"]["UNIT"]["available_at"] = stamp
        o = selected(lab.run([], panel=panel, at=lab.clock("21:00", "2026-11-05"), target="2026-11-06"))
        row = o["days"][-1]
        self.assertEqual(row["field_at"]["return_bps"], row["available_at"])
        self.assertEqual(row["field_at"]["volume_ratio"], stamp)
        self.assertEqual(row["field_at"]["ma_distance_sigma"], stamp)

    def test_missing_adjustment_version_blocks_cross_day_and_card_only(self):
        import test_daily

        for bad in (None, "", " ", 7, False):
            panel = lab.market()
            for prices in panel.values():
                prices["UNIT"]["adjustment_version"] = bad
            row = selected(lab.run([], panel=panel))["days"][-1]
            self.assertIsNone(row["return_bps"])
            self.assertIsNone(row["ma_distance_sigma"])
            self.assertIsNotNone(row["close_position"])
            args = test_daily.sample()
            for prices in args["panel"].values():
                for x in prices.values():
                    x.update(adjustment="adjusted", adjustment_version=bad)
            self.assertIn("ADJUSTMENT_VERSION_MISSING", test_daily.card(args)["gaps"])
        for basis in ("raw", "adjusted"):
            for prices in args["panel"].values():
                for x in prices.values():
                    x.update(adjustment=basis, adjustment_version="ok" if basis == "adjusted" else None)
            self.assertIsNotNone(test_daily.card(args)["mu_id"])

    def test_either_basis_field_controls_observation_prior_first_slot_and_label(self):
        from unittest.mock import patch
        from trading_system.runtime.market_view import snapshot
        from trading_system.runtime.result import _bar

        for declaration, version in (("adjusted", None), ("adjusted", "fixture-1"), ("raw", None)):
            with self.subTest(kind=declaration, edition=version), TemporaryDirectory() as folder:
                b = Book(Path(folder) / "fixture", "fixture")
                try:
                    b.select(et(FIRST, "00:00").isoformat(), **SETTINGS)
                    e = Engine(b, FIRST, LAST)
                    write = e.feed.put
                    blocked = declaration == "adjusted" and not version

                    def price(x, **kwargs):
                        if x["kind"] == "daily":
                            x.pop("adjustment")
                            x["price_basis"] = declaration
                            if not version:
                                x.pop("adjustment_version")
                            if (
                                blocked
                                and x["symbol"] == "AAA"
                                and x["day"] == e.dates[FIRST]["previous_session"]
                            ):
                                for key in ("open", "high", "low", "close"):
                                    x[key] *= 0.5
                        return write(x, **kwargs)

                    with patch.object(e.feed, "put", side_effect=price):
                        fill(e, n=4)
                    at = et(FIRST, "09:32:08").isoformat()
                    e.run(through=at)
                    live = desk.project(b, at=at)
                    r = live["research"]
                    m = snapshot(b, SETTINGS, at)["instruments"][0]
                    obs = next(x for x in r["observations"] if x["symbol"] == "AAA")["days"][-1]
                    basis = r["observation_inputs"]["AAA"][obs["day"]]
                    self.assertEqual((m["basis"], basis["adjustment"]), (declaration, declaration))
                    self.assertEqual(m["edition_missing"], blocked)
                    self.assertEqual(basis["edition_missing"], blocked)
                    self.assertIsNotNone(obs["close_position"])
                    card = live["card"]
                    if blocked:
                        self.assertNotIn("return_1", m)
                        self.assertIsNone(obs["return_bps"])
                        self.assertFalse(card)
                        self.assertEqual(live["slot_status"]["state"], "STOPPED")
                        self.assertEqual(live["live"]["prediction"]["status"], "NO_PREDICTION")
                        self.assertIsNone(live["live"]["prediction"]["mean_bps"])
                        self.assertIn("ADJUSTMENT_VERSION_MISSING", b.read("daily", FIRST)["gaps"])
                        continue
                    self.assertEqual(live["slot_status"]["state"], "ISSUED")
                    self.assertEqual(live["live"]["prediction"]["card_version"], card["version"])
                    self.assertEqual("RAW_PRICES" in card["gaps"], declaration == "raw")
                    self.assertIsNotNone(obs["return_bps"])
                    self.assertIn("return_1", m)
                    closed = et(FIRST, "13:01").isoformat()
                    e.settle_received(closed)
                    match = next(
                        lab for key, _, lab in b.rows("daily", closed, labeled=True) if key == FIRST
                    )
                    self.assertEqual(match["basis"], declaration)
                    self.assertIsNotNone(match["on"])
                    prev, bar = e.feed.daily_pair(
                        b.read("daily", FIRST), e.dates[FIRST]["previous_session"], closed
                    )
                    self.assertEqual(_bar(bar)["adjustment"], declaration)
                    self.assertAlmostEqual(match["close"], 10000 * log(bar["close"] / prev["close"]))
                    b.verify()
                finally:
                    b.close()

    def test_market_chart_retains_last_candle_only_for_unversioned_adjustments(self):
        from trading_system.runtime.market_view import snapshot
        from unittest.mock import patch

        with TemporaryDirectory() as folder:
            b = Book(Path(folder) / "fixture", "fixture")
            e = Engine(b, FIRST, LAST)
            write = e.feed.put

            def edit(x, **kw):
                if x["kind"] == "daily" and x["symbol"] == "AAA":
                    x.pop("adjustment_version")
                return write(x, **kw)

            try:
                with patch.object(e.feed, "put", side_effect=edit):
                    fill(e, n=0)
                result = snapshot(b, SETTINGS, et(FIRST, "14:00").isoformat())
                x, y = result["instruments"][:2]
                self.assertTrue(x["edition_missing"])
                self.assertIsNotNone(x["close"])
                self.assertEqual(x["sessions"], 1)
                self.assertNotIn("return_1", x)
                self.assertIn("return_20", y)
            finally:
                b.close()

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
