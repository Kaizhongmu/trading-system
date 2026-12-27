"""Anonymous price and Agent 3 paths. No holdout or real dispatch."""
from copy import deepcopy
from math import erfc, exp, log, sqrt
from unittest import TestCase

import test_daily as daily
import test_research_runtime as agent
from trading_system.runtime.day_residual import predict


def _reviewed(target=agent.TARGET, kind="earnings", *, revised=False, duplicate=False):
    args = daily.sample(target=target, peers=())
    names = ("UNIT", "MKT", "SECT")
    args["settings"] = agent.book.selection(*names, category="test")
    args["panel"] = {d: dict(zip(names, group.values())) for d, group in args["panel"].items()}
    a = agent.article()
    company = agent.article(article_id="independent-status", body_sha256=agent.ref("company"))
    articles = [a, agent.article(agent.APPLE)] if duplicate else [a]
    records = [r for article in articles for r in agent.checked(article)]
    records += agent.checked(company) + agent.checked(agent.company([company]))
    records += agent.checked(agent.event(articles, type=kind))
    if revised:
        update = dict(
            a,
            revision=2,
            updated_at=agent.clock("14:01"),
            body_seen_at=agent.clock("14:02"),
            body_sha256=agent.ref("corrected"),
            first_knowable_at=agent.clock("14:03"),
            available_at=agent.clock("14:04"),
        )
        change = agent.event([update], type=kind, available_at=agent.clock("14:15"))
        for vote in change["ballots"]:
            vote["at"] = agent.clock("14:10")
        records += agent.checked(update) + agent.checked(change)
    args.pop("research")
    args["research"] = agent.run(records, **args)
    return args


def _trial(args):
    return predict(**args, baseline=daily.estimate(args), errors=[])


