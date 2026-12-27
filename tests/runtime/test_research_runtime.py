"""Synthetic data only. No online search, real memberships or business approvals."""
from copy import deepcopy
from datetime import date
from math import exp, sin, cos
from pathlib import Path
import sqlite3
import tempfile
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import canonical, decode, instant
from trading_system.news_routes import APPLE, WEB
from trading_system.runtime import book, research, research_sources as sources
from trading_system.runtime.research_companies import reweight
from trading_system.runtime.research_evidence import ref
from trading_system.runtime.research_policy import ResearchPolicy
from trading_system.trading_clock import calendar_rows

DAY = "2026-12-24"
TARGET = "2026-12-28"
CAL = calendar_rows(date(2026, 5, 1), date(2027, 1, 12), available_at="2026-02-01T12:00:00Z")
NAMES = ["UNIT", "OTHERA", "OTHERB", "OTHERC", "OTHERD", "OTHERE"]
SETTINGS = book.selection(NAMES[0], "MKT", "SECT", NAMES[1:], category="test")


def clock(t, day=DAY):
    return day + "T" + t + ":00-05:00"


def article(channel=WEB, **options):
    name = "fixture-web" if channel == WEB else "fixture-apple"
    data = dict(
        channel=channel,
        publisher="Fixture issuer" if channel == WEB else "Reuters",
        article_id=name,
        title="Synthetic observation",
        locator=name,
        revision=1,
        credibility="official" if channel == WEB else "media",
        coverage="complete",
        evidence_level="body",
        time_precision="exact",
        claim_type="fact",
        published_at=clock("13:01"),
        first_seen_at=clock("13:02"),
        body_seen_at=clock("13:03"),
        first_knowable_at=clock("13:04"),
        available_at=clock("13:05"),
        admission="pending",
        domains=["test"],
        symbols=NAMES,
        facts=["Synthetic fact"],
        summary="Synthetic",
        attributed_opinions=[],
        body_sha256=ref(name),
        by="author",
    )
    if channel == WEB:
        data.update(source_url="https://example.invalid/fixture", topic="Issuer IR")
    return dict(data, **options)


def checked(row, when=None, **options):
    return [
        row,
        dict(
            dict(
                kind="verification",
                source_sha256=ref(row),
                reviewer="separate",
                decision="approved",
                review_ref="receipt/" + ref(row),
                available_at=when or row["available_at"],
            ),
            **options,
        ),
    ]


def company(src, symbol="UNIT", index=1, **options):
    keys = [ref(r) for r in src]
    q = []
    for year, quarter, day in (
        (2025, 4, "12-31"),
        (2026, 1, "03-31"),
        (2026, 2, "06-30"),
        (2026, 3, "09-30"),
    ):
        q.append(
            dict(
                quarter=f"{year}Q{quarter}",
                period_end=f"{year}-{day}",
                unit="test million",
                basis="quarter",
                disclosed_at=clock("13:01"),
                source_ref=keys[0],
                revenue=100 + 10 * index,
                prior_revenue=100,
                operating_income=2 * index,
                gross_profit=31,
                cash_from_operations=10,
                capex=3,
                cash=13,
                debt=6,
                sbc=1,
            )
        )
    basis = {
        k: dict(stage="repeat_commercial", reason="fixture", article_refs=keys)
        for k in ("barrier", "maturity", "demand_fit")
    }
    return dict(
        dict(
            kind="company",
            name="Synthetic " + symbol,
            category="test",
            symbol=symbol,
            status="active",
            by="author",
            available_at=clock("13:09"),
            article_refs=keys,
            status_ref=keys[0],
            exchange="NYSE",
            instrument="common",
            valid_until=clock("14:00", "2027-01-03"),
            quarters=q,
            basis=basis,
            claims=[dict(field="product_route", kind="issuer", text="test", source_ref=keys[0])],
        ),
        **options,
    )


def event(src, **options):
    ballots = [
        dict(
            judge="synthetic" + str(i),
            kind="human",
            independent=True,
            isolation="isolated" + str(i),
            at=clock("13:17"),
            direction=0.2 + i * 0.1,
            intensity=0.4 + i * 0.1,
        )
        for i in range(3)
    ]
    return dict(
        dict(
            kind="event",
            article_refs=[ref(s) for s in src],
            by="author",
            symbol="UNIT",
            type="earnings",
            document_id="test-document",
            window_ref="test-window",
            available_at=clock("13:18"),
            ballots=ballots,
            reason="synthetic",
        ),
        **options,
    )


def run(records, **overrides):
    kw = dict(
        settings=SETTINGS,
        at=clock("23:59"),
        target=TARGET,
        calendar=CAL,
        panel={},
        records=records,
        previous=None,
    )
    return research.analyze(**dict(kw, **overrides))


def market():
    panel = {}
    for i, d in enumerate(r for r in CAL if r["close_at"] and r["session_date"] <= DAY):
        day = d["session_date"]
        prices = {}
        for j, symbol in enumerate((*NAMES, "MKT", "SECT")):
            close = (100 + j) * exp(0.0005 * i + 0.01 * sin(0.7 * i + j) + 0.003 * cos(0.05 * i * j))
            op = close * (1 + 0.002 * cos(i + j))
            prices[symbol] = dict(
                open=op,
                high=close * 1.01,
                low=close * 0.99,
                close=close,
                volume=1000 + int(50 * sin(i + j)),
                source="fixture",
                post_bps=0,
                available_at=d["close_at"],
                adjustment="adjusted",
                adjustment_version="fixture",
            )
        panel[day] = prices
    return panel


