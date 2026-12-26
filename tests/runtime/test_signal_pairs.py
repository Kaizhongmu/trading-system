"""Same predeclared clock for the OOS, fitted trial, issue, and day receipt."""
from copy import deepcopy
from unittest import TestCase, skipUnless
from trading_system.core import instant, canonical, decode
from trading_system.runtime.signal_checks import validate_trials
from trading_system.runtime.signal_training import DEFAULTS
from trading_system.runtime.signal_plan import comparison_plan, frozen_plan, verify_issue
from trading_system.runtime.signal_review import _specs, advance, _shadow_day
from trading_system.runtime import result
import test_approved_training as numeric
import test_signal_plan as clock
from test_signal_review import HAS_TEST_DEPS


@skipUnless(HAS_TEST_DEPS, "Requires the numerical and market validators")
class Pairs(TestCase):
    def test_eligible_and_missing_quote_use_the_same_declared_comparison_dates(self):
        f = numeric.Training()
        f.setUp()
        state = dict(
            training=dict(
                refit=True, review_due=False, complete_sessions=313, through=next(reversed(f.days))
            ),
            effective_from="2026-12-03",
            shadow=None,
            active=None,
            study=None,
            candidate_decisions=[],
            parameters=DEFAULTS,
            scope=["TEST", "MKT", "SEC", 2, "fixture"],
            last_tests={},
        )
        specs = _specs(state, ["x"], [])
        self.assertEqual(specs["seed"]["comparison_plan"], comparison_plan(["x"], 2))
        advance(state, f.days, f.panel, [], ["x"], f.now.isoformat(), [])
        candidate = state["shadow"]
        self.assertEqual(candidate["candidate_id"], "seed")
        self.assertEqual(candidate["validation"]["common_sessions"], 60)
        self.assertEqual(candidate["fit"]["observations"], 252)
        self.assertIsNone(state["active"])
        for changes in (dict(comparison_ref=None), dict(comparison_mode="SIGNED_VOLUME_PROXY")):
            panel = deepcopy(f.panel)
            panel[next(reversed(f.days))][1].update(changes)
            summary = validate_trials({"seed": specs["seed"]}, f.days, panel, DEFAULTS, f.now)[1]["seed"]
            self.assertEqual(summary["common_sessions"], 59)
            self.assertIn("INSUFFICIENT_COMMON_OOS_DAYS", summary["reasons"])
        self.assertEqual(comparison_plan(["ma10_distance"], 2)["first_slot"], 9)

    def test_training_is_scoped_to_the_selection_that_received_it(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        import test_application as app
        from trading_system.runtime import desk
        from trading_system.runtime.book import Book
        from trading_system.runtime.engine import Engine

        with TemporaryDirectory() as tmp:
            b = Book(Path(tmp) / "fixture", "fixture")
            try:
                b.select(app.et(app.FIRST, "00:00").isoformat(), **app.SETTINGS)
                e = Engine(b, app.FIRST, app.LAST)
                app.fill(e, n=4)
                at = app.et(app.FIRST, "00:03").isoformat()
                e.run(through=at)
                first = desk.project(b, at=at)
                self.assertEqual(first["training"]["symbol"], app.SETTINGS["symbol"])
                self.assertIsNotNone(first["learning"])
                later = app.et(app.FIRST, "00:06").isoformat()
                b.select(later, **dict(app.SETTINGS, minutes=6))
                other = desk.project(b, at=later)
                self.assertIsNone(other["training"])
                self.assertIsNone(other["learning"])
                self.assertEqual(desk.project(b, at=at)["training"], first["training"])
            finally:
                b.close()

    def test_frozen_drift_issues_even_while_order_flow_and_shadow_wait(self):
        clock.ClockPlan.setUpClass()
        t = clock.ClockPlan()
        model = t.model([], shadow=["c2_upper_long"], active=False)
        shadow = model["shadow"]
        shadow.update(
            comparison_plan=comparison_plan(["c2_upper_long"], 2),
            effective_from=t.day,
            validation=dict(common_sessions=60),
        )
        plan = frozen_plan(model["study"], shadow, 2)
        model["warmup_plan"] = plan
        model = decode(canonical(clock.seal(model)))
        x = t.issue(model, 0)
        self.assertEqual(x["model_used"], "DRIFT")
        self.assertEqual(x["first_pair_slot"], 1)
        self.assertFalse(x["pair_applicable"])
        self.assertIsNone(x["shadow"])
        self.assertEqual(result._shadow_forecast(model, x, None)["status"], "opening")
        first = t.issue(model, 1)
        self.assertTrue(first["pair_applicable"])
        self.assertEqual(first["shadow"]["version"], shadow["version"])
        self.assertEqual(verify_issue(first, t.prefix(1), 2, first["drift"]), first["plan_digest"])
        forged = deepcopy(first)
        forged["comparison_plan"]["first_slot"] = 2
        with self.assertRaises(ValueError):
            verify_issue(forged, t.prefix(1), 2, first["drift"])
        model["shadow"]["comparison_plan"]["first_slot"] = 2
        self.assertEqual(t.issue(clock.seal(model), 1)["status"], "NO_PREDICTION")

    def test_main_survives_an_unfrozen_or_future_candidate(self):
        from trading_system.runtime.signal_kernel import finish_issue

        clock.ClockPlan.setUpClass()
        t = clock.ClockPlan()
        control = t.model([], shadow=["c2_upper_long"], active=False)
        for values in (
            {"started_at": "2026-12-21T09:31:00-05:00"},
            {"started_at": "2026-12-21T00:00:00-05:00"},
            {"effective_from": "2026-12-22"},
            {"started_at": None},
        ):
            model = deepcopy(control)
            trial = model["shadow"]
            trial.update(
                comparison_plan=comparison_plan(["c2_upper_long"], 2),
                effective_from=t.day,
                validation=dict(common_sessions=60),
            )
            model["warmup_plan"] = frozen_plan(model["study"], trial, 2)
            good = t.issue(clock.seal(model), 1)
            _, signed = finish_issue(t.prefix(1), good, good["issued_at"])
            self.assertEqual(result._shadow_forecast(model, signed, None)["status"], "pending")
            trial.update(values)
            invalid = t.issue(clock.seal(model), 1)
            self.assertEqual(invalid["mean_bps"], good["mean_bps"])
            self.assertIsNone(invalid["shadow"])
            self.assertIn("SHADOW_NOT_FROZEN_OR_EFFECTIVE", invalid["limitations"])
            self.assertEqual(result._shadow_forecast(model, invalid, None)["status"], "ineligible")
            with self.assertRaisesRegex(ValueError, "SHADOW_ISSUE_PLAN"):
                result._shadow_forecast(model, signed, None)

    def test_contributions_have_to_match_the_frozen_trial_not_just_each_other(self):
        from trading_system.runtime.signal_kernel import finish_issue, paired_issue

        clock.ClockPlan.setUpClass()
        t = clock.ClockPlan()
        control = t.model([], shadow=["c2_upper_long"], active=False)
        trial = control["shadow"]
        trial.update(
            comparison_plan=comparison_plan(["c2_upper_long"], 2),
            effective_from=t.day,
            validation=dict(common_sessions=60),
        )
        control["warmup_plan"] = frozen_plan(control["study"], trial, 2)
        pred = t.issue(clock.seal(control), 1)
        features, signed = finish_issue(t.prefix(1), pred, pred["issued_at"])
        params = dict(card=t.context()["card"], features=features)
        self.assertTrue(paired_issue(signed, trial, **params))
        c = signed["shadow"]
        c["contributions"]["c2_upper_long"] += 0.7
        c["mean_bps"] = c["g_equal_one"] = c["drift"] + sum(c["contributions"].values())
        clock.seal(c)
        clock.seal(signed)
        self.assertFalse(paired_issue(signed, trial, **params))
        with self.assertRaisesRegex(ValueError, "SHADOW_ISSUE_MISMATCH"):
            result._shadow_forecast(control, signed, None, **params)

    def test_day_evidence_includes_the_opening_issue_and_its_independent_label(self):
        f = numeric.Training()
        f.setUp()
        d = next(reversed(f.days))
        rows = f.panel[d]
        plan = comparison_plan(["x"], 2)
        shadow = dict(
            candidate_id="seed",
            fit={"factors": ["x"]},
            incumbent=None,
            version="new",
            comparison_plan=plan,
            started_at="2024-12-01T09:00:00Z",
            effective_from=d,
        )
        for p in rows:
            ftr = p["row"]["features"]
            i = p["slot"]
            ftr["transform_at"] = "2024-12-31T23:59:00Z"
            alt = clock.seal(
                dict(
                    version="new",
                    mean_bps=p["y"],
                    sigma_bps=5.0,
                    g_equal_one=p["y"],
                    drift=p["drift"],
                    gate=1.0,
                    contributions={"x": p["y"]},
                    issued_at=ftr["available_at"],
                )
            )
            p["row"]["prediction"] = clock.seal(
                dict(
                    day=d,
                    slot=i,
                    drift=p["drift"],
                    transform_at=ftr["transform_at"],
                    features_digest=ftr["digest"],
                    card_version=p["card"]["version"],
                    issued_at=ftr["available_at"],
                    cost_bps=p["cost"],
                    mean_bps=0.0,
                    sigma_bps=5.0,
                    standardized=p["z"],
                    ofi_mode=ftr["ofi_mode"],
                    comparison_plan=plan,
                    pair_applicable=bool(i),
                    shadow=alt if i else None,
                    controls={"ofi": 0.1 if i else None},
                )
            )

        def assess():
            return _shadow_day(rows, shadow, instant(f.days[d]["close_at"]), f.now)

        original = assess()
        self.assertEqual((original["primary"], original["observations"]), (2, 1))
        p = rows[1]["row"]
        saved = deepcopy(p["prediction"])
        for edits in (
            {"issued_at": rows[1]["ready"].isoformat()},
            {"drift": 42.0},
            {"mean_bps": 500.0},
            {"g_equal_one": -10.0},
            {"gate": 0.1},
            {"sigma_bps": 4.0},
            {"digest": "bad"},
        ):
            changed = deepcopy(saved)
            changed["shadow"].update(edits)
            if "digest" not in edits:
                clock.seal(changed["shadow"])
            p["prediction"] = clock.seal(changed)
            self.assertIsNone(assess(), edits)
        p["prediction"] = saved
        original_frozen = rows[0]["row"]["prediction"]["transform_at"]
        for when in ("2024-12-31T23:58:00Z", f.days[d]["open_at"]):
            early = rows[0]["row"]
            early["features"]["transform_at"] = early["prediction"]["transform_at"] = when
            clock.seal(early["prediction"])
            self.assertIsNone(assess())
        early["features"]["transform_at"] = early["prediction"]["transform_at"] = original_frozen
        clock.seal(early["prediction"])
        self.assertEqual(assess(), original)
        rows[0]["y"] += 1
        self.assertNotEqual(assess()["samples"], original["samples"])
        self.assertEqual(assess()["deltas"], original["deltas"])
        rows[0]["row"]["prediction"]["day"] = "altered"
        self.assertIsNone(assess())