class DayResidual(TestCase):
    def test_price_only_recompute_both_betas_candle_and_probability(self):
        args = daily.sample()
        baseline = daily.estimate(args)
        card = daily.card(args, baseline)
        before = deepcopy((args, baseline, card))
        result = predict(**args, baseline=baseline, errors=[], card=card)
        self.assertEqual(before, (args, baseline, card))
        self.assertEqual(result["status"], "research")
        self.assertFalse(result["published"])
        self.assertEqual(result["event_status"], "missing_or_partial")
        self.assertIsNone(result["event"])
        self.assertEqual(result["card_version"], card["version"])
        self.assertEqual(result["candle_contribution_bps"], card["day_slot"]["contribution_bps"])
        prior, last = list(args["panel"].values())[-2:]

        def ret(symbol):
            return 10000 * log(last[symbol]["close"] / prior[symbol]["close"])

        residual = ret("AA") - baseline["beta_market"] * ret("MB") - baseline["beta_sector"] * ret("SC")
        self.assertAlmostEqual(result["residual_bps"], residual)
        weak = card["weak"]
        bound = weak["cap_bps"]
        reversal = min(bound, max(-bound, -residual * weak["gain"]))
        mu = card["mu_close"] + (reversal - weak["components"]["reversal"]) / 2
        self.assertAlmostEqual(result["mu_close"], mu)
        self.assertAlmostEqual(result["implied_close"], last["AA"]["close"] * exp(mu / 10000))
        self.assertAlmostEqual(result["p_up"], erfc(-mu / card["day_slot"]["sigma_close"] / sqrt(2)) / 2)

    def test_agent3_early_close_age_novelty_scope_and_no_added_amplitude(self):
        args = _reviewed()
        now = _trial(args)
        self.assertEqual(now["event_status"], "matched")
        self.assertIn("NO_COLD_AMPLITUDE", now["gaps"])
        self.assertEqual(now["beta_method"], "fixed_market_prior")
        self.assertEqual(now["through"], "2026-12-24")
        self.assertEqual(now["event"]["age"], 0)
        self.assertAlmostEqual(now["event"]["weight"], 0.3 * 0.5)
        self.assertAlmostEqual(
            now["reversal_bps"], now["raw_reversal_bps"] / (1 + 0.15 * now["volatility_ratio"])
        )
        later = _trial(_reviewed("2026-12-29"))
        self.assertEqual(later["event"]["age"], 1)
        self.assertLess(now["damping"], later["damping"])
        self.assertEqual(_trial(_reviewed(kind="guidance"))["event_status"], "matched")
        self.assertEqual(_trial(_reviewed(kind="rating"))["event_status"], "no_matching_event")
        duplicate = _reviewed(duplicate=True)
        self.assertEqual(duplicate["research"]["quality"]["merged"], 1)
        self.assertEqual(_trial(duplicate)["mu_close"], now["mu_close"])
        revised = _reviewed(revised=True)
        self.assertEqual(revised["research"]["events"][0]["revision"], 2)
        self.assertEqual(_trial(revised)["event_status"], "no_matching_event")

    def test_har_interaction_without_rank_or_volume_leaking_into_mean(self):
        args = _reviewed()
        baseline = daily.estimate(args)

        def trial():
            return predict(**args, baseline=baseline, errors=[])

        before = trial()
        last = args["panel"][agent.DAY]["UNIT"]
        last["volume"] *= 5
        self.assertEqual(trial()["mu_close"], before["mu_close"])
        last["rv_bps2"] *= 5
        after = trial()
        self.assertLess(after["damping"], before["damping"])
        self.assertEqual(after["residual_bps"], before["residual_bps"])

    def test_future_price_news_and_feedback_leave_whole_result_unchanged(self):
        args = daily.sample()
        baseline = daily.estimate(args)
        card = daily.card(args, baseline)
        original = predict(**args, baseline=baseline, errors=[], card=card)
        future = "2026-12-07T16:01:00-05:00"
        args["panel"][args["target"]] = {"AA": dict(close=0, available_at=future)}
        args["research"]["events"].append(dict(first_day=card["window_end"], available_at=future))
        errors = dict(close=[dict(day=card["window_end"], available_at=future, error=1e6)])
        self.assertEqual(predict(**args, baseline=baseline, errors=errors, card=card), original)
        errors["close"][0]["available_at"] = "2026-12-04T15:59:00-05:00"
        bad = predict(**args, baseline=baseline, errors=errors)
        self.assertIn("IMMATURE_ERROR", bad["gaps"])
        self.assertIsNone(bad["p_up"])
        self.assertIn("UNDATED_ERROR", predict(**args, baseline=baseline, errors=[0.0])["gaps"])

    def test_missing_or_mismatched_inputs_do_not_become_predictions(self):
        args = _reviewed()
        baseline = daily.estimate(args)
        card = daily.card(args, baseline)
        changed = predict(**args, baseline=baseline, errors=[], card=dict(card, mu_close=0.0))
        self.assertIn("PRIOR_MISMATCH", changed["gaps"])
        args["research"]["events"][0]["intensity"] = 0.7
        self.assertIn("AGENT3_VERSION", predict(**args, baseline=baseline, errors=[])["gaps"])
        args = daily.sample()
        baseline = daily.estimate(args)
        args["research"]["events"] = [daily.event("unverified", "2026-12-04", kind="earnings")]
        self.assertIn("UNBOUND_EVENT_REVIEW", predict(**args, baseline=baseline, errors=[])["gaps"])
        args["research"]["events"] = []
        review = args["research"].pop("review")
        self.assertIn("AGENT3_REVIEW_REQUIRED", predict(**args, baseline=baseline, errors=[])["gaps"])
        args["research"]["review"] = review
        del args["panel"]["2026-12-04"]["SC"]
        lag = predict(**args, baseline=baseline, errors=[])
        self.assertEqual(lag["status"], "blocked")
        self.assertIn("LAGGED_DAILY", lag["gaps"])
        for field in ("mu_close", "p_up", "implied_close"):
            self.assertIsNone(lag[field])
