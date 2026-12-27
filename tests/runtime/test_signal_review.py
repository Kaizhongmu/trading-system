"""Isolated numerical examples for the validators, never journal inputs."""
from copy import deepcopy
from datetime import date, timedelta
from importlib.util import find_spec
from math import exp
from unittest import TestCase, skipUnless

from trading_system.core import instant
from trading_system.runtime.signal_checks import GAINS, observations, validate_trials
from trading_system.runtime.signal_factors import pin
from trading_system.runtime.signal_kernel import probabilities
from trading_system.runtime.signal_review import _shadow_day, assess_shadow
from trading_system.runtime.signal_training import DEFAULTS
from trading_system.slots import HORIZON, MINUTE, Window
from trading_system.trading_clock import calendar_rows

HAS_TEST_DEPS = all(find_spec(name) for name in ("jsonschema", "rfc3986_validator", "mpmath"))


def example(d, session, j, *, index=0):
    end = instant(session["open_at"]) + (index + 1) * 2 * MINUTE
    known = end + timedelta(seconds=2)
    entry = known + timedelta(seconds=1)
    exit_ = entry + HORIZON
    y = (1 if j % 2 else -1) * (6 + j % 7 * 0.2)
    card = dict(
        version="test/" + d,
        mu_id=0.0,
        regime=dict(trend=0.55, range=0.25, event=0.20),
        q_sigma=0.4,
        sigma_day=150.0,
    )
    win = Window(end.isoformat(), (end + HORIZON).isoformat(), 0.03, 5.0, 2.5)
    prev = (end - 30 * MINUTE).isoformat()
    common = dict(
        instrument_id="TEST",
        time_bucket=str(index),
        spread_bps=0.1,
        as_of=prev,
        entry_slippage_bps=0.1,
        exit_slippage_bps=0.1,
        sample_count=1,
        sample_ref="fixture",
        cost_version="t",
        round_trip_bps=0.3,
        missing_reason=None,
    )
    costs = [dict(common, method=method) for method in ("historical_median", "stress_p75")]
    steps = [
        dict(session="regular", adjusted_price=price, at=at.isoformat())
        for at, price in ((entry, 100.0), (exit_, 100 * exp(y / 10000)))
    ]
    samples = [
        dict(
            id="x",
            instrument_id="TEST",
            time_bucket=str(index),
            available_at=prev,
            entry_slippage_bps=0.1,
            exit_slippage_bps=0.1,
        )
    ]
    execution = dict(
        verified_ref="test",
        instrument_id="TEST",
        day=d,
        slot=index,
        adjustment="adjusted",
        interruptions=[],
        available_at=exit_.isoformat(),
        complete_through=exit_.isoformat(),
        samples=samples,
        costs=costs,
        points=steps,
    )
    features = dict(
        scope=["TEST", "MKT", "SEC", 2, "fixture"],
        available_at=known.isoformat(),
        ofi_mode="TRUE_OFI",
        digest=pin([d, j]),
        quality=dict(cost_receipt=dict(digest=pin([costs, samples]))),
    )
    return dict(
        day=d,
        slot=index,
        probs=probabilities(card),
        key="unclassified",
        card=card,
        win=win,
        y=y,
        drift=0.0,
        realized=0.0,
        cost=0.3,
        market=-0.1,
        end=end,
        ready=exit_,
        row=dict(features=features, execution=execution),
        z=dict(x=1.0 if j % 2 else -1.0, ofi=float((j % 5) - 2)),
    )


