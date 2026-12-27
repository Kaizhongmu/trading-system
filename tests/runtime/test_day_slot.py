"""Closed daily and intraday candles, point-in-time configuration and research-only archive gaps."""
from copy import deepcopy
from math import erfc, exp, sqrt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system.runtime import bar_replay, candle_signal as cs, day_slot, guard, daily_result
from trading_system.runtime.book import Book, selection
from trading_system.runtime.clock import et
from trading_system.runtime.daily_data import pin
from trading_system.slot_candles import _shape as bar
import test_daily as daily


class Candles(TestCase):
    def test_confirm_and_invalidate_never_revise_initial_signal(self):
        params = cs.parameters({})
        decline = [bar(131 - i, 132 - i, 129 - i, 130 - i) for i in range(18)]
        candles = decline + [bar(111, 115, 110, 114)]

        def engulf(bars):
            detail = cs.score(bars, params)
            return next(t for t in detail["turns"] if t["name"] == "bullish_engulfing")

        pending = engulf(candles)
        self.assertEqual((pending["state"], pending["score"]), ("pending", params["unconfirmed"]))
        for close, state, score in [(116, "confirmed", 1), (109, "invalidated", 0), (115, "expired", 0)]:
            newer = engulf(candles + [bar(114, 117, 108, close)])
            self.assertEqual((newer["state"], newer["score"]), (state, score))
        self.assertEqual(engulf(candles), pending)

    def test_neutral_gap_and_flat_not_mistaken_for_reversal(self):
        p = cs.parameters({})
        neutral = bar(15, 17, 13, 15)
        self.assertIn("doji", cs.score([neutral], p)["flags"])
        self.assertEqual(cs.score([neutral], p)["score"], 0)
        self.assertIsNone(cs.score([bar(12, 12, 12, 12)], p)["score"])
        bars = [bar(10, 11, 9, 10), neutral]
        kept = cs.score(bars + [bar(14, 15, 10, 12)], p)
        self.assertEqual(kept["window"], dict(direction=1, lower=11, upper=13, age=1))
        self.assertIsNone(cs.score(bars + [bar(14, 15, 9, 10)], p)["window"])
        self.assertIsNone(cs.score([], p)["score"])

    def test_full_day_price_anchor_frozen_parameters_and_single_effect(self):
        args = daily.sample()
        last = args["panel"][next(reversed(args["panel"]))]["AA"]
        last.update(open=40, high=41, low=39.95, close=40.95)
        base = daily.estimate(args)
        card = daily.card(args, base)
        d = card["day_slot"]
        c = d["candle"]
        self.assertEqual(d["through"], card["window_end"])
        self.assertEqual(d["target"], args["target"])
        self.assertEqual(d["days"], 22)
        self.assertGreater(c["score"], 0)
        self.assertEqual(d["parameters"]["daily_weight"], 0.2)
        delta = 0.1 * d["scale_bps"] * c["score"]
        self.assertAlmostEqual(d["contribution_bps"], delta)
        self.assertAlmostEqual(card["weak"]["id"] - card["weak"]["id_before_candle"], 2 * delta)
        self.assertAlmostEqual(card["mu_close"], card["mu_on"] + card["mu_id"])
        self.assertAlmostEqual(d["p_up"], erfc(-card["mu_close"] / d["sigma_close"] / sqrt(2)) / 2)
        self.assertAlmostEqual(
            card["previous_close"] * exp(card["mu_close"] / 1e4), card["implied_close"]
        )
        self.assertEqual(
            daily_result.breakdown(None, args["settings"], card, base, panel=args["panel"])["day_slot"], d
        )
        bad = deepcopy(card)
        bad["day_slot"]["parameters"]["daily_weight"] = 0.21
        bad["version"] = pin({k: v for k, v in bad.items() if k != "version"})
        with self.assertRaisesRegex(ValueError, "CANDLE_CONFIG"):
            daily_result.breakdown(None, args["settings"], bad, base, panel=args["panel"])
        args["settings"]["candle"] = {"daily_weight": 0}
        changed = daily.card(args)
        self.assertNotEqual(d["parameters"]["ref"], changed["day_slot"]["parameters"]["ref"])
        self.assertAlmostEqual(card["mu_close"] - changed["mu_close"], delta)
        self.assertEqual(d["parameters"]["daily_weight"], 0.2)

    def test_missing_previous_day_and_invalid_weights(self):
        args = daily.sample()
        del args["panel"][max(args["panel"])]
        d = daily.card(args)["day_slot"]
        self.assertEqual((d["status"], d["contribution_bps"], d["p_up"]), ("lagged", None, None))
        self.assertEqual(d["heat"], {"status": "unavailable"})
        for bad in [False, 1.001, float("nan"), -1]:
            with self.assertRaisesRegex(ValueError, "CANDLE_PARAMETERS"):
                selection("AA", "MB", "SC", candle=dict(daily_weight=bad))

    def test_heat_adjusts_for_early_close_and_settles_only_matching_target(self):
        args = daily.sample(target="2026-11-27")
        for group in args["panel"].values():
            group["AA"]["volume"] = 3900
        cal = {row["session_date"]: row for row in args["calendar"]}
        card = daily.card(args)
        heat = card["day_slot"]["heat"]
        self.assertEqual(heat["reference_per_minute"], 10)
        self.assertEqual(heat["samples"], 16)
        self.assertEqual(heat["events"], 0)
        self.assertAlmostEqual(heat["probability"], 5 / 18 / 21)
        target = cal[card["target"]]
        label = day_slot.settle(card, {"volume": 3150}, target, -10)["day_slot"]
        self.assertAlmostEqual(label["ratio"], 1.5)
        self.assertTrue(label["hot"])
        self.assertAlmostEqual(label["heat_brier"], (heat["probability"] - 1) ** 2)
        self.assertAlmostEqual(label["up_brier"], card["day_slot"]["p_up"] ** 2)
        self.assertAlmostEqual(label["error_bps"], -10 - card["mu_close"])
        empty = day_slot.settle(card, {}, target, None)["day_slot"]
        self.assertNotIn("heat_brier", empty)
        self.assertNotIn("up_brier", empty)
        with self.assertRaisesRegex(ValueError, "CANDLE_DAY_SCOPE"):
            day_slot.settle(card, {}, cal["2026-11-30"], None)

    def test_intraday_uses_only_the_prior_closed_slot_and_resets_after_halt(self):
        p = cs.parameters({})
        rows = [dict(open=100, high=102, low=99, close=101.8) for i in range(14)]
        start = et("2026-11-30", "09:30")

        def point(n, reset=0):
            return cs.minute(rows[:n], reset, start, 2, p)

        self.assertIsNone(point(2)["score"])
        self.assertEqual(point(4)["periods"]["6"]["status"], "warming")
        last = point(14)
        self.assertTrue(
            all(x["end"] == et("2026-11-30", "09:42").isoformat() for x in last["periods"].values())
        )
        score = sum(last["periods"][k]["score"] * w for k, w in [("2", 0.5), ("6", 0.3), ("12", 0.2)])
        self.assertAlmostEqual(cs.component(dict(candle=last), 20), score)
        rows[-1]["close"] = 99.0
        self.assertEqual(point(14), last)
        self.assertIsNone(point(14, 11)["score"])
        self.assertIsNone(cs.component({}, 20))


