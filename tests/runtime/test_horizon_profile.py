"""Small synthetic Part 1 cards and sealed Part 2 issues. No market data or performance claims."""
from contextlib import closing
from copy import deepcopy
from math import sqrt, tanh
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.runtime import __main__ as cli
from trading_system.runtime import (
    daily_data,
    horizon_model,
    horizon_profile as profile,
    horizon_study as study,
)
from trading_system.runtime.book import Book, selection
from trading_system.runtime.clock import et
from trading_system.runtime.inputs import Feed, names
from trading_system.runtime.signal_factors import pin

import test_daily
import test_horizon_study as fixture
from test_horizon_model import sample_slot
from test_signal import calendar

DAYS, TARGET = fixture.DAYS, fixture.TARGET
SESSIONS = {s["session_date"]: s for s in calendar()}


def build(folder, *, rv=True, flat=False, omit=()):
    settings = selection("TEST", "MKT", "SEC", daily={"profile_curvature": 0.0 if flat else 1.0})
    args = test_daily.sample(TARGET, peers=())
    priors, bases = {}, {}

    def issue(day, size, *, shock=0.0):
        with patch("test_horizon_model.prior", return_value=deepcopy(priors[day])), patch(
            "test_horizon_model.selection", return_value=settings
        ):
            row, daily = sample_slot(day, size=size, shock=shock)
        if day not in omit:
            daily["checkpoint"]["baseline"] = pin(bases[day])
        return row, daily

    with closing(Book(folder, "fixture")) as book:
        feed = Feed(book)
        # The immutable panel is queried as it stood before each target session.
        with book.transaction():
            for d, rows in list(args["panel"].items())[-28:]:
                for symbol, bar in zip(names(settings), rows.values()):
                    record = dict(bar, day=d, symbol=symbol, fixture=True, kind="daily")
                    if rv and symbol == "TEST":
                        # Every historical session in this short prefix was regular.
                        record["rv_buckets_bps2"] = [record["rv_bps2"] / (12 + 4)] * 12 + [
                            record["rv_bps2"] / 4
                        ]
                    feed.put(record)
        for day in DAYS:
            at = et(day, "08:30").isoformat()
            data = dict(
                args,
                settings=settings,
                target=day,
                at=at,
                panel=feed.panel(settings, at, day),
                research=dict(args["research"], target=day, at=at),
            )
            base = test_daily.estimate(data)
            card = test_daily.card(data, base)
            assert card["status"] == "research", card["gaps"]
            bases[day], priors[day] = base, card
            _, daily = issue(day, 32)
            prior = daily["card"]
            book.once("fit/" + day, base["at"], lambda: book.send("baseline", pin(base), base))
            book.once("prior/" + day, at, lambda: book.send("prior", pin(prior), prior))
    with patch("test_horizon_study.sample_slot", side_effect=issue):
        plan = fixture.create(folder)
    return plan, issue


def read(folder, plan):
    with closing(Book(folder, "fixture", readonly=True)) as book:
        before = book.verify()
        result = study.evaluate(
            book, plan, first=TARGET, last=TARGET, horizons=(6,), probability_mode="residual-profile"
        )
        assert book.verify() == before
        return result


class ProfileTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "run"

    def test_two_scales_share_days_labels_and_output_before_scoring(self):
        plan, _ = build(self.folder)
        report = read(self.folder, plan)
        self.assertEqual(report["plan"]["residual_scale"], profile.VERSION)
        self.assertFalse(report["promoted"] or report["live_shadow_days"] or report["published"])
        self.assertIsNone(report["plan"]["w6"])
        self.assertNotIn("w6", report["scores"]["paired"])
        a, b = report["profiles"][DAYS[0]], report["profiles"][TARGET]
        self.assertEqual((a["source"]["method"], a["source"]["slots"]), ("rv_shrinkage", 195))
        self.assertEqual(
            (b["source"]["method"], b["source"]["rv_days"], b["source"]["slots"]), ("u_prior", 0, 105)
        )
        self.assertEqual((a["available"], a["changed_residual"]), (16, 14))
        # Fifteen slots at the mean weight, then a zero residual. Only the fitted
        # coefficients change this day's probabilities, not its feature values.
        self.assertEqual((b["available"], b["changed_residual"]), (16, 0))
        trial = report["fits"][TARGET]["6"]
        self.assertEqual((trial["n"], trial["dates"]), (32, list(DAYS[:2])))
        self.assertEqual(trial["n"], trial["uniform"]["n"])
        self.assertNotEqual(trial["training_ref"], trial["uniform"]["training_ref"])
        paired = report["scores"]["paired"]["uniform"]
        self.assertEqual((paired["planned"], paired["issued"], paired["probability_n"]), (102, 16, 16))
        self.assertEqual(paired, report["scores"]["daily"][0]["paired"]["uniform"])
        self.assertNotEqual(paired["brier"], paired["baseline_brier"])
        self.assertAlmostEqual(paired["gain"], paired["baseline_brier"] - paired["brier"])
        with closing(Book(self.folder, "fixture")) as book:
            feed = Feed(book)
            d = DAYS[0]
            latest = feed.price("TEST", d, plan["as_of"])
            feed.put(dict(latest, available_at=et(TARGET, "12:58").isoformat(), rv_buckets_bps2=[1] * 13))
        self.assertEqual(report, read(self.folder, plan))

    def test_uniform_is_identical_including_fit_and_early_close(self):
        plan, issue = build(self.folder, rv=False, flat=True)
        report = read(self.folder, plan)
        result = report["scores"]["paired"]["uniform"]
        self.assertEqual(result["probability_n"], 16)
        self.assertEqual(result["gain"], 0.0)
        self.assertTrue(all(d["changed_residual"] == 0 for d in report["profiles"].values()))
        with closing(Book(self.folder, "fixture", readonly=True)) as book:
            for day, n in ((DAYS[0], 384), (TARGET, 204)):
                row, daily = issue(day, n)
                f = horizon_model.features(row, daily, 6)
                source, weights = profile._curve(Feed(book), daily, SESSIONS[day], study._receipt)
                scaled = profile.transform(f, row, daily["card"], weights, source)
                self.assertEqual(f["values"], scaled["values"])
                self.assertEqual(source["method"], "u_prior")

    def test_input_bucket_edges_and_risk_increase_never_use_next_six_minutes(self):
        _, issue = build(self.folder)
        with closing(Book(self.folder, "fixture", readonly=True)) as book:
            for day, minutes_total in ((DAYS[0], 390), (TARGET, 210)):
                _, daily = issue(day, minutes_total - 6)
                card = daily["card"]
                source, w = profile._curve(Feed(book), daily, SESSIONS[day], study._receipt)
                self.assertNotEqual(w[14], w[15])
                self.assertEqual(profile.interval_mass(w, 2, 28, 30), w[14])
                self.assertEqual(profile.interval_mass(w, 2, 30, 32), w[15])
                # Only an arithmetic probe, 09:59–10:01 is not a scheduled model issue.
                self.assertAlmostEqual(profile.interval_mass(w, 2, 29, 31), (w[14] + w[15]) / 2)
                with self.assertRaisesRegex(ValueError, "PROFILE_RANGE"):
                    profile.interval_mass(w, 2, minutes_total - 1, minutes_total + 1)
                for n in (30, 32, minutes_total - 6):
                    # Keep the last early-close probe away from tanh saturation.
                    r, a = issue(day, n, shock=0.16 if (day, n) == (TARGET, 204) else 0.0)
                    f = horizon_model.features(r, a, 6)
                    t = profile.transform(f, r, card, w, source)
                    j = n // 2 - 1
                    self.assertEqual(t["scale_bps"], card["sigma_slots"][j])
                    self.assertEqual(t["variance_mass"], w[j])
                    self.assertEqual(
                        t["values"]["residual"], [tanh(f["residual_bps"] / card["sigma_slots"][j])]
                    )
                    flat_scale = card["sigma_day"] * sqrt(2 / minutes_total)
                    self.assertEqual(f["values"]["residual"], [tanh(f["residual_bps"] / flat_scale)])
                    changed = {k for k in f["values"] if f["values"][k] != t["values"][k]}
                    # Bucket two of the seven-bucket U prior lies exactly at the daily mean.
                    if (day, n) == (TARGET, 32):
                        self.assertEqual(t["scale_bps"], flat_scale)
                        self.assertFalse(changed)
                    else:
                        self.assertEqual(changed, {"residual"})
                    self.assertEqual(t["horizon_end"], f["horizon_end"])
                    if n == minutes_total - 6:
                        self.assertGreater(w[j], 2 / minutes_total)
                        self.assertLess(abs(t["values"]["residual"][0]), abs(f["values"]["residual"][0]))
                    zero = w.copy()
                    zero[j] = 0
                    with self.assertRaisesRegex(ValueError, "PROFILE_ZERO_MASS"):
                        profile.transform(f, r, card, zero, source)

    def test_missing_on_assessment_abstains_without_borrowing_uniform_output(self):
        plan, _ = build(self.folder, omit=(TARGET,))
        result = read(self.folder, plan)
        self.assertEqual(result["profiles"][TARGET]["reason"], "PROFILE_BASELINE_MISSING")
        self.assertEqual(result["gaps"]["6"]["PROFILE_BASELINE_MISSING"], 16)
        pair = result["scores"]["paired"]["uniform"]
        self.assertEqual((pair["issued"], pair["baseline_issued"], pair["probability_n"]), (0, 16, 0))
        self.assertIsNone(pair["gain"])
        self.assertEqual(result["scores"]["uniform_all_issued"], 16)

    def test_missing_training_day_costs_both_arms_the_same_labels(self):
        plan, _ = build(self.folder, omit=(DAYS[0],))
        result = read(self.folder, plan)
        fit = result["fits"][TARGET]["6"]
        self.assertEqual(fit["n"], fit["uniform"]["n"])
        self.assertEqual((fit["n"], fit["days"], fit["reason"]), (16, 1, "SHORT_HISTORY"))
        self.assertEqual(fit["uniform_all"]["n"], 32)
        self.assertEqual(result["scores"]["uniform_all_issued"], 16)
        self.assertEqual(result["scores"]["paired"]["uniform"]["joint_issued"], 0)

    def test_missing_relabelled_or_incomplete_curve_is_unknown(self):
        _, issue = build(self.folder)
        _, daily = issue(TARGET, 32)
        with closing(Book(self.folder, "fixture", readonly=True)) as book:
            feed = Feed(book)
            for update, reason in (
                (lambda b, c: c.pop("shares"), "PROFILE_MISSING"),
                (lambda b, c: c["shares"].pop(), "VARIANCE_SHARES"),
                (lambda b, c: c["sigma_slots"].pop(), "PROFILE_MISMATCH"),
                (lambda b, c: c.update(profile_method="rv_shrinkage"), "PROFILE_MISMATCH"),
                (lambda b, c: b["profiles"]["210"].update(sessions=[TARGET]), "PROFILE_SOURCE"),
                (lambda b, c: b["config"]["defaults"].update(profile_curvature=0.0), "PROFILE_CONFIG"),
                (lambda b, c: c.update(beta_market=c["beta_market"] + 0.1), "PROFILE_BASELINE"),
                (lambda b, c: b.update(panel_version="0" * 64), "PROFILE_HISTORY"),
                (lambda b, c: b.update(at=et(TARGET, "11:00").isoformat()), "BASELINE_SCOPE"),
            ):
                a = deepcopy(daily)
                cp = a["checkpoint"]
                b = book.read("baseline", cp["baseline"])
                card = a["card"]
                update(b, card)
                for item in (b, card):
                    item["version"] = pin({k: v for k, v in item.items() if k != "version"})
                    if item is b:
                        card["baseline_version"] = b["version"]
                cp.update(baseline=pin(b), card=pin(card))

                def ref(_, topic, key):
                    return {"prior": card, "baseline": b}[topic]

                with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                    profile._curve(feed, a, SESSIONS[TARGET], ref)

    def test_cli_excludes_stacking_and_live_use(self):
        args = [
            "trade",
            "horizon-study",
            "--run",
            "isolated",
            "--first",
            TARGET,
            "--last",
            TARGET,
            "--probability-mode",
            "residual-profile",
            "--horizons",
            "6",
        ]
        with patch("sys.argv", args), patch.object(study, "study", return_value={}) as run, patch.object(
            cli, "show"
        ):
            cli.main()
            self.assertEqual(run.call_args.kwargs["probability_mode"], "residual-profile")
        for invalid in (
            [*args, "--opening-market"],
            [*args, "--probe", "state"],
            [*args, "30"],
            ["trade", "start", "--probability-mode", "residual-profile"],
        ):
            with patch("sys.argv", invalid), patch.object(study, "study") as run, self.assertRaisesRegex(
                ValueError, "HORIZON_"
            ):
                cli.main()
            run.assert_not_called()
