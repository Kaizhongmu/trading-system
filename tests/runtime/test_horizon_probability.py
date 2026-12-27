"""Sealed examples only. No real book, score selection, or production signal."""
from contextlib import closing
from math import exp, fsum
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.runtime import __main__ as cli
from trading_system.runtime import horizon_model as model, horizon_offset as offset
from trading_system.runtime import horizon_scores, horizon_study as study
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et
from trading_system.runtime.signal_factors import pin
from test_horizon_model import sample, sample_slot
from test_horizon_study import create, DAYS, TARGET


def sealed(record, **fields):
    data = dict(record, **fields)
    data.pop("digest", None)
    return dict(data, digest=pin(data))


def anchored(day, size, probability, residual):
    # Keep real feature binding, adjust just the signed probability and the transformed
    # regressor for controlled equations. Integration tests below use the actual engine.
    row, card = sample_slot(day, size=size)
    pred = sealed(row["prediction"], p_up=probability)
    f = model.features(dict(row, prediction=pred), card, 6)
    return offset.bind(sealed(f, values=dict(f["values"], residual=[residual])), pred)


def fit(rows):
    return offset.fit(rows, symbol="TEST", day=TARGET, cutoff=et(TARGET, "09:00").isoformat())


class FrozenOffset(TestCase):
    @classmethod
    def setUpClass(cls):
        # 18 overlapping positive rows versus two negative rows. Each date has mass 1/2.
        cls.rows = [
            sample(anchored(day, 32 + 2 * i, 0.65, x), y)
            for day, n, x, y in ((DAYS[0], 18, 0.6, 1), (DAYS[1], 2, -0.3, -1))
            for i in range(n)
        ]
        cls.f = anchored(TARGET, 32, 0.58, 0.2)

    def test_equal_date_mass_ridge_scores_and_zero_residual_identity(self):
        m = fit(self.rows)
        self.assertEqual((m["days"], m["n"], m["prior_p_up"]), (2, 20, 0.5))
        self.assertAlmostEqual(m["original_mean_p_up"], 0.65)
        self.assertAlmostEqual(m["residual_center"], 0.15)
        a, b = m["training_intercept"], m["slope"]
        self.assertLess(a, 0)
        self.assertGreater(b, 0)
        self.assertLess(0.5, m["shrunk_prior_p_up"])
        self.assertLess(m["shrunk_prior_p_up"], 0.65)
        self.assertAlmostEqual(m["shrunk_prior_p_up"] + model.RIDGE * a, 0.5, places=11)

        def prob(x):
            return 1 / (1 + (0.35 / 0.65) * exp(-a - b * x))

        self.assertAlmostEqual(0.5 * 0.45 * (prob(0.45) - 1 - prob(-0.45)) + model.RIDGE * b, 0, places=11)
        self.assertAlmostEqual(offset.predict(m, self.f), 1 / (1 + (0.42 / 0.58) * exp(-b * 0.2)), places=12)
        zero = anchored(TARGET, 34, 0.58, 0)
        self.assertEqual(offset.predict(m, zero), 0.58)
        # No daily mean, clock dummies or volatility intercept is re-injected at issuance.
        changed = sealed(self.f, values=dict(self.f["values"], daily=[-0.9], state=[0.0, 1.0, 0.8]))
        self.assertEqual(offset.predict(m, changed), offset.predict(m, self.f))
        extra = [sample(anchored(DAYS[1], size, 0.65, -0.3), -1) for size in (36, 38)]
        for key in ("prior_p_up", "residual_center", "slope", "training_intercept"):
            self.assertAlmostEqual(fit(self.rows + extra)[key], m[key], places=11)

    def test_maturity_duplicates_uncalibrated_base_and_rejections(self):
        m = fit(self.rows)
        old = self.rows[0]
        late = dict(old, matured_at=et(TARGET, "09:01").isoformat(), actual_bps=-123)
        early = dict(old, matured_at=old["features"]["issued_at"], actual_bps=-123)
        self.assertEqual(m, fit([*self.rows[::-1], old, late, early, dict(features=self.f)]))
        with self.assertRaisesRegex(ValueError, "HORIZON_CONFLICT"):
            fit(self.rows + [dict(old, actual_bps=-2)])
        short = fit(self.rows[:-1])
        self.assertEqual(short["reason"], "SHORT_HISTORY")
        self.assertIsNone(offset.predict(short, self.f))
        no_direction = fit([dict(s, actual_bps=1) for s in self.rows])
        self.assertEqual(no_direction["reason"], "ONE_CLASS")
        for p in (0.0, 1.0, None):
            missing = sealed(old["features"], original_p_up=p)
            incomplete = fit([dict(old, features=missing), *self.rows[1:]])
            self.assertEqual(incomplete["missing_counts"], {"ORIGINAL_PROBABILITY": 1})
            self.assertIsNone(offset.predict(m, sealed(self.f, original_p_up=p)))
        with self.assertRaisesRegex(ValueError, "OFFSET_MODEL"):
            offset.predict(dict(m, slope=0), self.f)
        with self.assertRaisesRegex(ValueError, "HORIZON_FEATURES"):
            offset.predict(m, dict(self.f, original_p_up=0.99))
        with self.assertRaisesRegex(ValueError, "OFFSET_BINDING"):
            offset.bind(self.f, sample_slot(TARGET, 34)[0]["prediction"])

    def test_balanced_base_and_uninformative_contrast_leave_raw_probability_unchanged(self):
        # Underlying daily hit rates are both half, with symmetric independent residuals.
        rows = []
        for i, s in enumerate(self.rows):
            f = s["features"]
            x = (0.3, -0.3)[(i // 2) % 2]
            y = 1 if i % 2 == 0 else -1
            rows.append(
                dict(
                    s,
                    features=sealed(f, original_p_up=0.5, values=dict(f["values"], residual=[x])),
                    actual_bps=y,
                )
            )
        m = fit(rows)
        self.assertEqual(m["status"], "ready")
        self.assertEqual(m["training_intercept"], 0.0)
        self.assertEqual(m["slope"], 0.0)
        self.assertEqual(offset.predict(m, self.f), 0.58)

    def test_flat_residual_cannot_substitute_for_an_intercept(self):
        rows = []
        for item in self.rows:
            f = item["features"]
            rows.append(dict(item, features=sealed(f, values=dict(f["values"], residual=[0.5]))))
        self.assertEqual(fit(rows)["reason"], "CONSTANT_RESIDUAL")
        self.assertIsNone(offset.predict(fit(rows), self.f))


class HorizonProbability(TestCase):
    def run_mode(self, folder, plan, mode, **params):
        with closing(Book(folder, "fixture", readonly=True)) as book:
            return study.evaluate(
                book, plan, first=TARGET, last=TARGET, horizons=(6,), probability_mode=mode, **params
            )

    def test_diagnostic_never_requests_test_outcomes_and_reconstructs_the_logit(self):
        with TemporaryDirectory() as root:
            folder = Path(root) / "run"
            plan = create(folder)
            with patch.object(study, "_label", wraps=study._label) as labels:
                report = self.run_mode(folder, plan, "diagnose")
            self.assertNotIn("scores", report)
            self.assertEqual({c.args[2]["day"] for c in labels.call_args_list}, set(DAYS[:2]))
            block = report["decomposition"][TARGET]
            self.assertEqual((block["scheduled"], block["issued"], block["full"]["down"]), (102, 16, 16))
            self.assertAlmostEqual(block["day_equal_up"], 0.125)
            effects = block["contributions"]
            self.assertEqual(set(effects), set(block["coefficients"]))
            self.assertAlmostEqual(effects["intercept"]["logit"]["mean"], block["coefficients"]["intercept"])
            self.assertEqual(effects["daily_mean"]["flipped"], 0)
            # Verify the probability marginal against direct per-row arithmetic, not a retrained fit.
            probabilities = []
            for n in range(32, 64, 2):
                f = model.features(*sample_slot(TARGET, size=n), 6)
                v = f["values"]
                x = [1, *v["residual"], *v["state"], *v["daily"]]
                b = block["coefficients"]
                total = fsum(
                    a * b[k]
                    for a, k in zip(
                        x,
                        [
                            "intercept",
                            "relative_return",
                            "open",
                            "close",
                            "daily_volatility",
                            "daily_mean",
                        ],
                        strict=True,
                    )
                )
                probabilities.append(1 / (1 + exp(-total)))
            self.assertAlmostEqual(block["full"]["mean"], fsum(probabilities) / 16)
            self.assertAlmostEqual(
                block["full"]["mean"] - effects["daily_mean"]["without"]["mean"],
                effects["daily_mean"]["delta_p_up"]["mean"],
            )
            with self.assertRaisesRegex(ValueError, "PROBABILITY_SCOPE"):
                self.run_mode(folder, plan, "diagnose", groups=["daily"])

    def test_sealed_assessment_and_original_controls_keep_separate_denominators(self):
        with TemporaryDirectory() as root:
            folder = Path(root) / "run"
            plan = create(folder)
            trial = self.run_mode(folder, plan, "residual-offset")
            self.assertEqual(trial["plan"]["groups"], ["residual"])
            self.assertEqual(trial["plan"]["model"], offset.VERSION)
            self.assertFalse(
                any(trial[k] for k in ("promoted", "orders", "published", "production", "live_shadow_days"))
            )
            s = trial["scores"]
            self.assertEqual((s["common"]["issued"], s["offset"]["adjusted"]), (16, 16))
            self.assertEqual(s["offset"]["original_only"], 0)
            self.assertEqual(s["paired"]["original"]["probability_n"], 16)
            self.assertEqual(s["paired"]["w6"]["probability_n"], 14)
            self.assertEqual(s["offset"]["shrunk_prior"]["probability_n"], 16)
            self.assertIsNone(s["paired"]["original"]["se"])
            label = study._label

            def absent(feed, key, row, *args):
                if row["day"] == TARGET:
                    return None, "MISSING_SIX_LABEL"
                return label(feed, key, row, *args)

            with patch.object(study, "_label", side_effect=absent):
                missing = self.run_mode(folder, plan, "residual-offset")
            self.assertEqual(trial["fits"], missing["fits"])
            self.assertEqual(trial["predictions_ref"], missing["predictions_ref"])
            self.assertIsNone(missing["scores"]["paired"]["original"]["gain"])
            with self.assertRaisesRegex(ValueError, "PROBABILITY_SCOPE"):
                self.run_mode(folder, plan, "residual-offset", probe=["state"])

    def test_calibration_control_must_not_change_intraday_and_absence_is_not_coverage(self):
        rows = [
            dict(
                day=TARGET,
                symbol="TEST",
                at=et(TARGET, stamp).isoformat(),
                horizon=6,
                p_up=p,
                original_p_up=0.53,
                shrunk_prior_p_up=0.42,
                actual_bps=1,
            )
            for stamp, p in (("10:02", None), ("10:04", 0.53), ("10:06", 0.5))
        ]
        s = horizon_scores.summarize(rows, horizons=(6,), offset=True)
        extra = s["offset"]
        self.assertEqual((extra["original_only"], extra["adjusted"], extra["unchanged"]), (1, 1, 1))
        self.assertEqual((s["common"]["issued"], s["common"]["votes"], s["common"]["neutral"]), (2, 1, 1))
        rows[0].update(original_ref="signed-mean-only", original_p_up=None)
        missing = horizon_scores.summarize(rows, horizons=(6,), offset=True)["offset"]
        self.assertEqual((missing["original_issued"], missing["original_missing_probability"]), (3, 1))
        rows[-1]["shrunk_prior_p_up"] = 0.45
        with self.assertRaisesRegex(ValueError, "PRIOR_CHANGED"):
            horizon_scores.summarize(rows, horizons=(6,), offset=True)

    def test_warmup_counts_as_issued_only_for_the_original_and_never_enters_scoring(self):
        from test_signal_plan import ClockPlan, MOM
        from trading_system.runtime.signal_kernel import finish_issue

        ClockPlan.setUpClass()
        clock = ClockPlan()
        day = clock.day
        row, daily = sample_slot(day, size=2)
        clock.context()["card"] = daily["card"]
        control = clock.model([MOM])
        receipts = {("daily", day): daily}
        for i in (0, 1):
            features = clock.prefix(i)
            pred = clock.issue(control, i, features=features)
            features, pred = finish_issue(features, pred, pred["issued_at"])
            self.assertEqual(pred["model_used"], "WARMUP_DRIFT")
            self.assertGreater(pred["p_up"], 0.5)
            receipts["slot", f"{day}/{i}"] = dict(
                row,
                slot=i,
                end=pred["slot_end"],
                at=pred["issued_at"],
                input_cutoff=pred["input_cutoff"],
                prediction=pred,
                features=features,
            )
        plan = dict(first=day, last=day, settings=daily["settings"], as_of=clock.at)

        def read(book, topic, key):
            return receipts.get((topic, key))

        with TemporaryDirectory() as tmp, patch.object(study, "_receipt", side_effect=read), patch.object(
            study, "_label", side_effect=AssertionError("warmup cannot train or score")
        ):
            folder = Path(tmp) / "run"
            Book(folder, "fixture").close()
            with closing(Book(folder, "fixture", readonly=True)) as book:

                def run():
                    return study.evaluate(
                        book, plan, first=day, last=day, horizons=(6,), probability_mode="residual-offset"
                    )

                report = run()
                counts = report["scores"]["offset"]
                self.assertEqual(report["gaps"]["6"]["WARMUP"], 2)
                self.assertEqual((counts["original_issued"], counts["original_only"]), (2, 2))
                self.assertEqual(counts["original_warmup"], 2)
                self.assertEqual(report["scores"]["common"]["issued"], 0)
                self.assertEqual(report["scores"]["paired"]["original"]["probability_n"], 0)
                self.assertEqual(report["scores"]["daily"][0]["offset"], counts)
                bad = receipts["slot", day + "/0"]
                bad["symbol"] = "DIFFERENT"
                with self.assertRaisesRegex(ValueError, "HORIZON_GRID_BINDING"):
                    run()
                bad["symbol"] = row["symbol"]
                bad["prediction"]["p_up"] = 0.9
                with self.assertRaisesRegex(ValueError, "RESIDUAL_BINDING"):
                    run()

    def test_cli_reaches_only_the_named_sealed_study(self):
        args = [
            "trade",
            "horizon-study",
            "--run",
            "isolated",
            "--first",
            TARGET,
            "--last",
            TARGET,
            "--horizons",
            "6",
            "--probability-mode",
        ]
        with patch("sys.argv", [*args, "diagnose", "--probe", "daily"]), patch.object(study, "study") as run:
            with self.assertRaisesRegex(ValueError, "HORIZON_PROBABILITY_SCOPE"):
                cli.main()
            run.assert_not_called()
        for mode in ("diagnose", "residual-offset"):
            with patch("sys.argv", [*args, mode]), patch.object(
                study, "study", return_value={}
            ) as run, patch.object(cli, "show"):
                cli.main()
                self.assertEqual(run.call_args.kwargs["probability_mode"], mode)
        with patch("sys.argv", ["trade", "start", "--probability-mode", "diagnose"]), self.assertRaisesRegex(
            ValueError, "HORIZON_PLAN"
        ):
            cli.main()