class ResearchTests(TestCase):
    def test_calendar_gaps_and_source_silence(self):
        r = run([])
        self.assertEqual("degraded", r["review"]["status"])
        self.assertTrue(r["review"]["allow_prior"])
        self.assertIsNone(r["score"])
        self.assertFalse(r["events"])
        self.assertEqual(r["quality"]["session_start"], clock("07:00"))
        self.assertEqual(len(r["quality"]["routes"][APPLE]["without_body"]), 7)
        self.assertTrue(r["review"]["tasks"])
        self.assertFalse(r["review"]["production"])
        with self.assertRaisesRegex(ValueError, "RESEARCH_CALENDAR"):
            run([], calendar=CAL[:10] + CAL[11:])
        bad = dict(r, score=5)
        with self.assertRaisesRegex(ValueError, "PREVIOUS_RESEARCH"):
            run([], previous=bad)

    def test_heads_are_not_facts_even_with_a_review(self):
        a = article()
        for raw in (
            dict(a, evidence_level="headline", body_seen_at=None),
            dict(a, coverage="partial"),
            dict(a, time_precision="unknown", published_at=None),
            dict(a, published_at=clock("13:04")),
            dict(a, is_backfill=True),
            dict(a, claim_type="opinion"),
            dict(a, by="separate"),
        ):
            r = run(checked(raw) + checked(event([raw])))
            self.assertEqual(0, r["quality"]["registered"])
            self.assertEqual([], r["event_ledger"])
        unchecked = run([a])
        self.assertFalse(unchecked["news"][0]["usable"])
        self.assertNotIn("facts", unchecked["news"][0])
        delayed = checked(a, when=clock("15:00"))
        self.assertEqual(run([a], at=clock("14:59")), run(delayed, at=clock("14:59")))
        self.assertEqual(1, run(delayed)["quality"]["registered"])
        tampered = deepcopy(delayed)
        tampered[0]["title"] = "edited"
        self.assertEqual(0, run(tampered)["quality"]["registered"])

    def test_independent_route_and_asof(self):
        a, b = article(APPLE), article()
        good = checked(a) + checked(b)
        r = run(good + [a])
        self.assertEqual(r["quality"]["registered"], 2)
        self.assertEqual(r["quality"]["duplicates"], 1)
        self.assertEqual(r["quality"]["routes"][WEB]["usable"], 1)
        self.assertEqual(r["quality"]["routes"][APPLE]["usable"], 1)
        self.assertEqual(run(good), run(list(reversed(good))))
        future = article(article_id="future", available_at=clock("23:59", "2026-12-25"))
        self.assertEqual(run(good), run(good + checked(future)))
        broken = run(good + [dict(a, title="Incompatible edition")])
        self.assertEqual(broken["quality"]["registered"], 1)
        self.assertEqual(broken["news"][0]["channel"], WEB)
        malformed = run(good + [article(article_id="bad", source_url="https://user@example.invalid")])
        self.assertEqual(malformed["quality"]["registered"], 2)

    def test_clock_verified_trends_and_metric_derivation(self):
        a, b = article(), article(APPLE)
        keys = [ref(a), ref(b)]
        job = dict(
            kind="trend",
            sector="test",
            subsector="example",
            logic="check",
            demand_scale="5 units",
            article_refs=keys,
            topic="technology",
            duration="structural",
            expected_window="quarter",
            category="test",
            by="author",
            available_at=clock("15:15"),
            confidence=0.4,
            probability=0.6,
            impact=0.7,
            falsifiers=["reversal"],
            drivers=["orders"],
        )
        source = checked(a) + checked(b)
        self.assertFalse(run(source + checked(dict(job, article_refs=[ref(a)])))["trends"])
        self.assertEqual(run(source + checked(job))["trends"][0]["rank"], 1)
        for i, day in enumerate(["2026-12-11", "2026-12-17", "2026-12-23"]):
            source += checked(
                dict(
                    kind="indicator",
                    symbol="UNIT",
                    by="author",
                    article_refs=keys,
                    available_at=clock("15:16"),
                    sector="test",
                    subsector="example",
                    unit="units",
                    category="test",
                    metric="orders",
                    metric_type="demand",
                    observed_on=day,
                    period="week",
                    value=10 + i,
                )
            )
        trends = run(source + checked(job))["trends"]
        self.assertEqual(len(trends), 2)
        metric = next(r for r in trends if "method" in r)
        self.assertEqual(metric["probability"], 0.75)
        self.assertEqual(metric["observations"], 3)
        self.assertEqual(metric["duration"], "short_term")
        old = run(source)
        self.assertEqual(
            run(source, previous=old, at=clock("23:59", "2026-12-27"))["assessment_at"], old["at"]
        )

    def test_complete_scores_and_partial_bounds(self):
        a, b = article(), article(APPLE)
        source = checked(a) + checked(b)
        initial = source + checked(company([a, b]))
        r = run(initial)
        unit = next(c for c in r["companies"] if c["symbol"] == "UNIT")
        self.assertEqual(unit["missing_fields"], ["growth", "profitability"])
        self.assertIsNone(unit["total"])
        self.assertAlmostEqual(unit["covered_weight"], 0.7)
        self.assertEqual(7, unit["detail"]["quarters"][-1]["free_cash_flow"])
        self.assertEqual(unit["scores"]["rule40"], 2)
        full = initial[:]
        for i, symbol in enumerate(NAMES[1:], 2):
            full += checked(company([a, b], symbol=symbol, index=i))
        r = run(full)
        self.assertEqual(r["rank"], 6)
        self.assertEqual(len(r["companies"]), 6)
        self.assertEqual(r["companies"][0]["scores"]["growth"], 5)
        self.assertEqual(r["companies"][-1]["scores"]["profitability"], 1)
        self.assertGreater(r["score"], 1)
        weights = dict.fromkeys(book.WEIGHTS, 0)
        weights["barrier"] = 100
        copy = deepcopy(r["companies"])
        new = reweight(r["companies"], weights)
        self.assertEqual({row["rank"] for row in new}, {1})
        self.assertEqual(copy, r["companies"])
        self.assertEqual(
            sorted(c["score_version"] for c in copy), sorted(c["score_version"] for c in new)
        )
        self.assertIsNone(reweight([unit], weights)[0]["total"])
        with self.assertRaisesRegex(ValueError, "WEIGHTS"):
            reweight(copy, dict(weights, demand_fit=True))
        invalid = company([a, b])
        invalid["quarters"][1]["unit"] = "other"
        broken = run(source + checked(invalid))
        unit = next(c for c in broken["companies"] if c["symbol"] == "UNIT")
        self.assertIsNone(unit["scores"]["rule40"])
        self.assertIn("fiscal_evidence_invalid", unit["gaps"])

    def test_partial_ratings_are_independent_of_the_financial_sheet(self):
        a, b = article(), article(APPLE)
        records = checked(a) + checked(b)

        def read(**data):
            item = dict(field="analyst", kind="third_party", source_ref=ref(b), text="fixture", **data)
            return run(records + checked(company([a, b], claims=[item])))

        for dist, avg, missing in (({"test": 2}, None, "average_target"), ({}, 19.5, "distribution")):
            r = read(distribution=dist, average_target=avg, as_of=DAY)
            c = next(x for x in r["companies"] if x["symbol"] == "UNIT")
            self.assertEqual(len(c["detail"]["quarters"]), 4)
            (item,) = c["detail"]["claims"]["analyst"]
            self.assertEqual((item["distribution"], item["average_target"]), (dist, avg))
            self.assertIn("analyst." + missing, c["gaps"])
        r = read(distribution={"single": 1}, average_target=22)
        c = next(x for x in r["companies"] if x["symbol"] == "UNIT")
        (item,) = c["detail"]["claims"]["analyst"]
        self.assertIn("analyst.average_target", c["gaps"])
        self.assertIn("analyst.distribution", c["gaps"])
        self.assertEqual(item["single_rating"], "single")
        self.assertIsNone(item["average_target"])
        for claim in (
            dict(distribution={"one": -2}),
            dict(distribution={"bad": True}),
            dict(distribution={"a": 3, " A ": 2}),
            dict(distribution={"a": 3}, average_target=-1),
            dict(distribution={"a": 3}, as_of=TARGET),
        ):
            self.assertEqual(read(**claim)["quality"]["errors"]["COMPANY_INVALID"], 1)

    def test_valuation_requires_period_and_peg_growth_horizon(self):
        from trading_system.runtime.research_visible import comparisons

        a, b = article(), article(APPLE)
        for basis, keys in (
            ("未知", set()),
            ("TTM / EPS growth unknown", set()),
            ("TTM / EPS growth 0Y", set()),
            ("TTM", {"pe", "ps"}),
            ("FY2026", {"pe", "ps"}),
            ("NTM / EPS growth forward 2Y", {"pe", "ps", "peg"}),
        ):
            with self.subTest(basis=basis):
                rows = checked(a) + checked(b)
                claim = dict(
                    field="valuation",
                    kind="fact",
                    source_ref=ref(a),
                    text="snapshot",
                    ps=4,
                    pe=12,
                    peg=2,
                    as_of=DAY,
                    valuation_basis=basis,
                )
                for i, sym in enumerate(NAMES, 1):
                    rows += checked(company([a, b], symbol=sym, index=i, claims=[claim]))
                r = run(rows)
                self.assertEqual((r["score"], r["rank"]), (2.9, 6))
                self.assertEqual(r["companies"][-1]["detail"]["claims"]["valuation"][0]["peg"], 2)
                by_key = {x["metric"] for x in comparisons(r["companies"])["UNIT"]}
                self.assertEqual(by_key, keys | {"rule40"})

    def test_multiples_compare_unique_same_day_peers_and_never_revise_scores(self):
        from trading_system.runtime.research_visible import comparisons

        a, b = article(), article(APPLE)
        rows = checked(a) + checked(b)
        base = dict(
            field="valuation",
            kind="fact",
            source_ref=ref(a),
            text="snapshot",
            ps=4,
            pe=12,
            peg=2,
            as_of=DAY,
            valuation_basis="TTM / EPS growth 3Y",
        )
        variations = [
            [base],
            [dict(base, ps=2, pe=-3), dict(base, ps=2, pe=-3, source_ref=ref(b))],
            [dict(base, ps=5, pe=7), dict(base, ps=9, pe=7, source_ref=ref(b))],
            [dict(base, as_of=DAY[:-2] + "23")],
            [dict(base, valuation_basis="Forward")],
            [dict(base, as_of=None)],
        ]
        for i, (sym, claims) in enumerate(zip(NAMES, variations), 1):
            rows += checked(company([a, b], symbol=sym, index=i, claims=claims))
        result = run(rows)["companies"]
        saved = deepcopy(result)
        selected = {r["metric"]: r for r in comparisons(result)["UNIT"]}
        self.assertEqual(result, saved)
        self.assertEqual(selected["ps"]["median"], 2)
        self.assertEqual(selected["ps"]["difference"], 2)
        self.assertEqual(len(selected["ps"]["peers"]), 1)
        self.assertEqual(len(selected["ps"]["peers"][0]["sources"]), 2)
        self.assertEqual(selected["pe"]["median"], 7)
        self.assertEqual(selected["peg"]["equal"], 2)
        self.assertEqual(len(selected["rule40"]["peers"]), 5)
        _, two, three, four, five, six = sorted(result, key=lambda c: NAMES.index(c["symbol"]))
        two["status"] = "halted"
        three["start"] = True
        four["detail"]["quarters"][-1]["period_end"] = "2026-09-29"
        five["category"] = "separate"
        six["detail"]["quarters"][-1]["unit"] = "another unit"
        self.assertFalse(comparisons(result))

    def test_start_benchmark_and_halt(self):
        a, b = article(symbols=NAMES + ["EXTRA"]), article(APPLE, symbols=NAMES + ["EXTRA"])
        base = checked(a) + checked(b)
        halted = company([a, b], status="halted")
        extra = company(
            [a, b], symbol="EXTRA", start=True, related_to="UNIT", link="customer", transmission="fixture"
        )
        unlisted = company([a, b], symbol="BENCH", exchange="unlisted", status="unlisted")
        unlisted["symbol"] = None
        r = run(base + checked(halted) + checked(extra) + checked(unlisted))
        self.assertEqual(r["review"]["status"], "blocked")
        self.assertTrue(next(x for x in r["companies"] if x["symbol"] == "EXTRA")["start"])
        self.assertTrue(any(x["status"] == "unlisted" for x in r["companies"]))
        self.assertTrue(all(x["rank"] is None for x in r["companies"]))

    def test_event_first_day_conflict_and_revision(self):
        a, b = article(), article(APPLE)
        company_source = article(article_id="independent-status", body_sha256=ref("stable-status"))
        base = checked(a) + checked(b) + checked(company_source) + checked(company([company_source, b]))
        obj = event([a, b])
        source = base + checked(obj)
        original = run(source)
        (first,) = original["events"]
        self.assertEqual(first["first_day"], TARGET)
        self.assertEqual(first["session_type"], "postmarket")
        self.assertEqual(first["source_tier"], "official")
        self.assertAlmostEqual(first["direction"], 0.3)
        self.assertEqual(original["quality"]["merged"], 1)
        self.assertEqual(first["first_known_at"], clock("13:04"))
        self.assertNotIn("ballots", canonical(original).decode())
        self.assertEqual(run(source, previous=original)["event_delta"], [])
        revision = dict(
            a,
            revision=2,
            updated_at=clock("14:01"),
            body_seen_at=clock("14:02"),
            body_sha256=ref("correction"),
            first_knowable_at=clock("14:03"),
            available_at=clock("14:04"),
        )
        changed = event([revision], available_at=clock("14:15"))
        for vote in changed["ballots"]:
            vote.update(direction=-0.3, at=clock("14:10"))
        later = source + checked(revision) + checked(changed)
        self.assertEqual(run(source, at=clock("14:00")), run(later, at=clock("14:00")))
        new = run(later, previous=original)
        (update,) = new["events"]
        self.assertEqual(update["event_id"], first["event_id"])
        self.assertEqual(update["prior_revision_ref"], first["version"])
        self.assertEqual(update["first_known_at"], first["first_known_at"])
        self.assertEqual(update["direction"], -0.3)
        self.assertEqual(len(new["event_versions"]), 2)
        self.assertEqual(new["event_versions"][0], first)
        gap = run(base, previous=original)
        self.assertFalse(gap["review"]["allow_prior"])

    def test_shadow_only_ambiguous_or_backfilled_events(self):
        a, b = article(), article(APPLE)
        base = checked(a) + checked(b) + checked(company([a, b]))
        for options in (dict(is_backfill=True), dict(same_tier_conflict=True)):
            r = run(base + checked(event([a], **options)))
            self.assertEqual(len(r["event_ledger"]), 1)
            self.assertFalse(r["events"])
        vote = event([a])
        vote["ballots"][0]["direction"] = -0.7
        self.assertFalse(run(base + checked(vote))["events"])
        vote["ballots"][0]["judge"] = vote["ballots"][1]["judge"]
        self.assertFalse(run(base + checked(vote))["event_ledger"])
        self.assertFalse(
            run(base + checked(event([a], surprise="above", consensus_ref=ref(b))))["events"]
        )
        early = dict(a, published_at=clock("12:59"))
        r = run(checked(early) + checked(b) + checked(company([early, b])) + checked(event([early])))
        self.assertEqual(r["events"][0]["first_day"], DAY)
        self.assertEqual(r["events"][0]["session_type"], "intraday")

    def test_no_late_clear_and_no_cross_scope_match_for_thesis_checks(self):
        old = "2026-12-23"

        def prev(row):
            return {
                key: value.replace(DAY, old)
                if isinstance(value, str) and value.startswith(DAY)
                else value
                for key, value in row.items()
            }

        a, b = prev(article()), prev(article(APPLE))
        rule = dict(
            metric="demand",
            op="lt",
            threshold=8,
            condition="test",
            horizon=2,
            unit="unit",
            source_ref=ref(a),
        )
        c = prev(company([a, b], quarters=[], invalidations=[rule]))
        z = article(article_id="latest", domains=["test", "other"])
        rows = checked(a) + checked(b) + checked(c) + checked(z)

        def indicator(src, d, value, t, category="test"):
            return checked(
                dict(
                    kind="indicator",
                    by="author",
                    article_refs=[ref(src)],
                    symbol="UNIT",
                    metric="demand",
                    category=category,
                    observed_on=d,
                    unit="unit",
                    value=value,
                    available_at=clock(t),
                )
            )

        rows += indicator(z, DAY, 6, "15:00")
        rows += indicator(a, old, 12, "16:00")
        rows += indicator(z, DAY, 11, "16:20", "other")
        result = run(rows)
        (item,) = (t for t in result["review"]["tasks"] if t["reason"] == "REASSESS")
        self.assertEqual((item["owner"], item["scope"]), ("Agent2", "UNIT/demand"))
        check = item["check"]
        self.assertEqual((check["state"], check["value"], check["observed_on"]), ("triggered", 6, DAY))
        self.assertEqual(check["evidence_refs"], [ref(z)])
        revised = dict(
            z,
            revision=2,
            updated_at=clock("16:10"),
            body_seen_at=clock("16:15"),
            first_knowable_at=clock("16:18"),
            available_at=clock("16:20"),
            body_sha256=ref("new"),
        )
        for rev in (revised, dict(revised, revision=3)):
            delivery = rows + checked(rev) + indicator(rev, DAY, 5, "16:31")
            frozen = run(delivery, at=clock("16:19"))
            self.assertIn("REASSESS", frozen["gaps"])
            for when in ("16:20", "16:30"):
                current = run(delivery, at=clock(when), previous=frozen)
                (wait,) = (x for x in current["tasks"] if x["reason"] == "METRIC_WITHDRAWN")
                self.assertEqual(wait["check"]["observed_on"], DAY)
                self.assertEqual(wait["check"]["evidence_refs"], [])
                self.assertIsNone(wait["check"]["value"])
                self.assertNotIn("REASSESS", current["gaps"])
            restored = run(delivery, at=clock("16:31"), previous=current)
            if rev["revision"] == 2:
                (rec,) = (x for x in restored["tasks"] if x["reason"] == "REASSESS")
                self.assertEqual(rec["check"]["value"], 5)
                self.assertEqual(rec["check"]["evidence_refs"], [ref(rev)])
            else:
                self.assertIn("METRIC_WITHDRAWN", restored["gaps"])
        # The new edition may report the following day's actual measurement,
        # but does not redate original publication or enable later periods.
        earlier = prev(z)
        revised_later = dict(
            revised, published_at=earlier["published_at"], first_seen_at=earlier["first_seen_at"]
        )
        revised_rows = checked(a) + checked(b) + checked(c) + checked(earlier) + checked(revised_later)
        revised_rows += indicator(a, old, 12, "16:00") + indicator(revised_later, DAY, 5, "16:31")
        self.assertNotIn("REASSESS", run(revised_rows, at=clock("16:30"))["gaps"])
        updated = run(revised_rows, at=clock("16:31"))
        self.assertIn("REASSESS", updated["gaps"])
        self.assertNotIn("INDICATOR_INVALID", updated["quality"]["errors"])
        later = run(revised_rows + indicator(revised_later, TARGET, 9, "16:45"))
        self.assertEqual(later["quality"]["errors"]["INDICATOR_INVALID"], 1)
        self.assertIn("REASSESS", later["gaps"])
        # An invalid or never admitted metric does not block a legitimate older observation.
        invalid = checked(a) + checked(b) + checked(c) + checked(z) + indicator(a, old, 12, "16:00")
        for pending in (indicator(z, DAY, 6, "17:00"), indicator(z, TARGET, 6, "15:00")):
            self.assertNotIn("METRIC_WITHDRAWN", run(invalid + pending + checked(revised))["gaps"])
        third = article(article_id="other")
        rows += checked(third) + indicator(third, DAY, 12, "17:00")
        self.assertIn("REASSESS", run(rows, at=clock("16:59"))["gaps"])
        hold = run(rows)
        self.assertNotIn("REASSESS", hold["gaps"])
        (task,) = (t for t in hold["review"]["tasks"] if t["reason"] == "METRIC_CONFLICT")
        self.assertEqual(task["check"]["state"], "unknown")
        self.assertEqual(task["check"]["evidence_refs"], sorted([ref(z), ref(third)]))
        self.assertIsNone(task["check"]["value"])
        late = dict(
            revised,
            updated_at=clock("17:10"),
            body_seen_at=clock("17:11"),
            first_knowable_at=clock("17:12"),
            available_at=clock("17:15"),
        )
        exposed = rows + checked(late)
        self.assertIn("METRIC_CONFLICT", run(exposed, at=clock("17:14"))["gaps"])
        settled = run(exposed, at=clock("17:16"))
        check = next(x for x in settled["observations"] if x["symbol"] == "UNIT")["invalidation"][0]
        self.assertEqual((check["state"], check["value"]), ("clear", 12))
        self.assertEqual(instant(check["source_available_at"]), instant(clock("17:00")))
        self.assertEqual(instant(check["available_at"]), instant(clock("17:15")))
        self.assertEqual(check["evidence_refs"], [ref(third)])

    def test_upcoming_announcement_clock_precedes_receipt_and_ties_withhold(self):
        a, b = article(), article(APPLE)
        base = checked(a) + checked(b) + checked(company([a, b]))

        def plan(src, cancel, t, review):
            return checked(
                dict(
                    kind="upcoming",
                    by="author",
                    article_refs=[ref(src)],
                    symbol="UNIT",
                    type="macro",
                    scheduled_day=TARGET,
                    major=True,
                    schedule_ref="A",
                    cancelled=cancel,
                    available_at=clock(t),
                ),
                when=clock(review),
            )

        stale = plan(a, False, "13:10", "16:00")
        stop = plan(b, True, "13:30", "15:59")
        for data in [stop + stale, stale + stop]:
            out = run(base + data)
            self.assertFalse(out["upcoming"])
            self.assertEqual(out["schedule_decisions"][0]["state"], "cancelled")
        on = plan(a, False, "13:30", "16:00")
        conflict = run(base + stop + on)
        self.assertEqual(conflict["schedule_decisions"][0]["state"], "conflict")
        self.assertIn("SCHEDULE_CONFLICT", conflict["gaps"])
        self.assertFalse(conflict["upcoming"])
        restore = run(base + stop + stale + plan(a, False, "16:05", "17:01"))
        self.assertEqual(restore["upcoming"][0]["type"], "macro")
        self.assertEqual(restore["schedule_decisions"][0]["state"], "scheduled")

    def test_withdrawn_plan_never_reinstates_prior_notice_before_new_support(self):
        a, b = article(), article(APPLE)
        d = article(article_id="independent", body_sha256=ref("independent"))
        base = checked(a) + checked(b) + checked(d) + checked(company([a, d]))

        def eventday(src, cancel, t, review):
            return checked(
                dict(
                    kind="upcoming",
                    by="author",
                    article_refs=[ref(src)],
                    symbol="UNIT",
                    type="macro",
                    scheduled_day=TARGET,
                    major=True,
                    schedule_ref="A",
                    cancelled=cancel,
                    available_at=clock(t),
                ),
                when=clock(review),
            )

        initial = base + eventday(a, False, "13:10", "16:00") + eventday(b, True, "13:30", "15:59")
        revised = dict(
            b,
            revision=2,
            body_sha256=ref("correction"),
            body_seen_at=clock("16:15"),
            updated_at=clock("16:10"),
            available_at=clock("16:20"),
            first_knowable_at=clock("16:18"),
        )
        for change in (revised, dict(revised, revision=3)):
            data = initial + checked(change)
            self.assertEqual(run(data, at=clock("16:19"))["schedule_decisions"][0]["state"], "cancelled")
            r = run(data)
            self.assertFalse(r["upcoming"])
            self.assertEqual(r["schedule_decisions"][0]["state"], "withdrawn")
        renewed = run(initial + checked(revised) + eventday(revised, False, "16:26", "16:33"))
        self.assertEqual(renewed["upcoming"][0]["article_refs"], [ref(revised)])
        unverified = run(
            base
            + eventday(a, False, "13:10", "16:00")
            + eventday(b, True, "13:30", "16:30")
            + checked(revised)
        )
        self.assertEqual(unverified["schedule_decisions"][0]["state"], "scheduled")

    def test_alerts_and_future_schedule(self):
        a, b = article(), article(APPLE)
        condition = dict(
            metric="demand",
            op="lt",
            threshold=8,
            condition="synthetic",
            horizon=2,
            unit="unit",
            source_ref=ref(a),
        )
        source = checked(a) + checked(b) + checked(company([a, b], invalidations=[condition]))
        obs = lambda r: next(x for x in r["observations"] if x["symbol"] == "UNIT")
        self.assertEqual(obs(run(source))["invalidation"][0]["state"], "unknown")
        fields = dict(available_at=clock("16:00"), by="author", article_refs=[ref(a)], symbol="UNIT")
        source += checked(
            dict(
                fields,
                kind="indicator",
                unit="unit",
                category="test",
                metric="demand",
                observed_on=DAY,
                value=6,
            )
        )
        source += checked(
            dict(
                fields,
                kind="upcoming",
                type="macro",
                major=True,
                scheduled_day=TARGET,
                schedule_ref="schedule-test",
            )
        )
        source += checked(
            dict(
                fields,
                kind="weak",
                signal_type="analyst",
                signal_bps=2,
                expected_bps=1,
                confidence=0.3,
                valid_until=clock("17:00", TARGET),
            )
        )
        r = run(source)
        self.assertEqual(r["upcoming"][0]["scheduled_day"], TARGET)
        self.assertEqual(obs(r)["invalidation"][0]["state"], "triggered")
        self.assertEqual(obs(r)["weak"]["analyst"]["signal_bps"], 2)
        self.assertIn("REASSESS", r["gaps"])

    def test_market_records_history_no_carry(self):
        panel = market()
        r = run([], panel=panel)
        unit = next(x for x in r["observations"] if x["symbol"] == "UNIT")
        self.assertEqual([d["day"] for d in unit["days"]], ["2026-12-23", DAY])
        self.assertIsNone(unit["days"][-1]["volume_ratio"])  # Half-day denominator
        self.assertEqual(unit["history"]["sample_count"], 0)
        self.assertIsNotNone(unit["days"][-1]["ma_distance_sigma"])
        del panel[DAY]["UNIT"]
        missing = run([], panel=panel)
        self.assertEqual(
            next(x for x in missing["observations"] if x["symbol"] == "UNIT")["days"][-1],
            dict(day=DAY, missing_fields=["bar"]),
        )
        panel[DAY]["UNIT"] = dict(market()[DAY]["UNIT"], available_at=clock("16:00", TARGET))
        self.assertEqual(missing, run([], panel=panel))
        regular = run(
            [],
            panel=panel,
            at=clock("23:59", "2026-11-05"),
            target="2026-11-06",
            policy=ResearchPolicy(match_tolerance=1),
        )
        unit = next(x for x in regular["observations"] if x["symbol"] == "UNIT")
        self.assertGreaterEqual(unit["history"]["sample_count"], 3)
        self.assertLess(max(unit["history"]["matched_days"]), "2026-11-05")
        self.assertIsNotNone(unit["history"]["confidence"])

    def test_only_explicit_amplitude_and_latest_company_sources(self):
        a, b = article(), article(APPLE)
        source = checked(a) + checked(b) + checked(company([a, b]))
        entry = dict(
            kind="event_prior",
            type="earnings",
            direction_group="positive",
            unit="log_bps",
            by="author",
            article_refs=[ref(a)],
            approved=True,
            approval_ref="fixture",
            approved_at=clock("15:00"),
            valid_until=clock("15:00", TARGET),
            surprise="above",
            available_at=clock("15:01"),
            on_bps=2,
            id_bps=3,
        )
        key = "earnings|positive|above|unspecified|unspecified"
        self.assertEqual(run(source + checked(entry))["event_priors"][key]["on_bps"], 2)
        self.assertEqual(run(source + checked(dict(entry, approved=False)))["event_priors"], {})
        revised = dict(
            a,
            revision=2,
            available_at=clock("17:00"),
            updated_at=clock("14:00"),
            body_seen_at=clock("15:01"),
            first_knowable_at=clock("15:02"),
        )
        withdrawn = run(source + checked(revised) + checked(entry))
        self.assertEqual(withdrawn["event_priors"], {})
        self.assertTrue(all(c["status"] == "unverified" for c in withdrawn["companies"]))


