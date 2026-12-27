"""Synthetic in-memory T15 test book. No runtime, file ledger, or live credit."""
from copy import deepcopy
from datetime import date, timedelta
from math import exp, nextafter
from unittest import TestCase, skipUnless

from trading_system import training
from trading_system.core import canonical, decode, instant
from trading_system.runtime import book, retirement, signal
from trading_system.runtime.signal_factors import pin, scope
from trading_system.runtime.signal_review import _shadow_day, _specs, advance, assess_shadow
from trading_system.runtime.signal_training import DEFAULTS
from trading_system.trading_clock import calendar_rows

if __package__:
    from .test_signal_review import HAS_TEST_DEPS, example
else:
    from test_signal_review import HAS_TEST_DEPS, example


@skipUnless(HAS_TEST_DEPS, "Requires runtime schema and Student test dependencies")
class Retirement(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cal = calendar_rows(date(2025, 1, 1), date(2026, 12, 1), available_at="2024-12-31T00:00:00Z")
        cls.days = {s["session_date"]: s for s in cls.cal if s["open_at"]}
        cls.dates = list(cls.days)
        cls.settings = book.selection("TEST", "MKT", "SEC")
        cls.panel = {}
        for j, d in enumerate(cls.dates[:400]):
            p = example(d, cls.days[d], j, index=1)
            p.update(comparison_mode="TRUE_OFI", comparison_ref=d + "/1")
            x = p["z"]["x"]
            # The relation reverses after the calibration period. Refitting
            # without x leaves the drift intact in the last-factor case.
            p["drift"] = -x * 1.8
            p["card"]["mu_id"] = p["drift"] / p["win"].fraction
            p["y"] = (p["drift"] + 26 * x) if j < 253 else -x * (3 + 0.2 * (j % 7))
            p["row"]["execution"]["points"][-1]["adjusted_price"] = 100 * exp(p["y"] / 10000)
            pred = dict(
                model_version="coeff-1",
                contributions=dict(x=x),
                day=d,
                slot=p["slot"],
                features_digest=p["row"]["features"]["digest"],
            )
            pred["digest"] = pin(pred)
            p["row"]["prediction"] = pred
            cls.panel[d] = [p]

    def setUp(self):
        self.state = dict(
            scope=scope(self.settings),
            mode="local",
            parameters=dict(DEFAULTS),
            active=dict(factors=["x"], evidence="research-approval", gate={}, regimes={}),
            study=None,
            shadow=None,
            version="coeff-1",
            candidate_pool={},
            candidate_decisions=[],
            training=dict(review_due=True, refit=False),
            factor_reviews=[],
            last_tests={},
            rejections=[],
            orders=False,
            production=False,
        )
        retirement.seal(self.state)

    def prepare(self, n):
        days = {d: self.days[d] for d in self.dates[:n]}
        self.state["training"].update(through=self.dates[n - 1], complete_sessions=n)
        self.state["effective_from"] = self.dates[n]
        self.state["fit_at"] = (
            instant(days[self.dates[n - 1]]["close_at"]) + timedelta(hours=1)
        ).isoformat()
        return days, self.state["fit_at"]

    def review(self, n, panel=None):
        days, at = self.prepare(n)
        retirement.review(self.state, days, self.panel if panel is None else panel, instant(at))
        return self.state["retirement"]["factors"]["x"]

    def advance(self, n, panel=None):
        days, at = self.prepare(n)
        advance(self.state, days, self.panel if panel is None else panel, [], ["x"], at, [])

    def register(self):
        for n in (313, 318, 323):
            track = self.review(n)
        self.assertEqual(track["count"], 3)
        self.assertEqual(track["request"]["status"], "PENDING")

    def open_shadow(self):
        self.register()
        self.advance(383)
        self.assertIsNotNone(self.state["shadow"], self.state["candidate_decisions"][-1].get("reasons"))
        retirement.seal(self.state)

    def test_strict_signed_boundaries_and_zero_variance(self):
        def test(last):
            return training.day_test(
                {i: [-1 if i < 59 else last] for i in range(60)}, aggregation="mean", alternative="less"
            )

        at = test(19)
        self.assertEqual(at["t"], -2)
        self.assertFalse(retirement._failed(at))
        below = test(nextafter(19, 0))
        self.assertTrue(retirement._failed(below))
        self.assertFalse(retirement._failed(dict(below, mean=0)))
        self.assertFalse(retirement._failed(dict(below, paired_sessions=59)))
        self.assertFalse(retirement._failed(dict(test(-1), t=None)))

    def test_no_shortcut_from_warning_duplicate_or_one_review(self):
        self.state["failure_warnings"] = [dict(factor_id="x", reason="REVIEW_REMOVAL")]
        self.assertNotIn("remove/x", _specs(self.state, ["x"], []))
        self.assertEqual(self.review(313)["count"], 1)
        self.assertEqual(self.review(313)["count"], 1)
        self.assertEqual(self.review(317)["count"], 1)
        self.assertNotIn("remove/x", _specs(self.state, ["x"], []))
        self.state = decode(canonical(self.state))
        self.state["version"] = "weekly-refit"
        retirement.seal(self.state)
        self.assertEqual(self.review(318)["count"], 2)
        track = self.review(323)
        self.assertEqual(track["count"], 3)
        self.assertEqual(len(track["history"]), 3)
        self.assertTrue(all(r["mean"] < 0 and r["t"] < -2 for r in track["history"]))
        self.assertTrue(all(len(r["folds"]) == 6 for r in track["history"]))
        self.assertEqual(self.state["training"]["ablation_family"]["adjustment"], "BY")
        self.assertEqual(_specs(self.state, ["x"], [])["remove/x"]["after"], [])
        self.assertIsNone(self.state["shadow"])
        self.assertEqual(self.state["active"]["factors"], ["x"])

    def test_nightly_training_counts_exchange_sessions_and_keeps_missing_reviews(self):
        self.state["fit_at"] = "2025-01-01T00:00:00Z"
        self.state["digest"] = pin(self.state)
        previous = self.state
        for n, expected in ((313, 1), (317, 1), (318, 2)):
            previous = signal.train(
                settings=self.settings,
                at=self.days[self.dates[n - 1]]["close_at"],
                samples=[],
                observed=iter(()),
                previous=decode(canonical(previous)),
                weekly=False,
                candidates=[],
                calendar=self.cal,
                mode="local",
            )
            track = previous["retirement"]["factors"]["x"]
            self.assertEqual(len(track["history"]), expected)
            self.assertEqual(track["count"], 0)
            self.assertEqual(previous["training"]["retirement"]["factors"][0]["paired_sessions"], 0)
            self.assertEqual(previous["candidate_decisions"], [])
            self.assertFalse(previous["orders"] or previous["production"])

    def test_bad_review_unregistered_model_and_missed_checkpoint_reset(self):
        self.assertEqual(self.review(313)["count"], 1)
        track = self.review(323)
        self.assertEqual(track["count"], 1)
        self.assertEqual(track["history"][-1]["reset"], "MISSED_REVIEW")
        missing = dict(self.panel)
        missing[self.dates[327]] = []
        track = self.review(328, missing)
        self.assertEqual(track["count"], 0)
        self.assertEqual(track["history"][-1]["paired_sessions"], 59)
        self.assertEqual(self.review(333)["count"], 1)
        other = deepcopy(self.panel)
        pred = other[self.dates[337]][0]["row"]["prediction"]
        pred["model_version"] = "other"
        del pred["digest"]
        pred["digest"] = pin(pred)
        track = self.review(338, other)
        self.assertEqual(track["count"], 0)
        self.assertIn(self.dates[337], track["history"][-1]["missing"])
        before = self.state["retirement"]["rule_version"]
        self.state["active"]["evidence"] = "different-approval"
        retirement.sync(self.state)
        self.assertNotEqual(self.state["retirement"]["rule_version"], before)
        self.assertEqual(self.review(343)["count"], 0)
        self.assertFalse(retirement.proposals(self.state))

    def test_registration_is_not_approval_and_unavailable_controls_do_not_win(self):
        self.register()
        self.advance(323)
        self.assertIn("FRESH_OOS_REQUIRED", self.state["candidate_decisions"][-1]["reasons"])
        self.advance(382)
        self.assertIsNone(self.state["shadow"])
        damaged = deepcopy(self.panel)
        del damaged[self.dates[382]][0]["row"]["execution"]
        self.advance(383, damaged)
        item = self.state["candidate_decisions"][-1]
        self.assertEqual(item["review"]["common_sessions"], 59)
        self.assertIn("INSUFFICIENT_COMMON_OOS_DAYS", item["reasons"])
        self.assertIsNone(self.state["shadow"])
        self.assertEqual(self.state["active"]["factors"], ["x"])

    def shadow_tape(self, losing=False):
        self.open_shadow()
        trial = self.state["shadow"]
        self.assertEqual(trial["fit"]["factors"], [])
        self.assertEqual(trial["validation"]["first"], self.dates[323])
        self.assertEqual(trial["validation"]["common_sessions"], 60)
        self.assertEqual(trial["validation"]["reasons"], [])
        rows, receipts = {}, []
        for d in self.dates[383:393]:
            p = deepcopy(self.panel[d][0])
            f = p["row"]["features"]
            mu = p["drift"]
            if losing:
                # Opposite realized market, identical frozen trial.
                p["y"] = -p["y"]
                p["row"]["execution"]["points"][-1]["adjusted_price"] = 100 * exp(p["y"] / 10000)
            contender = dict(
                version=trial["version"], sigma_bps=5.0, mean_bps=mu, g_equal_one=mu, contributions={}
            )
            contender.update(issued_at=f["available_at"], drift=p["drift"], gate=1.0)
            contender["digest"] = pin(contender)
            f["transform_at"] = trial["started_at"]
            pred = dict(
                shadow=contender,
                transform_at=f["transform_at"],
                drift=p["drift"],
                comparison_plan=trial["comparison_plan"],
                pair_applicable=True,
                standardized=dict(ofi=p["z"]["ofi"]),
                day=d,
                slot=p["slot"],
                model_version="coeff-1",
                issued_at=f["available_at"],
                features_digest=f["digest"],
                card_version=p["card"]["version"],
                ofi_mode="TRUE_OFI",
                controls=dict(ofi=0.0),
                sigma_bps=5.0,
                cost_bps=0.3,
                mean_bps=-mu,
                contributions={"x": -2 * mu},
            )
            pred["digest"] = pin(pred)
            p["row"]["prediction"] = pred
            close = self.days[d]["close_at"]
            result = _shadow_day([p], trial, instant(close), instant(close))
            rows[d] = [p]
            receipts.append(
                dict(
                    day=d,
                    candidate=trial["version"],
                    samples=result["samples"],
                    mode="local",
                    verified=True,
                    review_ref="fixture/" + d,
                    available_at=close,
                    reviewed_at=close,
                    seen=close,
                )
            )
        return rows, receipts

    def assess(self, rows, receipts, count=10):
        _, at = self.prepare(383 + count)
        days = {d: self.days[d] for d in list(rows)[:count]}
        assess_shadow(self.state, days, rows, at, receipts[:count])

    def test_last_factor_waits_for_ten_valid_receipts_and_stays_removed_after_refit(self):
        rows, receipts = self.shadow_tape()
        self.assess(rows, receipts, 9)
        self.assertEqual(self.state["active"]["factors"], ["x"])
        self.assertEqual(self.state["training"]["live_day_credit"], 9)
        self.assess(rows, receipts)
        self.assertIsNone(self.state["shadow"])
        self.assertEqual(self.state["active"]["factors"], [])
        self.assertEqual(self.state["rejections"][-1]["identity"], "x")
        self.assertEqual(self.state["candidate_decisions"][-1]["status"], "VALIDATED_RESEARCH")
        self.state["digest"] = pin(self.state)
        next_model = signal.train(
            settings=self.settings,
            at=self.days[self.dates[393]]["close_at"],
            samples=[],
            previous=self.state,
            weekly=True,
            candidates=[],
            calendar=self.cal,
            mode="local",
        )
        self.assertEqual(next_model["factors"], [])
        self.assertFalse(next_model["production"] or next_model["orders"])

    def test_deteriorating_shadow_rolls_back_without_touching_incumbent(self):
        original = deepcopy(self.state["active"])
        rows, receipts = self.shadow_tape(losing=True)
        self.assess(rows, receipts)
        self.assertEqual(self.state["active"], original)
        self.assertIsNone(self.state["shadow"])
        self.assertEqual(self.state["candidate_decisions"][-1]["status"], "ROLLBACK_ALERT")
        self.assertEqual(self.state["retirement"]["factors"]["x"]["count"], 0)
        self.assertFalse(retirement.proposals(self.state))
        self.assertEqual(self.review(398)["history"], [])

    def test_unverified_legacy_or_changed_request_cannot_promote(self):
        rows, receipts = self.shadow_tape()
        self.state["retirement"]["factors"]["x"]["history"][0]["t"] = -1.0
        self.assess(rows, receipts)
        self.assertEqual(self.state["candidate_decisions"][-1]["status"], "UNVERIFIED_RETIREMENT")
        self.assertEqual(self.state["training"]["live_day_credit"], 0)
        self.assertEqual(self.state["active"]["factors"], ["x"])

    def test_changed_validation_or_shadow_control_cannot_reuse_receipts(self):
        rows, receipts = self.shadow_tape()
        d = next(iter(rows))
        pred = rows[d][0]["row"]["prediction"]
        pred["model_version"] = "out-of-scope"
        del pred["digest"]
        pred["digest"] = pin(pred)
        close = instant(self.days[d]["close_at"])
        self.assertIsNone(_shadow_day(rows[d], self.state["shadow"], close, close))
        self.state["shadow"]["validation"]["comparisons"]["zero"]["t"] = 2
        self.assess(rows, receipts)
        self.assertEqual(self.state["candidate_decisions"][-1]["status"], "UNVERIFIED_RETIREMENT")
        self.assertEqual(self.state["active"]["factors"], ["x"])