@skipUnless(HAS_TEST_DEPS, "Run with the runtime environment for Student tests and schema checks")
class SignalReview(TestCase):
    @classmethod
    def setUpClass(cls):
        cal = calendar_rows(date(2025, 1, 1), date(2026, 12, 1), available_at="2024-12-31T00:00:00Z")
        cls.days = {r["session_date"]: r for r in [r for r in cal if r["open_at"]][:313]}
        cls.panel = {d: [example(d, s, j)] for j, (d, s) in enumerate(cls.days.items())}
        cls.spec = {"test": dict(before=[], after=["x"], base_gate=False, gate=False)}
        cls.at = instant("2026-12-02T00:00:00Z")

    def test_paired_thresholds_and_common_session_denominator(self):
        family, reviews = validate_trials(self.spec, self.days, self.panel, DEFAULTS, self.at)
        summary = reviews["test"]
        self.assertEqual(len(summary["folds"]), 6)
        self.assertEqual(summary["common_sessions"], 60)
        self.assertEqual(summary["reasons"], [])
        self.assertEqual(family["registered"], len(GAINS))
        self.assertEqual(family["adjustment"], "BY")
        self.assertGreater(summary["comparisons"]["net_increment"]["t"], 2)
        self.assertGreaterEqual(summary["comparisons"]["without"]["t"], 3)
        missing = deepcopy(self.panel)
        del missing[next(reversed(missing))][0]["z"]["ofi"]
        _, reviews = validate_trials(self.spec, self.days, missing, DEFAULTS, self.at)
        self.assertEqual(reviews["test"]["common_sessions"], 59)
        self.assertIn("INSUFFICIENT_COMMON_OOS_DAYS", reviews["test"]["reasons"])
        self.assertEqual(reviews["test"]["comparisons"]["market"]["paired_sessions"], 59)
        self.assertEqual(reviews["test"]["observed"]["market"], 60)

    def test_executable_pair_requires_exact_clock_and_cost_evidence(self):
        d = next(reversed(self.days))
        p = deepcopy(self.panel[d][0])
        issued = instant(p["row"]["features"]["available_at"])
        close = instant(self.days[d]["close_at"])

        def score():
            return observations(p, 4.0, 0.0, 0.0, issued, close, self.at, 4.0)

        self.assertIsNotNone(score()["net"])
        tape = p["row"]["execution"]
        tape["points"][0]["at"] = issued.isoformat()
        self.assertIsNone(score()["net"])
        tape["points"][0]["at"] = (issued + timedelta(seconds=1)).isoformat()
        tape["costs"][1]["as_of"] = (issued + timedelta(seconds=2)).isoformat()
        self.assertIsNone(score()["net"])
        del p["row"]["execution"]
        self.assertIsNone(score()["net_increment"])

    def test_same_validation_dates_cannot_be_reused(self):
        spec = deepcopy(self.spec)
        spec["test"]["after_day"] = next(reversed(self.days))
        _, reviews = validate_trials(spec, self.days, self.panel, DEFAULTS, self.at)
        self.assertEqual(reviews["test"]["common_sessions"], 0)
        self.assertTrue(reviews["test"]["reasons"])

    def test_later_rerun_cannot_backfill_heldout_labels_or_execution(self):
        d = next(reversed(self.days))
        for missing in ("label", "execution"):
            with self.subTest(missing=missing):
                panel = deepcopy(self.panel)
                p = panel[d][0]
                if missing == "label":
                    p["ready"] = self.at
                else:
                    p["row"]["execution"]["available_at"] = self.at.isoformat()
                _, reviews = validate_trials(self.spec, self.days, panel, DEFAULTS, self.at)
                self.assertEqual(reviews["test"]["common_sessions"], 59)
                self.assertEqual(reviews["test"]["sessions"], 59 if missing == "label" else 60)
                self.assertIn("INSUFFICIENT_COMMON_OOS_DAYS", reviews["test"]["reasons"])

    def shadow_inputs(self):
        names = list(self.days)[-11:]
        days = {d: self.days[d] for d in names}
        panel = {d: deepcopy(self.panel[d]) for d in days}
        state = dict(
            mode="fixture",
            training={},
            candidate_decisions=[],
            active=None,
            effective_from="2026-12-02",
            shadow=dict(
                effective_from=names[0],
                ledger={},
                fit=dict(factors=["x"]),
                candidate_id="x",
                version="shadow-test",
                started_at="2025-01-01T10:00:00Z",
                incumbent=None,
            ),
        )
        receipts = []
        for d, s in days.items():
            p = panel[d][0]
            f = p["row"]["features"]
            mean = 0.8 * p["y"]
            pred = dict(
                shadow=dict(version="shadow-test", sigma_bps=5.0, mean_bps=mean, g_equal_one=mean),
                issued_at=f["available_at"],
                features_digest=f["digest"],
                card_version=p["card"]["version"],
                ofi_mode="TRUE_OFI",
                controls=dict(ofi=0.0),
                day=d,
                slot=0,
                sigma_bps=5.0,
                cost_bps=0.3,
                mean_bps=0.0,
            )
            pred["digest"] = pin(pred)
            p["row"]["prediction"] = pred
            result = _shadow_day([p], state["shadow"], instant(s["close_at"]), self.at)
            receipts.append(
                dict(
                    day=d,
                    candidate="shadow-test",
                    samples=result["samples"],
                    mode="local",
                    verified=True,
                    review_ref="fixture/" + d,
                    available_at=s["close_at"],
                    reviewed_at=s["close_at"],
                    seen=s["close_at"],
                )
            )
        return days, panel, state, receipts

    def test_replay_cannot_count_and_missing_day_resets_live_clock(self):
        days, panel, state, receipts = self.shadow_inputs()
        state["mode"] = "replay"
        assess_shadow(state, days, panel, self.at.isoformat(), receipts)
        self.assertEqual(state["training"]["shadow_days"], 11)
        self.assertEqual(state["training"]["live_day_credit"], 0)
        self.assertIsNone(state["active"])
        days, panel, state, receipts = self.shadow_inputs()
        state["mode"] = "local"  # In-memory gate test. No runtime, storage or external evidence.
        assess_shadow(state, days, panel, self.at.isoformat(), receipts[:4] + receipts[5:])
        self.assertEqual(state["training"]["live_day_credit"], 6)
        self.assertIsNone(state["active"])
        assess_shadow(state, days, panel, self.at.isoformat(), receipts)
        self.assertEqual(state["training"]["live_day_credit"], 6)

    def test_ninth_day_still_waits_tenth_day_checks_performance(self):
        days, panel, state, receipts = self.shadow_inputs()
        state["mode"] = "local"
        nine = dict(list(days.items())[:9])
        assess_shadow(state, nine, panel, self.at.isoformat(), receipts[:9])
        self.assertEqual(state["training"]["live_day_credit"], 9)
        self.assertIsNone(state["active"])
        ten = dict(list(days.items())[:10])
        assess_shadow(state, ten, panel, self.at.isoformat(), receipts[:10])
        self.assertIsNone(state["shadow"])
        self.assertEqual(state["active"]["evidence"], "shadow-test")
        self.assertEqual(state["candidate_decisions"][-1]["status"], "VALIDATED_RESEARCH")

    def test_late_review_and_late_receipt_cannot_backfill_shadow_streak(self):
        for field in ("available_at", "reviewed_at", "seen", "missing_review", "missing_seen"):
            with self.subTest(field=field):
                days, panel, state, receipts = self.shadow_inputs()
                state["mode"] = "local"
                if field == "missing_review":
                    del receipts[4]["reviewed_at"]
                elif field == "missing_seen":
                    del receipts[4]["seen"]
                else:
                    receipts[4][field] = self.at.isoformat()
                assess_shadow(state, days, panel, self.at.isoformat(), receipts)
                self.assertEqual(state["training"]["shadow_days"], 11)
                self.assertEqual(state["training"]["live_day_credit"], 6)
                self.assertIsNone(state["active"])
