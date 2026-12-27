"""Separate overnight and intraday means without looking ahead to the open."""
from copy import deepcopy
from math import erfc, exp, log, sqrt
from statistics import mean, stdev
from unittest import TestCase
from unittest.mock import patch

import test_daily as daily
from test_day_residual import _reviewed
from trading_system.runtime import day_segments as ds


def prepare(args):
    baseline = daily.estimate(args)
    card = daily.card(args, baseline)
    prior = ds.day_residual.predict(**args, baseline=baseline, errors=[], card=card)
    cal = ds.sessions(args["calendar"], args["target"], args["at"])
    names = [args["settings"][k] for k in ("symbol", "market", "sector")]
    data, lag = ds.history(args["panel"], names, cal, args["at"], card["day_slot"]["days"])
    return args["settings"], card, baseline, prior, data


class Segments(TestCase):
    def test_rebuild_historical_contributions_and_hold_current_premarket_fixed(self):
        for pre in (True, False):
            with self.subTest(premarket=pre):
                args = daily.sample()
                if not pre:
                    for panel in args["panel"].values():
                        for bar in panel.values():
                            bar.pop("pre_bps")
                inputs = prepare(args)
                frozen = deepcopy(inputs)
                _, card, base, r1, panel = inputs
                x = ds._calculate(*inputs)
                self.assertEqual(frozen, inputs)
                self.assertEqual(x["periods"], 21)
                self.assertEqual(x["event_status"], "missing_or_partial")
                self.assertEqual(x["candle_contribution_bps"], card["day_slot"]["contribution_bps"])
                self.assertEqual(x["sigma_close"], r1["sigma_close"])
                self.assertEqual(
                    x["overnight"]["components"].keys(),
                    {"alpha"} if pre else {"alpha", "market", "sector"},
                )
                self.assertEqual(x["intraday"]["components"].keys(), {"alpha", "market"})
                p = base["parameters"]

                def delta(overnight):
                    key = "overnight" if overnight else "intraday"
                    alpha = p["alpha_on_bps" if overnight else "alpha_id_bps"]
                    level = alpha["estimate"] / 2
                    uncertainty = sqrt(alpha["posterior_variance"]) / 2
                    for symbol, field in [("MB", "market"), ("SC", "sector")]:
                        if (pre and overnight) or (not overnight and symbol == "SC"):
                            continue
                        bars = [data[symbol] for data in panel.values()]
                        values = [
                            10000
                            * log((b["open"] / a["close"]) if overnight else (b["close"] / b["open"]))
                            for a, b in zip(bars, bars[1:])
                        ]
                        beta = p["beta_" + field]
                        factor = 1 if overnight and symbol == "MB" else 0.5
                        level += factor * beta["estimate"] * mean(values)
                        uncertainty += factor * (
                            abs(beta["estimate"]) * stdev(values) / sqrt(21)
                            + abs(mean(values)) * sqrt(beta["posterior_variance"])
                        )
                    weight = 1 / (1 + (uncertainty / level) ** 2)
                    self.assertAlmostEqual(level, x[key]["history_bps"])
                    self.assertAlmostEqual(uncertainty, x[key]["uncertainty_bps"])
                    self.assertAlmostEqual(weight, x[key]["weight"])
                    return (weight - 1) * level

                on, intra = delta(True), delta(False)
                self.assertAlmostEqual(x["mu_on"], card["mu_on"] + on)
                expected = r1["mu_close"] + on * (1 - 0.15 / 2) + intra
                self.assertAlmostEqual(x["mu_id"], expected - x["mu_on"])
                self.assertAlmostEqual(x["mu_close"], expected)
                self.assertAlmostEqual(x["p_up"], erfc(-expected / x["sigma_close"] / sqrt(2)) / 2)
                self.assertAlmostEqual(x["implied_close"], card["previous_close"] * exp(expected / 10000))

    def test_reviewed_decay_kept_once_unknown_amplitude_and_revisions_visible(self):
        for args, status in [
            (_reviewed(), "matched"),
            (_reviewed("2026-12-29"), "matched"),
            (_reviewed(revised=True), "no_matching_event"),
        ]:
            inputs = prepare(args)
            x = ds._calculate(*inputs)
            self.assertTrue(x["unpriced_events"])
            self.assertEqual(x["event_status"], status)
            self.assertAlmostEqual(
                x["mu_close"] - inputs[3]["mu_close"],
                x["overnight"]["delta_bps"] + x["intraday"]["delta_bps"] + x["carry_bps"],
            )

    def test_mismatch_and_missing_posterior_cannot_borrow_another_date(self):
        inputs = prepare(daily.sample())
        b = inputs[2]
        with self.assertRaisesRegex(ValueError, "SEGMENT_PANEL"):
            ds._calculate(*inputs[:-1], dict(list(inputs[-1].items())[1:]))
        b["parameters"]["alpha_id_bps"]["posterior_variance"] = None
        with self.assertRaisesRegex(ValueError, "MISSING_MEAN_UNCERTAINTY"):
            ds._calculate(*inputs)

    def test_reject_incoherent_probability_before_storage_and_after_reopening(self):
        from test_accuracy import Accuracy, FIRST, stamp, metrics, result, evaluation

        def wrong_probability(*args):
            return dict(calculate(*args), p_up=0.12345)

        calculate = ds._calculate
        at = stamp(t="13:02:08")
        book, engine = Accuracy.fixture(self)
        with patch.object(ds, "_calculate", side_effect=wrong_probability):
            engine.run(through=at)
        book.verify()
        view = result.project(book, at, symbol="AAA", day=FIRST)
        self.assertEqual(view["status"], "mature")
        pair = view["residual_comparison"]
        self.assertIsNotNone(pair["forecast"]["error_bps"])
        self.assertEqual(pair["alternative"]["gap"], "SEGMENT_OUTPUT_MISMATCH")
        self.assertIsNone(pair["alternative"]["forecast"])
        report = metrics.report(book, FIRST, FIRST, at)
        accuracy = evaluation.audit(book, report)["accuracy"]["close"]
        self.assertEqual(accuracy["labeled"], 1)
        self.assertEqual(accuracy["residual_comparison"]["labeled"], 1)
        self.assertIsNone(accuracy["segment_comparison"]["brier"]["alternative"])
        self.assertEqual(accuracy["segment_comparison"]["issued"], 0)
        self.assertEqual(
            accuracy["segment_comparison"]["days"][0]["gaps"], {"SEGMENT_OUTPUT_MISMATCH": 1}
        )

        book, engine = Accuracy.fixture(self)
        engine.run(through=at)
        row = book.read("daily", FIRST)
        saved = ds.recorded(book.mode, row)
        forecast = result.project(book, at, symbol="AAA", day=FIRST)["residual_comparison"]["alternative"]
        up = book.recorded("daily", FIRST, at)["day_slot"]["up"]
        block = metrics.report(book, FIRST, FIRST, at)["accuracy"]["close"]["segment_comparison"]
        self.assertEqual(forecast["forecast"]["p_up"], saved["p_up"])
        self.assertEqual(block["brier"]["alternative"], (saved["p_up"] - int(up)) ** 2)
        for field in ("p_up", "mu_on", "mu_id", "mu_close", "implied_close", "delta_bps", "sigma_close"):
            with self.subTest(field=field):
                # A valid new content hash cannot vouch for incompatible numerical fields.
                mismatch = dict(saved, **{field: 0.12345})
                del mismatch["version"]
                altered = dict(row, segment_comparison=ds.versioned(mismatch))
                self.assertIsNone(ds.recorded(book.mode, altered))
                pair = result._residual(book, altered, None)["residual_comparison"]
                self.assertNotIn("alternative", pair)
                self.assertEqual(pair["comparison_gap"], "COMPARISON_MISMATCH")

    def test_missing_uncertainty_withholds_only_trial_and_is_not_recomputed(self):
        from test_accuracy import Accuracy, FIRST, stamp, metrics, result

        book, engine = Accuracy.fixture(self)
        at = stamp(t="09:36:08")
        with patch.object(ds, "_error", side_effect=ValueError("MISSING_MEAN_UNCERTAINTY")):
            engine.run(through=at)
        row = book.read("daily", FIRST)
        self.assertTrue(row["issued"])
        self.assertTrue(row["residual_comparison"])
        self.assertEqual(ds.recorded("fixture", row)["gaps"], ["MISSING_MEAN_UNCERTAINTY"])
        self.assertIsNone(ds.recorded("local", row))
        self.assertIsNone(ds.recorded("replay", row))
        view = result.project(book, at, symbol="AAA", day=FIRST)["residual_comparison"]
        self.assertTrue(view["forecast"]["available"])
        self.assertEqual(view["alternative"]["gap"], "MISSING_MEAN_UNCERTAINTY")
        self.assertIsNone(view["alternative"]["forecast"])
        counts = metrics.report(book, FIRST, FIRST, at)["accuracy"]["close"]["segment_comparison"]
        self.assertEqual((counts["planned"], counts["previous_issued"], counts["issued"]), (1, 1, 0))
        self.assertIsNone(counts["brier"]["alternative"])
        self.assertEqual(counts["days"][0]["gaps"], {"MISSING_MEAN_UNCERTAINTY": 1})
        old = deepcopy(row)
        del old["segment_comparison"]
        self.assertNotIn("alternative", result._residual(book, old, None)["residual_comparison"])
        row["segment_comparison"]["issued_at"] = stamp(t="09:30")
        self.assertIsNone(ds.recorded("fixture", row))
        self.assertEqual(
            result._residual(book, row, None)["residual_comparison"]["comparison_gap"],
            "COMPARISON_MISMATCH",
        )
