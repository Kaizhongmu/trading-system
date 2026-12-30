"""Recreate a local estimate from the original series without writing any research state."""
from copy import deepcopy
from math import fsum, log, sqrt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import instant
from trading_system.runtime import daily_result, result
from trading_system.runtime.daily_data import pin

import test_company_handoff as case
import test_daily as estimates


class DailyResult(TestCase):
    def test_late_sector_cannot_create_a_close_probability_or_vote_in_the_journal(self):
        from test_application import FIRST, LAST, SETTINGS, fill
        from trading_system.runtime.book import Book
        from trading_system.runtime.clock import et
        from trading_system.runtime.engine import Engine

        with TemporaryDirectory() as folder:
            book = Book(Path(folder).resolve() / "fixture", "fixture")
            try:
                book.select(et(FIRST, "00:00").isoformat(), **SETTINGS)
                engine = Engine(book, FIRST, LAST)
                previous = engine.dates[FIRST]["previous_session"]
                put = engine.feed.put

                def delay(row):
                    if row["kind"] == "daily" and row["day"] == previous and row["symbol"] == "CCC":
                        row["available_at"] = et(FIRST, "11:20").isoformat()
                    return put(row)

                with patch.object(engine.feed, "put", side_effect=delay):
                    fill(engine, n=1)
                engine.run(through=et(FIRST, "13:07").isoformat())
                before = book.verify()
                for clock, status in (("10:00", "pending"), ("13:07", "mature")):
                    view = result.project(book, et(FIRST, clock).isoformat(), symbol="AAA", day=FIRST)
                    self.assertEqual((view["status"], view["day_slot"]["status"]), (status, "lagged"))
                    self.assertIsNone(view["day_slot"]["p_up"])
                    points = {v["target"]: v for v in view["points"]}
                    close = points["close"]["model"]
                    self.assertIsNone(close["p_up"])
                    self.assertIsNone(close["hit"])
                    self.assertIsNotNone(points["intraday"]["model"]["p_up"])
                    self.assertIsNotNone(points["overnight"]["model"]["p_up"])
                self.assertAlmostEqual(close["error_bps"], points["close"]["actual_bps"] - close["mean_bps"])
                self.assertIsNotNone(close["log_score"])
                controls = {x["method"]: x for x in points["close"]["controls"]}
                self.assertIsNone(controls["frozen"]["p_up"])
                self.assertIsNone(controls["frozen"]["hit"])
                self.assertEqual(controls["zero"]["p_up"], 0.5)
                self.assertNotIn("up_brier", view["day_outcome"])
                self.assertEqual(book.verify(), before)
            finally:
                book.close()

    def test_exact_inputs_and_components_for_regular_and_early_closes(self):
        for target, bars in (("2026-12-07", 195), ("2026-12-24", 105)):
            with self.subTest(target=target):
                args = estimates.sample(target)
                base = estimates.estimate(args)
                card = estimates.card(args, base)
                cfg = args["settings"]
                out = daily_result.breakdown(None, cfg, card, base, panel=args["panel"])
                on, intra = out["terms"]["on"], out["terms"]["id"]
                self.assertAlmostEqual(on["market"], 3 * base["beta_market"])
                self.assertAlmostEqual(on["sector"], 4 * base["beta_sector"])
                self.assertEqual(len(out["slots"]), bars)
                self.assertEqual((instant(out["end"]) - instant(out["session"])).seconds, 120 * bars)
                self.assertAlmostEqual(sqrt(fsum(x * x for x in out["slots"])), card["sigma_day"])
                raw = out["inputs"]["MB"]
                self.assertEqual(len(raw), 22)
                index = fsum(1e4 * log(v["close"] / v["open"]) for v in raw[1:]) / 21
                self.assertAlmostEqual(intra["benchmark"], index * base["beta_market"])
                mu = (
                    intra["alpha"]
                    - out["terms"]["phi"] * on["final"]
                    + intra["event"]
                    + intra["weak"]
                    + index * base["beta_market"]
                ) / 2
                self.assertAlmostEqual(mu, card["mu_id"])
                self.assertAlmostEqual(out["close"], mu + card["mu_on"])

    def test_changed_price_or_unrelated_trial_cannot_explain_a_saved_estimate(self):
        args = estimates.sample()
        cfg = args["settings"]
        base = estimates.estimate(args)
        card = estimates.card(args, base)
        original = args["panel"]
        changed = deepcopy(original)
        changed[card["window_end"]]["AA"]["volume"] += 1
        with self.assertRaisesRegex(ValueError, "PRIOR_PRICE_WINDOW"):
            daily_result.breakdown(None, cfg, card, base, panel=changed)
        for field, value in (
            ("mu_id", 0),
            ("market_id", 0),
            ("sigma_slots", []),
            ("research_version", "wrong"),
        ):
            updated = dict(card, **{field: value})
            if field != "research_version":
                updated["version"] = pin({k: v for k, v in updated.items() if k != "version"})
            with self.assertRaises(ValueError):
                daily_result.breakdown(None, cfg, updated, base, panel=original)

    def test_mature_issue_preserves_event_weight_and_the_card_used_at_four_slots(self):
        with TemporaryDirectory() as folder:
            e = case.prepared(Path(folder).resolve(), amplitude=True)
            try:
                case.scheduled(e, case.old)
                when = case.close_and_settle(e, case.old, delayed=False).isoformat()
                before = e.b.verify()
                day = result.project(e.b, when, symbol="UNIT", day=case.day)
                detail = day["attribution"]
                self.assertEqual(day["status"], "mature")
                close = next(x["model"] for x in day["points"] if x["target"] == "close")
                self.assertIsNotNone(close["p_up"])
                self.assertAlmostEqual(close["p_up"], day["day_slot"]["p_up"])
                self.assertEqual(day["downstream"]["count"], 4)
                self.assertEqual(day["card_version"], detail["version"])
                self.assertTrue(day["basis"]["events"])
                self.assertEqual([bar["symbol"] for bar in day["input_bars"]], list(detail["inputs"]))
                with patch.object(
                    daily_result, "breakdown", side_effect=ValueError("PRIOR_PRICE_WINDOW")
                ):
                    limited = result.project(e.b, when, symbol="UNIT", day=case.day)
                    self.assertEqual(limited["points"], day["points"])
                    self.assertIsNone(limited["attribution"])
                    self.assertEqual(limited["input_bars"], [])
                delta = day["basis"]["events"][0]["id"]
                self.assertNotEqual(delta, 0)
                self.assertEqual(delta, detail["terms"]["id"]["event"])
                pred = next(v["model"] for v in day["points"] if v["target"] == "intraday")
                self.assertEqual(pred["mean_bps"], detail["terms"]["id"]["final"])
                for i in range(4):
                    slot = result.project(e.b, when, symbol="UNIT", day=case.day, slot=i)
                    self.assertEqual(slot["card_version"], detail["version"])
                self.assertEqual(before, e.b.verify())
            finally:
                e.b.close()
