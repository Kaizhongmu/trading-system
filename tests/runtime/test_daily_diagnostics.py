"""Synthetic, isolated day cards and diagnostic receipts. No live authorizations."""
from datetime import timedelta
from math import exp, sin
from tempfile import TemporaryDirectory
from unittest import TestCase

from test_daily import sample, card, estimate
from trading_system.core import instant
from trading_system.observations import log_bps
from trading_system.runtime.book import Book, WEIGHTS, selection
from trading_system.runtime.daily_data import pin
from trading_system.runtime.daily_diagnostics import _statistics, supplement
from trading_system.runtime.daily_train import _weight
from trading_system.runtime.inputs import Feed
from trading_system.runtime.research import analyze
from trading_system.runtime.research_companies import reweight


def versioned(data):
    return dict(data, version=pin(data))


class DailyDiagnostics(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.book = Book(folder.name, "fixture")
        self.addCleanup(self.book.close)
        self.feed = Feed(self.book)
        self.args = sample()

    def test_listing_stops_fitting_and_stale_baseline_reuse(self):
        old = estimate(self.args)
        for symbol in ("AA", "PD"):
            for status in ("delisted", "invalid", "unlisted", "expired", "halted", "malformed"):
                with self.subTest(symbol=symbol, status=status):
                    self.args["research"]["companies"] = [dict(symbol=symbol, status=status)]
                    reason = "INACTIVE_TARGET" if symbol == "AA" else "INACTIVE_MEMBER"
                    self.assertIn(reason, estimate(self.args)["gaps"])
                    self.assertIn(reason, card(self.args, old)["gaps"])
            item = self.args["research"]["companies"][0]
            item.update(status="active", valid_until=self.args["at"])
            self.assertIsNone(card(self.args, old)["sigma_day"])
            item.pop("valid_until")
            item.update(status_at="2026-12-07T07:00:00-05:00")
            self.assertIn("FUTURE_COMPANY", estimate(self.args)["gaps"])
            item.pop("status_at")
            item["status"] = "unverified"
            self.assertIn("UNVERIFIED_LISTING", card(self.args, old)["gaps"])
            self.assertTrue(card(self.args, old)["diagnostic"])
            if symbol == "AA":
                self.assertEqual(estimate(self.args)["score_weighting"]["multiplier"], 1.0)

    def test_constant_daily_correlations_never_fabricate_significance(self):
        series = [dict(error=(20, 0.3), residual=(20, -0.4)) for _ in range(60)]
        out = _statistics(series, list(range(60)))
        self.assertEqual(out["tests"], 0)
        self.assertIsNone(out["residual"]["fdr_q"])
        self.assertIsNone(out["error"]["fdr_q"])
        status = _weight(
            dict(score=5.0, score_monitor=dict(out, available_at=self.args["at"])),
            None,
            instant(self.args["at"]),
        )
        self.assertTrue(status["channels"]["residual"]["exceeds"])
        self.assertFalse(status["channels"]["error"]["exceeds"])
        self.assertEqual(status["multiplier"], 1.1)

    def reviewed(self, kind, record, *, reviewer="checker", receipt=None, received=None):
        t = record["available_at"]
        self.feed.put(dict(kind=kind, fixture=True, available_at=received or t, record=record))
        r = dict(
            source_sha256=pin(record),
            subject_kind=kind,
            reviewer=reviewer,
            review_ref=receipt or pin(["review", record]),
            decision="approved",
            available_at=t,
        )
        self.feed.put(dict(kind="diagnostic_review", fixture=True, available_at=t, record=r))

    def extra(self):
        args = dict(self.args)
        args.pop("research")
        if "panel" in args:
            research = analyze(**args, records=[], previous=None)
            args.pop("panel")
        else:
            research = self.args["research"]
        return supplement(book=self.book, feed=self.feed, research=research, **args)

    def test_literature_requires_review_clock_author_scope_and_units(self):
        r = self.extra()
        self.assertIn("NO_REVIEWED_COEFFICIENT_PRIORS", r["diagnostic_status"]["gaps"])
        base = dict(
            symbol="AA",
            selection_ref=pin(self.args["settings"]),
            by="writer",
            source="published",
            prior_at="2026-10-01T12:00:00-04:00",
            available_at="2026-11-01T12:00:00-05:00",
            valid_until="2027-01-01T00:00:00-05:00",
            estimate=0.001,
            unit="log_bps",
            source_ref=pin("fixture"),
            citation="Synthetic only",
            locator="Table A",
        )
        self.reviewed("coefficient_prior", dict(base, parameter="sigma_id_bps"))
        self.reviewed("coefficient_prior", dict(base, parameter="sigma_on_bps"), reviewer="writer")
        self.reviewed("coefficient_prior", dict(base, parameter="beta_market"))
        self.reviewed(
            "coefficient_prior", dict(base, parameter="alpha_on_bps", valid_until=self.args["at"])
        )
        self.reviewed(
            "coefficient_prior",
            dict(base, parameter="alpha_id_bps"),
            received="2026-12-07T04:00:00-05:00",
        )
        extra = self.extra()
        self.assertEqual(extra["review"], r["review"])
        self.assertEqual(extra["diagnostic_status"]["agent3"], r["diagnostic_status"]["agent3"])
        self.assertEqual(set(extra["coefficient_priors"]), {"sigma_id_bps"})
        self.assertEqual(extra["diagnostic_status"]["gaps"]["UNVERIFIED_COEFFICIENT_PRIOR"], 3)
        self.args["research"] = extra
        fit = estimate(self.args)
        prior = fit["review"]["literature"]["sigma_id_bps"]
        self.assertEqual(prior["retention"], 0.42)
        self.assertTrue(prior["review_required"])
        self.assertIn("sigma_id_bps", fit["review"]["triggered"])
        self.assertIsNotNone(card(self.args, fit)["sigma_day"])
        self.reviewed("coefficient_prior", dict(base, parameter="sigma_id_bps", estimate=0.5))
        self.assertEqual(self.extra()["coefficient_priors"], {})
        self.reviewed(
            "coefficient_prior",
            dict(base, parameter="beta_sector", unit="ratio", single_value_ref="fixture-single-rate"),
        )
        self.args["research"] = self.extra()
        forced = estimate(self.args)["review"]["literature"]["beta_sector"]
        self.assertEqual(forced["retention"], 0.45)

    def test_controller_forwards_coefficient_request_and_result(self):
        from test_application import FIRST, LAST, SETTINGS, fill
        from trading_system.runtime.clock import et
        from trading_system.runtime.engine import Engine

        engine = Engine(self.book, FIRST, LAST)
        self.book.select(et(FIRST, "00:00").isoformat(), **SETTINGS)
        fill(engine, n=2)
        prior = dict(
            symbol=SETTINGS["symbol"],
            selection_ref=pin(SETTINGS),
            by="author",
            source="local",
            prior_at="2026-10-20T12:00:00-04:00",
            available_at="2026-11-21T09:45:00-05:00",
            parameter="sigma_id_bps",
            valid_until="2027-01-01T00:00:00-05:00",
            estimate=0.001,
            unit="log_bps",
            source_ref=pin("fixture"),
            citation="Synthetic only",
            locator="Fixture",
        )
        self.reviewed("coefficient_prior", prior)
        at = et(FIRST, "09:01").isoformat()
        engine.run(through=at)
        row = self.book.read("daily", FIRST)
        self.assertTrue(row["issued"])
        review = self.book.latest("fit_review", at)["review"]
        self.assertEqual(review["literature"]["sigma_id_bps"]["retention"], 0.74)
        self.assertIn("sigma_id_bps", review["triggered"])
        version = self.book.read("research", row["checkpoint"]["research"])
        self.assertEqual(review["diagnostics"], version["diagnostic_status"])
        self.assertEqual(version["version"], row["card"]["research_version"])
        self.assertEqual(self.book.verify()["labels"], 0)

    def day(self, session, i, *, late=False):
        settings = self.args["settings"]
        day = session["session_date"]
        symbols = [settings["symbol"], *settings["peers"]]
        open_time = instant(session["open_at"])
        score_at = (open_time - timedelta(hours=10)).isoformat()
        issue = (open_time - timedelta(minutes=30)).isoformat()
        close = session["close_at"]
        companies = []
        for j, symbol in enumerate(symbols):
            scores = dict.fromkeys(WEIGHTS, 5 - j % 5)
            source = pin([day, j])
            companies.append(
                dict(
                    symbol=symbol,
                    status="active",
                    category="group",
                    start=False,
                    as_of=score_at,
                    status_at=score_at,
                    valid_until=close,
                    source_version=source,
                    score_source=source,
                    scores=scores,
                    reasons={},
                    score_version=pin([source, scores, {}]),
                )
            )
        companies = reweight(companies, settings["weights"])
        proof = pin([[], [], companies, {}])
        old = versioned(
            dict(
                at=score_at,
                score_at=score_at,
                symbol=symbols[0],
                target=day,
                selection_ref=pin(settings),
                events=[],
                observations=[],
                companies=companies,
                quality={},
                review=dict(status="ready", allow_prior=True, reviewed_at=score_at, release_ref=proof),
            )
        )
        prior = versioned(
            dict(
                at=score_at,
                symbol=symbols[0],
                target=day,
                research_version=old["version"],
                beta_market=0.8,
                beta_sector=0.4,
                mu_id=1.0,
            )
        )
        checkpoint = dict(target=day, research=pin(old))
        issued = dict(
            symbol=symbols[0],
            day=day,
            issued=True,
            settings=settings,
            at=issue,
            card=prior,
            checkpoint=checkpoint,
        )

        def publish():
            self.book.send("research", pin(old), old)
            self.book.send("daily", day, issued)
            for j, item in enumerate(companies):
                if item["symbol"] == symbols[0]:
                    continue
                forecast = dict(
                    symbol=item["symbol"],
                    day=day,
                    selection_ref=pin(settings),
                    issued_at=issue,
                    available_at=issue,
                    unit="log_bps",
                    mu_id=sin(i + j),
                    score_version=item["score_version"],
                    by="writer",
                    source_ref=pin([day, j]),
                )
                received = session["open_at"] if late and j == len(companies) - 1 else issue
                self.reviewed("diagnostic_forecast", forecast, received=received)

        self.book.once("publish/" + day, issue, publish)

        def settle():
            for j, symbol in enumerate(symbols + ["MB", "SC"]):
                ret = (5 - j % 5) * 8 + sin(i + j) * 2
                value = 100 * exp(ret / 10000)
                self.feed.put(
                    dict(
                        kind="daily",
                        fixture=True,
                        day=day,
                        symbol=symbol,
                        source="test",
                        adjustment="adjusted",
                        adjustment_version="synthetic-1",
                        open=100,
                        close=value,
                        low=99,
                        high=101,
                        volume=1000,
                        available_at=close,
                    )
                )
                if not j:
                    self.book.label(
                        "daily",
                        day,
                        dict(
                            id=log_bps(100, value),
                            observed_at=close,
                            available_at=close,
                            basis="adjusted",
                        ),
                    )

        self.book.once("settle/" + day, close, settle)

    def test_effective_cross_sections_require_actual_forecasts_and_complete_days(self):
        settings = selection("AA", "MB", "SC", ["P" + str(i) for i in range(19)], category="group")
        self.args["settings"] = settings
        self.args.pop("panel")
        dates = [
            s for s in self.args["calendar"] if s["open_at"] and s["session_date"] < self.args["target"]
        ]
        self.args["research"] = versioned(
            dict(
                at=self.args["at"],
                target=self.args["target"],
                score=5.0,
                score_effective=True,
                selection_ref=pin(settings),
            )
        )
        for i, s in enumerate(dates[-46:-2]):
            self.day(s, i)
        old = self.extra()
        self.assertEqual(old["score_monitor"]["error"]["valid_days"], 44)
        self.assertIsNone(old["score_monitor"]["residual"]["correlation"])
        self.assertEqual(_weight(old, None, instant(self.args["at"]))["multiplier"], 1.2)
        self.day(dates[-2], 44, late=True)
        late = self.extra()
        self.assertEqual(late["score_monitor"]["error"]["valid_days"], 44)
        self.assertEqual(late["score_monitor"]["error"]["company_counts"][-2], 19)
        self.assertIsNone(late["score_monitor"]["error"]["fdr_q"])
        self.assertGreater(late["score_monitor"]["residual"]["correlation"], 0.3)
        self.assertEqual(late["score_monitor"]["tests"], 1)
        self.day(dates[-1], 45)
        full = self.extra()
        monitor = full["score_monitor"]
        self.assertEqual(monitor["error"]["valid_days"], 45)
        self.assertEqual(monitor["residual"]["valid_days"], 46)
        self.assertEqual(monitor["tests"], 2)
        self.assertGreater(monitor["error"]["correlation"], 0.3)
        self.assertLess(monitor["error"]["fdr_q"], 0.05)
        self.assertEqual(full["diagnostic_status"]["monitor_ref"], pin(monitor))
        weighting = _weight(full, None, instant(self.args["at"]))
        self.assertEqual(weighting["endogeneity"], "alert")
        self.assertAlmostEqual(weighting["multiplier"], 1.1)
        self.assertEqual(full["score"], 5.0)
        self.assertGreater(self.book.verify()["labels"], 0)