class Coverage(TestCase):
    def exercise(self, mode, policy, gap, part="PART2"):
        with TemporaryDirectory() as tmp:
            book = Book(Path(tmp).resolve() / mode, mode)
            try:
                stamp = et("2026-11-27", "09:34:08").isoformat()
                next_day = et("2026-11-30", "09:32:08").isoformat()
                study = dict(
                    version=bar_replay.VERSION,
                    coverage_scope=policy,
                    actual_latency=False,
                    shadow_credit=0,
                )
                where = {"bar_study": study}
                plan = dict(production=False, scope="isolated", initialization=where, sources=where)
                book.once("plan", stamp, lambda: book.send("plan", "plan", plan))
                book.once("halt", stamp, lambda: guard.trip(book, stamp, part, "AA", gap))
                self.assertTrue(guard.outstanding(book, stamp, "AA", part))
                self.assertFalse(
                    book.conn.execute("select 1 from labels where topic='incident'").fetchone()
                )
                return bool(guard.outstanding(book, next_day, "AA", part))
            finally:
                book.close()

    def test_expire_only_known_archive_gaps_in_the_new_research_mode(self):
        gap = ["SYMBOL_MISSING_OR_DUPLICATE_MINUTE"]
        self.assertFalse(self.exercise("replay", "session", gap))
        self.assertFalse(self.exercise("replay", "session", ["T18_DAILY_MISSING"]))
        self.assertTrue(self.exercise("replay", "session", ["T18_DAILY_MISSING"], "PART1"))
        self.assertTrue(self.exercise("replay", "session", gap + ["LATE_COMPUTE"]))
        self.assertTrue(self.exercise("replay", None, gap))
        self.assertTrue(self.exercise("local", "session", gap))
        self.assertTrue(self.exercise("fixture", "session", gap))