class SourceTests(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_reader_capture_never_becomes_body_or_backdated_annotation(self):
        file = self.root / "Reader.sqlite"
        conn = sqlite3.connect(file)
        conn.execute("CREATE TABLE ZARTICLE(ZPAYLOAD BLOB,ZISTEST INTEGER)")
        card = dict(
            id="synthetic",
            importMethod="authorized_apple_news_desktop",
            capturedAt=clock("13:00"),
            publisher="Barron’s",
            originalTitle="fixture",
            rawLead="private lead",
            summaryChinese="generated annotation",
            evidence="user_provided_body",
            publishedAt=clock("09:00"),
            primaryCategoryID="today",
            translatedTitle="future",
        )
        for value in (
            card,
            dict(card, importMethod="manual_apple_news_entry"),
            dict(card, publisher="unlisted"),
            dict(card, importMethod="fixture_test"),
        ):
            conn.execute("INSERT INTO ZARTICLE VALUES (?,0)", (canonical(value),))
        conn.execute("INSERT INTO ZARTICLE VALUES (?,1)", (canonical(card),))
        conn.commit()
        conn.close()
        initial = file.read_bytes()
        rows = sources.reader_records(file, until=clock("13:20"))
        (row,) = rows
        self.assertEqual(row["publisher"], "Barron's")
        self.assertEqual(row["evidence_level"], "lead")
        self.assertIsNone(row["published_at"])
        self.assertNotIn("private lead", str(row))
        self.assertNotIn("today", str(row))
        self.assertNotIn("generated annotation", str(row))
        self.assertEqual(
            sources.reader_records(file, until=clock("12:59"))[0]["reason"], "NO_SAVED_CARDS"
        )
        self.assertEqual(initial, file.read_bytes())
        self.assertEqual(run(rows)["quality"]["registered"], 0)
        empty = self.root / "missing.sqlite"
        self.assertEqual(sources.reader_records(empty)[0]["reason"], "READER_UNAVAILABLE")
        self.assertFalse(empty.exists())

    def test_legacy_streams_without_admission_clock_remain_observations(self):
        file = self.root / "preview.jsonl"
        data = article(available_at=None, first_knowable_at=None)
        file.write_bytes(canonical(data) + b"\n")
        (row,) = sources.read_records(file)
        self.assertIsNone(row["registration_at"])
        self.assertEqual(row["available_at"], data["body_seen_at"])
        r = run(checked(row))
        self.assertEqual(r["quality"]["registered"], 0)
        self.assertIsNone(r["news"][0]["registered_at"])
        self.assertIsNone(r["news"][0]["available_at"])
        file.write_bytes(b'{"kind":1,"kind":2}')
        with self.assertRaises(ValueError):
            sources.read_records(file)

    def test_parallel_routes_and_subscription_failures(self):
        def query(topic):
            if topic == "SEC":
                return [{"title": "test", "publisher": "Synthetic", "url": "https://example.invalid/q"}]
            if topic == "Exchange":
                raise TimeoutError()
            return []

        result = sources.collect_routes(path=self.root / "missing.sqlite", search=query)
        self.assertEqual(result[APPLE][0]["kind"], "gap")
        self.assertEqual(len(result[WEB]), len(sources.WEB_TOPICS))
        self.assertEqual(result[WEB][0]["evidence_level"], "title_or_snippet")
        self.assertEqual(result[WEB][2]["reason"], "SEARCH_FAILED")
        self.assertTrue(all(x["reason"] == "SEARCH_NOT_CONNECTED" for x in sources.search_records(None)))

    def test_sec_and_ir_feed_are_discovery_only(self):
        recent = dict(
            accessionNumber=["0000000001-26-000001"],
            primaryDocument=["example.htm"],
            form=["8-K"],
            acceptanceDateTime=["test time"],
        )
        data = dict(cik=1, name="synthetic", filings=dict(recent=recent))
        with patch.object(sources, "_get", return_value=canonical(data)) as get:
            (row,) = sources.sec_records("0001", agent="synthetic")
            get.assert_called_once_with(
                "https://data.sec.gov/submissions/CIK0000000001.json", "synthetic"
            )
            self.assertEqual(row["admission"], "lead")
            self.assertIsNone(row["published_at"])
            self.assertEqual(sources.sec_records("2", agent="synthetic")[0]["kind"], "gap")
        feed = b"<rss><channel><item><title>test</title><link>https://example.invalid/page</link></item></channel></rss>"
        with patch.object(sources, "_get", return_value=feed):
            (row,) = sources.issuer_records(
                "https://example.invalid/rss",
                publisher="synthetic",
                approved_host="example.invalid",
                agent="synthetic",
            )
            self.assertEqual(row["topic"], "Issuer IR")
            self.assertEqual(row["coverage"], "partial")
            with self.assertRaises(ValueError):
                sources.issuer_records(
                    "https://example.invalid/rss",
                    publisher="synthetic",
                    approved_host="other.invalid",
                    agent="synthetic",
                )
        self.assertEqual(sources.candidate_records(self.root)["companies"], [])

    def test_private_candidate_projection_time_and_integrity(self):
        from desktop.review_packet import assemble
        from trading_system.core import digest
        from importlib.util import find_spec

        if not find_spec("jsonschema"):
            self.skipTest("The candidate adapter uses the project's runtime dependencies.")

        def write(path, data):
            path.write_bytes(data)
            path.chmod(0o600)
            return digest(data)

        root = self.root.resolve()
        deck = root / "首批候选"
        for folder in (deck, deck / "test", root / "预检"):
            folder.mkdir(mode=0o700)
        source = dict(
            id="u",
            title="fixture",
            date=DAY,
            url="https://example.invalid/ir",
            locator="test",
            publisher="sim",
            seen_at=clock("09:10"),
        )
        ledger = dict(
            source,
            symbol="UNIT",
            publication_at=None,
            checked_at=clock("09:11"),
            registered_at=clock("09:12"),
            excerpt="original-private",
            excerpt_sha256=digest(b"original-private"),
        )
        doc = dict(
            symbol="UNIT",
            name="sim",
            category="example",
            observation_at=clock("09:13"),
            facts=["[u] example"],
            management=["[u] claim"],
            assessment=["[u] test"],
            risks=[],
            watch=[],
            gaps=["fixture"],
            sources=[source],
            scores=[dict(value=x, reason="[u] test") for x in (3, None, None, 4, 3, 2)],
        )
        path = deck / "test" / "UNIT.json"
        sha = write(path, canonical(doc))
        second = write(path.with_suffix(".skill1.jsonl"), canonical(ledger))
        index = dict(topic="example", batch="synthetic", approved=[["test/UNIT.json", sha, second]])
        pin = write(root / "本机试阅-证据核对-v1.json", canonical(index))
        raw, _ = assemble(deck, as_of=clock("09:14"), **index)
        write(root / "预检" / "review.json", raw)
        review = decode(raw)
        evidence = dict(
            batch="synthetic",
            review_digest=ref(review),
            index_sha256=pin,
            unit="USD million",
            quarters=["2025Q4", "2026Q1", "2026Q2", "2026Q3"],
            companies={
                "UNIT": dict(
                    candidate_sha256=sha,
                    ledger_sha256=second,
                    basis="fixture",
                    revenue=["10"] * 4,
                    prior_revenue=["40"],
                    operating_income=["1"] * 4,
                )
            },
        )
        evidence["checksum"] = ref(evidence)
        write(root / "评分依据-v2.json", canonical(evidence))

        def view(t=clock("09:14"), **options):
            return sources.candidate_records(root, at=t, **options)

        self.assertFalse(view(clock("09:13"))["companies"])
        self.assertFalse(view(review["valid_until"])["companies"])
        preview = view()
        (company_row,) = preview["companies"]
        self.assertTrue(preview["preview_only"])
        self.assertNotIn("original-private", str(preview))
        self.assertEqual(company_row["detail"]["rule40_pct"], 10)
        self.assertIsNone(company_row["rank"])
        self.assertIsNone(company_row["total"])
        changed = dict.fromkeys(book.WEIGHTS, 0)
        changed["barrier"] = 100
        other = view(weights=changed)["companies"][0]
        self.assertEqual(other["scores"], company_row["scores"])
        self.assertEqual(other["provisional_interval"], dict(lower=3.0, upper=3.0))
        self.assertFalse(other["precision_eligible"])
        self.assertEqual(run([preview])["events"], [])
        path.write_bytes(canonical(dict(doc, category="changed")))
        self.assertFalse(view()["companies"])

    def test_reused_receipt_and_different_official_claims(self):
        a, b = article(), article(APPLE)
        left = checked(a)
        right = checked(b, review_ref=left[1]["review_ref"])
        r = run(left + right)
        self.assertEqual(r["quality"]["registered"], 0)
        self.assertIn("CONFLICTING_REVIEWS", r["gaps"])
        c = article(article_id="other-issuer", body_sha256=ref("different"), publisher="fixture alt")
        opposite = event([c], available_at=clock("14:00"))
        for v in opposite["ballots"]:
            # Each conflicting report has a distinct assessment, prior to its delivery.
            v.update(direction=-0.3, at=clock("13:55"))
        source = checked(a) + checked(b) + checked(c) + checked(company([a, b]))
        r = run(source + checked(event([a])) + checked(opposite))
        self.assertEqual(len(r["event_ledger"]), 1)
        self.assertIn("same_tier_conflict", r["event_ledger"][0]["exclusions"])
        self.assertFalse(r["events"])
        self.assertIn("EVENT_CONFLICT", r["gaps"])


class ReviewRegressions(TestCase):
    @staticmethod
    def selected(result):
        return next(r for r in result["companies"] if r["symbol"] == SETTINGS["symbol"])

    @staticmethod
    def last_day(result):
        return next(r for r in result["observations"] if r["symbol"] == SETTINGS["symbol"])["days"][-1]

    def test_rt06_future_families_removed_before_all_measurements_and_versions(self):
        from trading_system.runtime import daily

        def project(panel):
            findings = run([], panel=panel)
            inputs = dict(
                settings=SETTINGS,
                at=clock("23:59"),
                target=TARGET,
                calendar=CAL,
                panel=panel,
                research=findings,
            )
            baseline = daily.fit(**inputs, labels=[], previous=None)
            card = daily.prior(**inputs, baseline=baseline, errors=[])
            self.assertIsNotNone(card["sigma_day"])
            return findings, baseline, card

        original = market()
        original[DAY]["UNIT"].update(available_at=clock("13:20"))
        del original[DAY]["UNIT"]["post_bps"]
        before, base, card = project(original)
        self.assertIsNone(self.last_day(before)["after_hours_bps"])
        for prefix, name in (
            ("post", "post_bps"),
            ("pre", "pre_bps"),
            ("iv", "iv_bps"),
            ("rv", "rv_bps2"),
        ):
            with self.subTest(field=prefix):
                modified = deepcopy(original)
                row = modified[DAY]["UNIT"]
                row[name] = 9700
                row[prefix + "_at"] = clock("23:59", "2026-12-25")
                row[prefix + "_ref"] = "future"
                prior = deepcopy(modified)
                result, fit, forecast = project(modified)
                self.assertEqual(modified, prior)
                self.assertIsNone(self.last_day(result)["after_hours_bps"])
                self.assertEqual(
                    self.last_day(result)["snapshot_ref"], self.last_day(before)["snapshot_ref"]
                )
                self.assertEqual(result["review"]["release_ref"], before["review"]["release_ref"])
                self.assertEqual(result["version"], before["version"])
                self.assertEqual(result, before)
                self.assertEqual(fit, base)
                self.assertEqual(forecast, card)
                row[name] = "invalid-future"
                row[prefix + "_at"] = None
                self.assertEqual(run([], panel=modified), before)
        visible = deepcopy(original)
        visible[DAY]["UNIT"].update(post_at=clock("19:00"), post_bps=12)
        observed = run([], panel=visible, at=clock("19:00"))
        self.assertEqual(self.last_day(observed)["after_hours_bps"], 12)
        self.assertEqual(self.last_day(observed)["post_at"], clock("19:00"))
        self.assertNotEqual(
            self.last_day(observed)["snapshot_ref"], self.last_day(before)["snapshot_ref"]
        )
        self.assertIsNone(self.last_day(run([], panel=visible, at=clock("18:59")))["after_hours_bps"])

    def test_first_peer_group_uses_active_members_and_does_not_refit_an_existing_cohort(self):
        a, b = article(), article(APPLE)
        news = checked(a) + checked(b)
        rows = news[:]
        for i, s in enumerate(NAMES, 1):
            rows += checked(company([a, b], symbol=s, index=i), when=clock("15:45" if i < 6 else "15:47"))
        seed = run(news, at=clock("15:42"))
        before = run(rows, at=clock("15:46"), previous=seed)
        initial = self.selected(before)
        self.assertEqual((before["score"], before["rank"]), (None, None))
        self.assertEqual(initial["missing_fields"], ["growth", "profitability"])
        self.assertEqual(before["score_at"], clock("15:46"))
        batch = run(rows, previous=before, at=clock("15:48"))
        ready = self.selected(batch)
        direct = run(rows, at=clock("15:48"))
        self.assertEqual(ready["score_version"], self.selected(direct)["score_version"])
        self.assertEqual((batch["score"], batch["rank"]), (2.9, 6))
        self.assertEqual(batch["assessment_at"], seed["at"])
        self.assertEqual(batch["next_assessment_at"], seed["next_assessment_at"])
        self.assertEqual(batch["score_at"], batch["at"])
        self.assertEqual(ready["first_scored_at"], before["at"])
        self.assertEqual(ready["score_source"], initial["score_source"])
        self.assertEqual(ready["reasons"]["growth"]["peers"], 5)
        self.assertEqual(
            [ready["scores"][k] for k, v in initial["scores"].items() if v is not None],
            [v for v in initial["scores"].values() if v is not None],
        )
        halted = rows + checked(
            dict(
                kind="listing",
                symbol=NAMES[-1],
                article_refs=[ref(a)],
                status_ref=ref(a),
                status="halted",
                by="author",
                available_at=clock("15:49"),
            )
        )
        for prior in (None, seed, before):
            withheld = run(halted, previous=prior)
            self.assertIsNone(withheld["score"])
            self.assertEqual(self.selected(withheld)["missing_fields"], ["growth", "profitability"])
        excluded = run(halted, previous=batch)
        self.assertEqual(self.selected(excluded)["score_version"], ready["score_version"])
        self.assertEqual((excluded["score"], excluded["rank"]), (2.9, 5))
        self.assertEqual(excluded["score_at"], batch["at"])
        fresh = company([a, b], index=99, available_at=clock("16:00"))
        current = run(rows + checked(fresh), previous=batch)
        c = self.selected(current)
        self.assertNotEqual(c["source_version"], c["score_source"])
        self.assertEqual(c["score_version"], ready["score_version"])
        self.assertEqual(ref({k: v for k, v in batch.items() if k != "version"}), batch["version"])
        # A legacy snapshot can contain an incumbent score without the new
        # per-category state. Reconstruct its peer refs; do not rescore it.
        legacy = {k: v for k, v in direct.items() if k not in ("version", "assessment_inputs")}
        upgraded = run(halted, previous=dict(legacy, version=ref(legacy)))
        self.assertEqual(self.selected(upgraded)["score_version"], ready["score_version"])
        self.assertEqual(upgraded["rank"], 5)

    def test_first_qualified_trend_uses_inclusive_ny_dates_and_does_not_reset_on_revision(self):
        a, b = article(published_at=clock("00:00", "2026-12-04")), article(APPLE)

        def data(item, at, logic):
            return dict(
                kind="trend",
                sector="test",
                subsector="example",
                logic=logic,
                demand_scale="5 units",
                article_refs=[ref(item), ref(b)],
                topic="technology",
                duration="structural",
                expected_window="quarter",
                category="test",
                by="author",
                available_at=clock(at),
                confidence=0.4,
                probability=0.6,
                impact=0.7,
                falsifiers=["reversal"],
                drivers=["orders"],
            )

        news = checked(a) + checked(b)
        seed = run(news, at=clock("15:42"))
        backup = article(
            article_id="another",
            locator="another",
            source_url="https://example.invalid/another",
            body_sha256=ref("independent"),
        )
        earlier = checked(backup) + checked(data(backup, "15:44", "previous"))
        self.assertEqual(run(news + earlier)["trends"][0]["logic"], "previous")
        accepted = news + earlier + checked(data(a, "15:45", "first"))
        first = run(accepted, previous=seed, at=clock("15:46"))
        self.assertEqual(first["trends"][0]["logic"], "first")
        self.assertEqual(first["trends"][0]["assessed_at"], first["at"])
        self.assertEqual(first["assessment_at"], seed["at"])
        self.assertEqual(
            run(accepted + checked(data(a, "16:00", "next")), previous=first)["trends"], first["trends"]
        )
        outdated = dict(a, published_at=clock("23:59", "2026-12-03"))
        self.assertEqual(
            run(checked(outdated) + checked(b) + checked(data(outdated, "15:45", "too old")))["trends"],
            [],
        )
        revised = dict(
            a,
            revision=2,
            updated_at=clock("16:01"),
            body_seen_at=clock("16:02"),
            body_sha256=ref("changed"),
            first_knowable_at=clock("16:03"),
            available_at=clock("16:04"),
        )
        changed = accepted + checked(revised)
        revoked = run(changed, previous=first, at=clock("16:05"))
        self.assertEqual(revoked["trends"], [])
        self.assertEqual(
            run(changed + checked(data(revised, "17:00", "revise")), previous=revoked)["trends"], []
        )

    def test_status_only_profile_never_locks_an_empty_score_or_prevents_weekly_recovery(self):
        a, b = article(), article(APPLE)
        empty = company([a, b], quarters=[], basis={})
        rows = checked(a) + checked(b) + checked(empty)
        before = run(rows, at=clock("13:10"))
        selected = self.selected(before)
        self.assertEqual(selected["status"], "active")
        self.assertEqual(selected["source_version"], ref(empty))
        self.assertIsNone(selected["score_version"])
        self.assertNotIn("UNIT", before.get("assessment_inputs", {}).get("profiles", {}))
        for i, s in enumerate(NAMES, 1):
            rows += checked(company([a, b], symbol=s, index=i, available_at=clock("14:00")))
        incoming = run(rows)
        self.assertEqual((incoming["score"], incoming["rank"]), (2.9, 6))
        prior = {k: v for k, v in before.items() if k != "version"}
        prior["assessment_inputs"] = dict(
            profiles={"UNIT": dict(source=ref(empty), at=before["at"])}, trends={}
        )
        for previous in (before, dict(prior, version=ref(prior))):
            with self.subTest(legacy="assessment_inputs" in previous):
                out = run(rows, previous=previous)
                self.assertEqual(
                    self.selected(out)["score_version"], self.selected(incoming)["score_version"]
                )
                self.assertEqual(sum(c["rank"] is not None for c in out["companies"]), 6)
                self.assertEqual(out["next_assessment_at"], before["next_assessment_at"])
                self.assertEqual(out["score_at"], out["at"])
        late = rows[:4] + checked(empty, when=clock("15:47")) + rows[6:]
        for earlier in (None, run(late, at=clock("15:46"))):
            after = run(late, at=clock("15:48"), previous=earlier)
            self.assertEqual((after["score"], after["rank"]), (2.9, 6))
            self.assertEqual(len(self.selected(after)["detail"]["quarters"]), 4)
            self.assertEqual(
                self.selected(after)["source_version"], self.selected(incoming)["source_version"]
            )
        # Even a partial substantive assessment stays frozen.
        partial = company([a, b], quarters=[], available_at=clock("13:12"))
        more = rows + checked(partial)
        early = run(more, at=clock("13:30"))
        current = run(more, previous=early)
        self.assertEqual(self.selected(current)["score_source"], ref(partial))
        self.assertEqual(self.selected(current)["score_version"], self.selected(early)["score_version"])
        self.assertIsNone(current["rank"])

    def test_legacy_empty_sheet_after_article_revision_needs_proof_before_releasing(self):
        a, b = article(), article(APPLE)
        updated = dict(
            a,
            revision=2,
            updated_at=clock("13:40"),
            body_seen_at=clock("13:41"),
            body_sha256=ref("updated body"),
            first_knowable_at=clock("13:42"),
            available_at=clock("13:43"),
        )
        empty = company([a, b], basis={}, quarters=[])
        start = checked(a) + checked(b) + checked(empty)
        old = run(start, at=clock("13:30"))
        old.pop("version")
        row = self.selected(old)
        row["score_source"] = ref(empty)
        row["score_version"] = ref([ref(empty), row["scores"], row["reasons"]])
        old["assessment_inputs"] = dict(
            profiles={"UNIT": dict(at=old["at"], source=ref(empty))}, trends={}
        )
        ready = start + checked(updated)
        for i, s in enumerate(NAMES, 1):
            ready += checked(
                company([updated, b], symbol=s, index=i, available_at=clock("13:52")), when=clock("14:00")
            )
        prior = dict(old, version=ref(old))
        frozen = deepcopy(prior)
        out = run(ready, at=clock("14:01"), previous=prior)
        self.assertEqual((out["score"], out["rank"]), (2.9, 6))
        self.assertEqual(out["score_at"], out["at"])
        self.assertEqual(prior, frozen)
        for change in ("no_receipt", "other_source", "metric_only", "peer_support"):
            with self.subTest(change=change):
                protected = deepcopy(old)
                first_row = self.selected(protected)
                if change == "no_receipt":
                    first_row["score_version"] = None
                elif change == "other_source":
                    first_row["source_version"] = ref("another company file")
                elif change == "metric_only":
                    first_row["detail"]["financials"] = {"growth": 0.0}
                else:
                    protected["assessment_inputs"]["profiles"]["UNIT"]["growth"] = dict(
                        at=old["at"], peers=[ref("peer")]
                    )
                rejected = run(ready, at=clock("14:01"), previous=dict(protected, version=ref(protected)))
                self.assertIsNone(rejected["score"])
                self.assertIsNone(rejected["rank"])
        partial = company([a, b], quarters=[])
        notes = checked(a) + checked(b) + checked(partial)
        scored = run(notes, at=clock("13:30"))
        after = run(notes + ready[len(start) :], at=clock("14:01"), previous=scored)
        self.assertIsNone(after["score"])
        self.assertEqual(after["assessment_inputs"]["profiles"]["UNIT"]["source"], ref(partial))

    def test_rt07_frozen_assessment_always_refreshes_trading_state(self):
        a, b = article(), article(APPLE)
        source = checked(a) + checked(b)
        for i, name in enumerate(NAMES, 1):
            source += checked(company([a, b], symbol=name, index=i))
        initial = run(source)
        old = self.selected(initial)
        self.assertIsNotNone(initial["score"])
        update = clock("10:00", "2026-12-25")
        later = clock("23:59", "2026-12-25")
        for state in ("halted", "delisted", "unlisted", "expired"):
            with self.subTest(state=state):
                fresh = company([a, b], status=state, index=100, available_at=update)
                records = source + checked(fresh)
                out = run(records, previous=initial, at=later)
                current = self.selected(out)
                self.assertFalse(out["review"]["allow_prior"])
                self.assertEqual(out["review"]["status"], "blocked")
                self.assertEqual(current["status"], "delisted" if state == "unlisted" else state)
                self.assertEqual(current["status_at"], update)
                self.assertIsNone(out["score"])
                self.assertIsNone(out["rank"])
                self.assertEqual(current["scores"], old["scores"])
                self.assertEqual(current["score_version"], old["score_version"])
                self.assertEqual(out["assessment_at"], initial["assessment_at"])
                self.assertNotEqual(current["detail"]["quarters"], old["detail"]["quarters"])
                self.assertEqual(
                    run(records, at=later)["review"]["allow_prior"], out["review"]["allow_prior"]
                )
                self.assertEqual(run(records), initial)
                self.assertEqual(self.selected(initial)["status"], "active")
        # Identical evidence, independently reviewed status only. Revoking
        # the stop must not depend on running a new three-week assessment.
        halted = company([a, b], status="halted", available_at=update)
        halt = run(source + checked(halted), previous=initial, at=later)
        resume_at = clock("11:00", "2026-12-26")
        renewed = company([a, b], available_at=resume_at)
        resumed = run(source + checked(halted) + checked(renewed), previous=halt, at=resume_at)
        self.assertTrue(resumed["review"]["allow_prior"])
        self.assertEqual(resumed["score"], initial["score"])
        self.assertEqual(resumed["assessment_at"], initial["assessment_at"])

    def test_expiry_and_conflicting_listing_receipts_hold(self):
        a, b = article(), article(APPLE)
        expiry = clock("15:00", "2026-12-25")
        first = company([a, b], valid_until=expiry)
        source = checked(a) + checked(b) + checked(first)
        old = run(source)
        expired = run(source, previous=old, at=expiry)
        self.assertEqual(self.selected(expired)["status"], "expired")
        self.assertFalse(expired["review"]["allow_prior"])
        at = clock("16:12", "2026-12-25")
        status = dict(
            kind="listing",
            symbol="UNIT",
            article_refs=[ref(a)],
            status_ref=ref(a),
            status="halted",
            by="author",
            available_at=at,
        )
        r = run(source + checked(status), previous=old, at=at)
        self.assertEqual(self.selected(r)["status"], "halted")
        self.assertEqual(self.selected(r)["source_version"], self.selected(old)["source_version"])
        second = dict(
            status,
            status="active",
            exchange="NYSE",
            instrument="common",
            valid_until=clock("20:00", "2026-12-25"),
        )
        both = run(source + checked(status) + checked(second), previous=old, at=at)
        self.assertEqual(self.selected(both)["status"], "invalid")
        self.assertFalse(both["review"]["allow_prior"])

    def test_intraday_flag_requires_latest_active_independent_evidence(self):
        timing = dict(
            published_at=clock("12:01"),
            first_seen_at=clock("12:02"),
            body_seen_at=clock("12:03"),
            first_knowable_at=clock("12:04"),
            available_at=clock("12:05"),
        )
        a, b = article(**timing), article(APPLE, **timing)
        source = (
            checked(a) + checked(b) + checked(company([a, b], available_at=clock("12:09"), quarters=[]))
        )
        major = event([a], major=True, available_at=clock("12:18"))
        for ballot in major["ballots"]:
            ballot.update(intensity=0.8, at=clock("12:17"))
        items = source + checked(major)

        def flag(records, stamp="12:19"):
            return research.intraday_flag(
                settings=SETTINGS, at=clock(stamp), calendar=CAL, records=records
            )

        current = flag(items)
        self.assertTrue(current["major"])
        self.assertFalse(current["blocked"])
        self.assertEqual(current["available_at"], clock("12:18"))
        self.assertEqual(current["intensity"], 0.8)
        self.assertFalse(flag(items, "12:17")["major"])
        self.assertTrue(flag(items, "12:27")["major"])
        self.assertFalse(flag(items, "12:28")["major"])
        for unfit in (
            source + [major],
            source + checked(dict(major, is_backfill=True)),
            source + checked(major, reviewer="model"),
            source + checked(major, reviewer="self"),
            source + checked(major, reviewer="Agent3"),
            source + checked(dict(major, same_tier_conflict=True)),
            source + checked(dict(major, symbol="OTHERA")),
            source + checked(event([a], major=True)),
            source + checked(dict(major, ballots=major["ballots"][:1])),
        ):
            self.assertFalse(flag(unfit)["major"])
        stop = dict(
            kind="listing",
            symbol="UNIT",
            article_refs=[ref(a)],
            status_ref=ref(a),
            status="halted",
            by="author",
            available_at=clock("12:20"),
        )
        held = flag(items + checked(stop), "12:20")
        self.assertTrue(held["blocked"])
        self.assertFalse(held["major"])
        self.assertEqual(held["status"], "halted")

    def test_receipt_bound_signals_reject_another_company_or_an_arbitrary_comparison(self):
        from trading_system.runtime.research_evidence import register
        from trading_system.core import instant

        good = article(symbols=["UNIT"])
        outside = article(
            APPLE,
            symbols=["OTHERA"],
            published_at=clock("12:00"),
            first_seen_at=clock("12:01"),
            body_seen_at=clock("12:02"),
            first_knowable_at=clock("12:03"),
            available_at=clock("12:04"),
        )
        records = checked(good) + checked(outside)
        refs = [ref(good), ref(outside)]
        listing = dict(
            kind="listing",
            by="author",
            symbol="UNIT",
            article_refs=refs,
            status_ref=refs[1],
            status="halted",
            available_at=clock("13:19"),
        )
        metric = dict(
            kind="indicator",
            symbol="UNIT",
            article_refs=[refs[1]],
            by="author",
            category="test",
            metric="orders",
            unit="units",
            value=10,
            observed_on=DAY,
            available_at=clock("12:05"),
        )
        comp = company([good, outside])
        foreign = deepcopy(comp)
        foreign["quarters"][2]["source_ref"] = refs[1]
        for row in (
            listing,
            metric,
            foreign,
            dict(comp, status_ref=refs[1]),
            dict(comp, instrument="ADR", liquidity_ref=refs[1]),
            dict(comp, claims=[dict(field="guidance", source_ref=refs[1])]),
            event([good], surprise="above", consensus_ref=refs[1]),
        ):
            records += checked(row)
        jobs = register(records, at=clock("15:09"), start=instant(clock("04:00")))[3]
        for key in ("listing", "company", "indicator", "event"):
            self.assertFalse(jobs[key], key)
        state = run(records + checked(comp))
        self.assertEqual(self.selected(state)["status"], "active")
        self.assertFalse(state["event_ledger"])

    def test_each_event_origin_must_match_without_cross_ticker_time_or_tier_leakage(self):
        direct = article(APPLE, symbols=["UNIT"])
        outside = article(symbols=["WRONG"], published_at=clock("12:01"))
        corpus = checked(direct) + checked(outside) + checked(company([direct], quarters=[], basis={}))
        control = run(corpus + checked(event([direct])))["event_ledger"][0]
        self.assertEqual(
            (control["source_tier"], control["session_type"], control["first_day"]),
            ("media", "postmarket", TARGET),
        )
        for extra in (
            event([outside]),
            event([direct, outside]),
            event([outside, direct], transmission="misc"),
            event([outside], transmission="misc"),
            event([direct, outside], type="macro", transmission="misc"),
        ):
            self.assertFalse(run(corpus + checked(extra))["event_ledger"])
        linked = event([outside], type="macro", transmission="Higher rates increase financing costs")
        self.assertEqual(len(run(corpus + checked(linked))["event_ledger"]), 1)

    def test_reserved_signers_cannot_verify_direct_input(self):
        a, b = article(), article(APPLE)
        batch = [a, b, company([a, b]), event([a])]
        for reviewer in (
            "model",
            "self",
            "learning",
            "Agent3",
            "agent_3",
            "agent-2",
            "Coordinator",
            "reVieWeR",
            "author",
            "AUTHOR",
        ):
            receipts = [piece for row in batch for piece in checked(row, reviewer=reviewer)]
            result = run(receipts)
            self.assertEqual(result["evidence_count"], 0, reviewer)
            self.assertFalse(result["events"])
        self.assertTrue(
            run([piece for row in batch for piece in checked(row, reviewer="separate01")])["events"]
        )

    def test_malformed_votes_and_manipulated_consensus_fail_in_both_paths(self):
        from trading_system.runtime.inputs import Feed

        timing = dict(
            published_at=clock("12:01"),
            first_seen_at=clock("12:02"),
            body_seen_at=clock("12:03"),
            first_knowable_at=clock("12:04"),
            available_at=clock("12:05"),
        )
        a = article(**timing)
        b = article(
            APPLE,
            published_at=clock("11:40"),
            first_seen_at=clock("11:41"),
            body_seen_at=clock("11:42"),
            first_knowable_at=clock("11:43"),
            available_at=clock("11:44"),
            by="originAuthor",
        )
        prior = dict(
            kind="indicator",
            symbol="UNIT",
            article_refs=[ref(b)],
            by="author",
            category="test",
            metric="earnings",
            unit="USD",
            value=3,
            observed_on=DAY,
            purpose="consensus",
            available_at=clock("11:50"),
        )
        base = (
            checked(a, reviewer="otherReview")
            + checked(b)
            + checked(company([a, b], available_at=clock("12:09"), quarters=[]))
            + checked(prior)
        )
        comparison = dict(
            expected_metric="earnings",
            observed_on=DAY,
            unit="USD",
            actual="5",
            expected=3,
            indicator_ref=ref(prior),
            reviewed_at=clock("11:50"),
        )
        major = event(
            [a],
            major=True,
            available_at=clock("12:18"),
            surprise="above",
            consensus_ref=ref(b),
            comparison=comparison,
        )
        for ballot in major["ballots"]:
            ballot.update(intensity=0.91, at=clock("12:17"))

        def result(row, extra=()):
            with tempfile.TemporaryDirectory() as folder:
                journal = book.Book(Path(folder).resolve() / "fixture", "fixture")
                try:
                    feed = Feed(journal)
                    for item in base + list(extra) + checked(row):
                        feed.put(
                            dict(
                                kind="news", record=item, fixture=True, available_at=item["available_at"]
                            )
                        )
                    raw = feed.records("news", clock("12:19"))
                    flag = research.intraday_flag(
                        settings=SETTINGS, at=clock("12:19"), calendar=CAL, records=raw
                    )
                    return flag["major"], bool(run(raw)["event_ledger"])
                finally:
                    journal.close()

        self.assertEqual(result(major), (True, True))
        # Replaying a second route for the very same pre-event article cannot
        # authorize a surprise in the intraday flag or in the nightly ledger.
        copy = dict(
            a,
            article_id="syndicated",
            source_url="https://example.invalid/copy",
            body_sha256=b["body_sha256"],
        )
        reused = dict(major, article_refs=[ref(copy)])
        self.assertEqual(result(reused, checked(copy, reviewer="otherReview")), (False, False))
        for change in [
            dict(kind="model"),
            dict(independent=False),
            dict(judge="author"),
            dict(judge="separate"),
            dict(judge="OTHERREVIEW"),
            dict(judge="SYNTHETIC1"),
            dict(isolation="ISOLATED1"),
            dict(isolation="ＩＳＯＬＡＴＥＤ１"),
            dict(judge="model"),
            {},
        ]:
            bad = deepcopy(major)
            if change:
                bad["ballots"][0].update(change)
            else:
                bad["ballots"][0].pop("independent")
            self.assertEqual(result(bad), (False, False), change)
        for edit in [
            dict(surprise="below"),
            dict(consensus_ref=ref(a)),
            dict(comparison=None),
            *(
                dict(comparison=dict(comparison, **change))
                for change in (
                    dict(expected=5),
                    dict(indicator_ref=ref(a)),
                    dict(observed_on="2026-12-23"),
                    dict(reviewed_at=clock("11:45")),
                    dict(unit="CAD"),
                    dict(expected_metric="other"),
                )
            ),
        ]:
            self.assertEqual(result(dict(major, **edit)), (False, False), edit)

    def test_only_valid_major_assessment_bypasses_period_and_settings_apply(self):
        a, b = article(), article(APPLE)
        source = checked(a) + checked(b) + checked(company([a, b]))
        before = run(source, at=clock("13:12"))
        major = event([a], major=True)
        for ballot in major["ballots"]:
            ballot["intensity"] = 0.9
        at = clock("13:21")
        for invalid in (
            dict(major, ballots=[]),
            dict(major, same_tier_conflict=True),
            dict(major, is_backfill=True),
            dict(major, symbol="OTHERA"),
            event([a], major=True),
        ):
            out = run(source + checked(invalid), previous=before, at=at)
            self.assertEqual(out["assessment_at"], before["assessment_at"])
        good = run(source + checked(major), previous=before, at=at)
        self.assertEqual(good["assessment_at"], at)
        configured = dict(SETTINGS, research=dict(sigma_days=30))
        extra = run(source + checked(major), settings=configured)
        self.assertEqual(extra["policy"]["sigma_days"], 30)
        self.assertEqual(extra["events"], good["events"])
        self.assertEqual(extra["companies"], good["companies"])
