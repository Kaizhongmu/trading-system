"""Anonymous arithmetic and clock probes. These are not shadow observations."""
import copy
from datetime import date, timedelta
from math import exp, fsum, log, sin, sqrt
import unittest

from trading_system.core import canonical, decode
from trading_system.trading_clock import calendar_rows
from trading_system.runtime import daily, daily_coverage
from trading_system.runtime.book import selection
from trading_system.run_policy import overlay


def coverage_scope(settings):
    return daily_coverage.series(settings, overlay(), "RV_5MIN", "OFF")


def sample(target="2026-12-07", peers=("PD", "PE")):
    calendar = calendar_rows(
        date(2026, 1, 1), date(2026, 12, 31), available_at="2025-12-31T15:00:00-05:00"
    )
    dates = [r for r in calendar if r["open_at"] and r["session_date"] < target]
    at = (date.fromisoformat(target) - timedelta(days=1)).isoformat() + "T23:59:00-05:00"
    settings = selection("AA", "MB", "SC", peers)
    panel = {}
    for j, day in enumerate(dates[-70:]):
        panel[day["session_date"]] = data = {}
        for i, name in enumerate(("AA", "MB", "SC", *peers)):
            opening = 40 + 3 * i + sin((i + 1) * j)
            close = opening * exp(sin(j * (2 + i) + 0.25) * 0.005)
            data[name] = dict(
                open=opening,
                high=max(opening, close) + 0.2,
                low=min(opening, close) - 0.2,
                close=close,
                volume=1000 + j + i,
                source="synthetic",
                pre_bps=2.0 + i,
                pre_volume=100,
                rv_bps2=80.0 + j,
                available_at=day["close_at"],
            )
    research = dict(
        at=at,
        target=target,
        score=4.0,
        rank=2,
        start=False,
        events=[],
        review=dict(status="ready", allow_prior=True),
    )
    return dict(
        panel=panel, settings=settings, calendar=calendar, at=at, target=target, research=research
    )


def estimate(args, labels=(), previous=None):
    return daily.fit(**args, labels=list(labels), previous=previous)


def card(args, b=None, errors=None):
    return daily.prior(
        **args, baseline=estimate(args) if b is None else b, errors=errors if errors is not None else []
    )


class DailyTests(unittest.TestCase):
    def test_future_ancillary_never_changes_premarket_or_card(self):
        for family, field in (
            ("iv", "iv_bps"),
            ("rv", "rv_bps2"),
            ("pre", "pre_bps"),
            ("post", "post_bps"),
        ):
            with self.subTest(family=family):
                args = sample()
                row = args["panel"][max(args["panel"])]["AA"]
                row[family + "_at"] = "2026-12-07T00:01:00-05:00"
                before = estimate(args), card(args)
                row[field] = 1234
                row[family + "_source"] = "unavailable"
                self.assertEqual((estimate(args), card(args)), before)
                if family == "iv":
                    self.assertEqual(card(args)["iv_mode"], "OFF")

    def test_basis_and_precision(self):
        args = sample()
        before = copy.deepcopy(args)
        b = estimate(args)
        self.assertEqual(b["status"], "estimated", b)
        self.assertEqual(len(b["recent"]), 7)
        self.assertEqual(b["cohort"]["effective_sessions"], 21)
        self.assertEqual(b["budget"]["daily_free_parameters"], 0)
        self.assertEqual(b["score_weighting"]["multiplier"], 1.1)
        self.assertEqual(b["cohort"]["peers"], ["PD", "PE"])
        for key, r in b["precision"].items():
            posterior = b["parameters"][key]
            self.assertAlmostEqual(
                posterior["estimate"], r["prior"] + r["weight"] * (r["local"] - r["prior"])
            )
            self.assertAlmostEqual(
                1 / posterior["posterior_variance"], 1 / r["prior_variance"] + 1.1 / r["data_variance"]
            )
        loaded = decode(canonical(b))
        c = card(args, loaded)
        self.assertEqual(c["status"], "research", c)
        self.assertEqual(c["checkpoint"], "v1")
        self.assertEqual(c["baseline_version"], b["version"])
        self.assertEqual(c["har"]["rv_basis"], "RV_5MIN")
        self.assertEqual(c["rv_yesterday_bps2"], 149.0)
        self.assertEqual(c["sigma_yesterday"], sqrt(149.0))
        self.assertEqual(c["q_sigma"], None)
        self.assertAlmostEqual(fsum(c["regime"].values()), 1.0)
        self.assertAlmostEqual(fsum(c["shares"]), 1.0)
        self.assertEqual(len(c["shares"]), 195)
        self.assertEqual(c["market_on"], b["beta_market"] * 3.0)
        self.assertEqual(loaded, decode(canonical(b)))
        self.assertEqual(args, before)

    def test_independent_price_prior(self):
        args = sample(peers=())
        b = estimate(args)
        self.assertEqual(b["status"], "prior_only", b)
        c = card(args, b)
        self.assertIn("NO_PEERS_FIXED_PRIOR", c["gaps"])
        self.assertIsNone(b["cohort"]["moments"])
        self.assertFalse(c["published"])
        self.assertTrue(c["diagnostic"])
        self.assertGreater(c["sigma_day"], 0)

    def test_short_window_stays_empty(self):
        args = sample()
        args["panel"] = dict(list(args["panel"].items())[-21:])
        b = estimate(args)
        self.assertEqual(b["status"], "blocked")
        self.assertIsNone(card(args, b)["sigma_day"])

    def test_lag_tail_only_and_never_mid_window(self):
        args = sample()
        days = list(args["panel"])
        args["panel"][days[-1]]["AA"]["available_at"] = "2026-12-07T20:00:00-05:00"
        c = card(args)
        self.assertEqual(c["window_end"], days[-2])
        self.assertIsNone(c["sigma_yesterday"])
        self.assertIsNone(c["previous_close"])
        self.assertIn("LAGGED_DAILY", c["gaps"])
        del args["panel"][days[-4]]["PD"]
        b = estimate(args)
        self.assertEqual(b["status"], "blocked")
        self.assertIn("MISSING_DAILY_SESSION:" + days[-4], b["gaps"])

    def test_peer_only_gap_does_not_mean_the_day_card_is_lagged(self):
        for missing, lagged in (("PD", False), ("MB", True)):
            with self.subTest(missing=missing):
                args = sample()
                days = list(args["panel"])
                del args["panel"][days[-1]][missing]
                record = card(args)
                self.assertIn("LAGGED_DAILY", record["gaps"])
                self.assertEqual(record["day_slot"]["status"] == "lagged", lagged)
                self.assertEqual(record["day_slot"]["through"], days[-2 if lagged else -1])
                self.assertEqual(record["implied_close"] is None, lagged)
                self.assertEqual(record["day_slot"]["p_up"] is None, lagged)

    def test_unknown_future_cannot_change_forecast(self):
        args = sample()
        b = estimate(args)
        original = card(args, b)
        args["panel"][args["target"]] = {"AA": dict(open=-100, close=-1, rv_bps2=1e5)}
        args["panel"]["2026-12-10"] = {}
        args["research"]["events"].append(dict(available_at="2026-12-10T23:59:00-05:00"))
        self.assertEqual(original, card(args, b))
        future = dict(day="2026-12-07", symbol="AA")
        self.assertEqual(estimate(args, [future]), b)
        args["research"]["at"] = "2026-12-07T13:30:00-05:00"
        self.assertIsNone(card(args, b)["sigma_day"])

    def test_identity_and_temporal_boundaries(self):
        args = sample()
        b = estimate(args)
        tampered = copy.deepcopy(b)
        tampered["beta_market"] = True
        self.assertIn("BASELINE_VERSION", card(args, tampered)["gaps"])
        earlier = dict(args, at="2026-12-04T23:59:00-05:00")
        self.assertIn("BASELINE_SCOPE", card(earlier, b)["gaps"])
        closed = dict(args, at="2026-12-07T09:30:00-05:00")
        self.assertIn("PREOPEN_REQUIRED", card(closed, b)["gaps"])
        shifted = dict(args, settings=dict(args["settings"], sector="X"))
        self.assertIn("BASELINE_SCOPE", card(shifted, b)["gaps"])
        args["calendar"] = [d for d in args["calendar"] if d["session_date"] != "2026-12-02"]
        self.assertIn("SESSION_SEQUENCE", card(args, b)["gaps"])

    def test_realized_or_range_never_straddles_window(self):
        args = sample()
        dates = list(args["panel"])
        del args["panel"][dates[-10]]["AA"]["rv_bps2"]
        c = card(args)
        self.assertEqual(c["rv_basis"], "RANGE_PROXY")
        self.assertNotIn("rv_1_bps2", c["har"]["levels"])
        row = args["panel"][dates[-1]]["AA"]
        rv = (10000 * log(row["high"] / row["low"])) ** 2 / (4 * log(2))
        self.assertAlmostEqual(rv, c["har"]["levels"]["range_1_bps2"])
        row["adjustment"] = "raw"
        self.assertIn("MIXED_PRICE_BASIS", estimate(args)["gaps"])

    def test_early_close_profile_and_option_limits(self):
        args = sample("2026-12-24")
        for width in (1, 2, 3, 6):
            args["settings"]["minutes"] = width
            c = card(args)
            self.assertEqual(len(c["shares"]), 210 // width)
            self.assertAlmostEqual(fsum(c["shares"]), 1.0)
            self.assertGreater(c["shares"][0], c["shares"][len(c["shares"]) // 2])
            self.assertEqual(c["shares"][0], c["shares"][-1])
        args["settings"]["daily"] = dict(cohort_days=30)
        self.assertEqual(estimate(args)["budget"]["effective_sessions"], 10)
        for value in (True, 22, 72):
            args["settings"]["daily"]["cohort_days"] = value
            self.assertIn("COHORT_DAYS", estimate(args)["gaps"])

    def test_research_gate_and_endogeneity_hold(self):
        args = sample()
        args["research"].update(score=5.0)
        m = dict(company_counts=[20] * 60, correlation=0.4, fdr_q=0.20)
        args["research"]["score_monitor"] = dict(available_at=args["at"], residual=m, error=m)
        b = estimate(args)
        self.assertEqual(b["score_weighting"]["multiplier"], 1.1)
        del args["research"]["score_monitor"]
        self.assertEqual(estimate(args, previous=b)["score_weighting"]["endogeneity"], "held")
        args["research"]["provisional"] = True
        self.assertEqual(estimate(args)["score_weighting"]["multiplier"], 1.0)
        args["research"]["start"] = True
        self.assertIn("START_EXCLUDED", card(args, b)["gaps"])
        args["research"]["start"] = False
        args["research"]["review"]["status"] = "blocked"
        self.assertIn("AGENT3_BLOCKED", card(args, b)["gaps"])

    def test_v2_uses_only_target_premarket_and_v1_stays_frozen(self):
        args = sample()
        b = estimate(args)
        c = card(args, b)
        args["at"] = "2026-12-07T08:30:00-05:00"
        args["panel"][args["target"]] = {
            name: dict(source="synthetic", available_at=args["at"], pre_bps=-40.0, pre_volume=120)
            for name in ("AA", "MB", "SC")
        }
        revised = card(args, b)
        self.assertEqual(revised["checkpoint"], "v2")
        self.assertEqual(revised["market_on"], -40.0 * b["beta_market"])
        self.assertEqual(c["pre_day"], "2026-12-04")
        self.assertEqual(c["pre"]["AA"]["pre_bps"], 2.0)
        self.assertNotEqual(c["version"], revised["version"])
        args["panel"][args["target"]]["MB"]["available_at"] = "2026-12-07T08:30:01-05:00"
        self.assertIn("NO_MARKET_PRE", card(args, b)["gaps"])

    def test_volume_and_rank_only_do_not_change_means(self):
        # A complete regular-session S12 window. A separate test covers early closes.
        args = sample("2026-11-06")
        b = estimate(args)
        old = card(args, b)
        args["panel"][old["pre_day"]]["AA"]["volume"] *= 7
        args["research"]["rank"] = 19
        new = card(args, b)
        self.assertEqual(old["mu_id"], new["mu_id"])
        self.assertEqual(old["mu_on"], new["mu_on"])
        self.assertGreater(new["sigma_day"], old["sigma_day"])
        self.assertNotEqual(new["panel_version"], old["panel_version"])

    def test_calibration_seed_aci_and_coverage_nesting(self):
        args = sample()
        b = estimate(args)
        d = list(range(120))
        c = card(args, b, d[:-1])
        self.assertIsNone(c["bands"]["id"])
        c = card(args, b, {"on": d, "id": d, "close": d})
        self.assertEqual(c["calibration"]["id"]["updates"], 0)
        for target in ("on", "id", "close"):
            bands = c["bands"][target]
            self.assertLess(bands["90"][0], bands["80"][0])
            self.assertGreater(bands["90"][1], bands["80"][1])
            self.assertAlmostEqual(bands["90"][1] - c["mu_" + target], 108 * 1.1)
        self.assertGreater(c["price_bands"]["close"]["90"][1], c["implied_close"])
        extra = dict(
            day=c["pre_day"], available_at=args["at"], hits={"80": False, "90": False}, error=400.0
        )
        f = card(args, b, d + [extra])
        self.assertEqual(f["calibration"]["id"]["updates"], 1)
        self.assertLess(f["calibration"]["id"]["rates"]["90"], 0.1)
        bad = dict(extra, day=args["target"])
        self.assertEqual(card(args, b, d + [bad])["bands"]["id"], c["bands"]["id"])


def event(eid, day, *, direction=1.0, kind="product", intensity=1.0, parent=None):
    return dict(
        event_id=eid,
        parent_event_id=parent or eid,
        first_day=day,
        symbols=["AA"],
        available_at=day + "T12:00:00+00:00",
        type=kind,
        direction=direction,
        intensity=intensity,
        credibility=1.0,
        surprise="no_baseline",
    )


def label(e, session, k, on, intra):
    return dict(
        event=e,
        symbol="AA",
        day=session["session_date"],
        k=k,
        on_bps=on,
        id_bps=intra,
        volume_ratio=1.0,
        gap=False,
        available_at=session["close_at"],
    )


def independent(args, n, *, joint=False, one_parent=False):
    sessions = [s for s in args["calendar"] if s["open_at"] and s["session_date"] < args["target"]]
    labels = []
    for i in range(n):
        day = sessions[i * 11]
        d = day["session_date"]
        a = event("A" + str(i), d, intensity=0.5 + (i % 2) * 0.5, parent="shared" if one_parent else None)
        b = event("B" + str(i), d, kind="guidance", direction=-1.0)
        x, y = a["intensity"], -1.0 if joint else 0.0
        one = label(a, day, 0, 9 * x + 2 * y, 5 * x - 3 * y)
        labels.append(one)
        if joint:
            labels.append(dict(one, event=b))
    return labels


class Responses(unittest.TestCase):
    def setUp(self):
        self.args = sample()
        self.args["calendar"] = calendar_rows(
            date(2025, 1, 1), date(2026, 12, 31), available_at="2024-12-31T15:00:00-05:00"
        )
        self.group = "product|positive|no_baseline|unspecified|unspecified"

    def test_no_shape_before_10_and_15_and_no_spurious_support(self):
        for n, reason in ((9, "SHORT_EVENT_LIBRARY"), (14, "NO_IDENTIFIED_CURVE")):
            labels = independent(self.args, n)
            r = estimate(self.args, labels + labels)["responses"]
            self.assertEqual(r["mature_sessions"], n)
            self.assertIn(reason, r["gaps"])
            self.assertIsNone(r["curves"][self.group]["h_on"][0])
        r = estimate(self.args, independent(self.args, 15, one_parent=True))["responses"]
        self.assertIn("NO_IDENTIFIED_CURVE", r["gaps"])
        self.assertEqual(r["curves"][self.group]["group_events"], 1)

    def test_attribution_conflict_preserves_labels_but_cannot_unlock_curve(self):
        labels = independent(self.args, 15)
        evidence = labels[0]["event"]
        self.assertIsNotNone(estimate(self.args, labels)["responses"]["curves"][self.group]["h_on"][0])
        self.args["research"]["event_ledger"] = [
            dict(evidence, exclusions=["direct_transmission_conflict"])
        ]
        curves = estimate(self.args, labels)["responses"]
        self.assertEqual(curves["exclusions"]["DISPUTED_EVENT_LINK"], 1)
        self.assertEqual(curves["mature_sessions"], 14)
        self.assertIsNone(curves["curves"][self.group]["h_on"][0])
        self.assertEqual(labels, independent(self.args, 15))

    def test_joint_response_with_disputed_guidance_never_reassigns_the_return(self):
        labels = independent(self.args, 16, joint=True)
        self.args["research"]["event_ledger"] = [
            dict(labels[1]["event"], exclusions=["direct_transmission_conflict"])
        ]
        result = estimate(self.args, labels)["responses"]
        self.assertEqual(result["exclusions"]["DISPUTED_OVERLAP"], 2)
        self.assertEqual(result["mature_sessions"], 15)
        self.assertEqual(result["observations"], 30)
        for side, raw in (("h_on", 9.0), ("h_id", 5.0)):
            point = result["curves"][self.group][side][0]
            self.assertEqual(point["eligible_events"], 15)
            self.assertAlmostEqual(point["raw_bps"], raw)
        self.assertEqual(result, estimate(self.args, labels[::-1])["responses"])
        self.args["research"]["event_ledger"] = [
            dict(r["event"], exclusions=["same_tier_conflict"]) for r in labels[1::2]
        ]
        held = estimate(self.args, labels)["responses"]
        self.assertEqual(held["mature_sessions"], 0)
        self.assertEqual(held["observations"], 0)
        self.assertIn("SHORT_EVENT_LIBRARY", held["gaps"])
        self.assertFalse(held["curves"])
        self.assertEqual(labels, independent(self.args, 16, joint=True))

    def test_disputed_window_without_a_label_blocks_only_affected_security_and_period(self):
        labels = independent(self.args, 16)
        day = labels[0]["day"]
        issue = event("other", day, kind="guidance", direction=-1.0)
        published = day + "T11:30:00-05:00"
        item = dict(
            issue,
            first_published_at=published,
            available_at=published,
            exclusions=["origin_clock_conflict"],
        )
        ledger = self.args["research"]["event_ledger"] = [item]
        result = estimate(self.args, labels)["responses"]
        self.assertEqual(result["exclusions"]["DISPUTED_OVERLAP"], 1)
        self.assertEqual(result["curves"][self.group]["h_on"][0]["eligible_events"], 16)
        self.assertEqual(result["curves"][self.group]["h_id"][0]["eligible_events"], 15)
        other = labels[1]["day"]
        item.update(attributions=[dict(issue, first_day=other, available_at=other + "T12:00:00+00:00")])
        affected = estimate(self.args, labels)["responses"]
        self.assertEqual(affected["exclusions"]["DISPUTED_OVERLAP"], 3)
        self.assertEqual(affected["curves"][self.group]["h_on"][0]["eligible_events"], 15)
        self.assertIsNone(affected["curves"][self.group]["h_id"][0])
        for harmless in (
            dict(item, symbols=["PD"]),
            dict(item, available_at="2026-12-09T12:00:00+00:00"),
        ):
            ledger[:] = [harmless]
            untouched = estimate(self.args, labels)["responses"]
            self.assertEqual(untouched["observations"], 32)
            self.assertNotIn("DISPUTED_OVERLAP", untouched["exclusions"])

    def test_disputed_event_covers_unlabeled_intervening_trading_days_through_ten(self):
        dates = [s for s in self.args["calendar"] if s["open_at"]]
        selected = [0, 1, 3, 4, 5, 6, 9, 10, 11, 12]
        labels = [label(event(str(i), dates[i]["session_date"]), dates[i], 0, 1.0, 2.0) for i in selected]
        self.args["research"]["event_ledger"] = [
            dict(event("other", dates[0]["session_date"]), exclusions=["superseded"])
        ]
        result = estimate(self.args, labels)["responses"]
        self.assertEqual(result["mature_sessions"], 2)
        self.assertEqual(result["observations"], 4)
        self.assertEqual(result["exclusions"]["DISPUTED_OVERLAP"], 16)

    def test_joint_shape_and_shared_scale(self):
        for n in (15, 29, 30):
            rows = independent(self.args, n, joint=True)
            r = estimate(self.args, rows)["responses"]
            self.assertEqual(r["joint_observations"], 2 * n)
            self.assertEqual(r["observations"], 2 * n)
            c = r["curves"][self.group]
            self.assertAlmostEqual(c["h_on"][0]["raw_bps"], 9.0)
            self.assertAlmostEqual(c["h_id"][0]["raw_bps"], 5.0)
            self.assertAlmostEqual(c["h_on"][0]["increment_bps"], 9.0 * n / (n + 30))
            self.assertIsNone(c["h_id"][1])
            self.assertEqual(c["instrument_events"], n)
            self.assertEqual(c["mode"], "FITTED" if n >= 30 else "POOLED")
            self.assertAlmostEqual(c["scale"], 1.0)
            self.assertEqual(r, estimate(self.args, rows[::-1])["responses"])

    def test_rebased_overlap_and_source_conflict(self):
        rows = independent(self.args, 16, joint=True)
        a, b = rows[:2]
        a.update(source="same", beta="A")
        b.update(source="same", beta="B", on_bps=-999.0)
        r = estimate(self.args, rows)["responses"]
        self.assertEqual(r["rebased_observations"], 1)
        self.assertAlmostEqual(r["curves"][self.group]["h_on"][0]["raw_bps"], 9.0)
        b["source"] = "different"
        r = estimate(self.args, rows)["responses"]
        self.assertEqual(r["exclusions"]["OVERLAP_RETURN_CONFLICT"], 2)
        self.assertEqual(r["curves"][self.group]["h_id"][0]["eligible_events"], 15)

    def test_singular_overlaps_are_unidentified(self):
        rows = independent(self.args, 15, joint=True)
        for row in rows:
            row["event"]["intensity"] = 1.0
        r = estimate(self.args, rows)["responses"]
        self.assertIn("NO_IDENTIFIED_CURVE", r["gaps"])
        self.assertIsNone(r["curves"][self.group]["h_on"][0])

    def test_means_apply_one_increment_one_scale_one_benchmark(self):
        b = estimate(self.args, independent(self.args, 30))
        e = event("new", self.args["target"])
        e.update(available_at=self.args["at"])
        self.args["research"]["events"] = [e, e]
        c = card(self.args, b)
        self.assertAlmostEqual(c["events"]["on"], 9 * 0.5)
        self.assertAlmostEqual(c["events"]["id"], 5 * 0.5)
        self.assertEqual(len(c["events"]["impacts"]), 1)
        on = (
            b["parameters"]["alpha_on_bps"]["estimate"]
            + c["market_on"]
            + b["beta_sector"] * 4.0
            + 9 * 0.5
            + c["market_on"]
        ) / 2
        intra = (
            b["parameters"]["alpha_id_bps"]["estimate"]
            - 0.15 * on
            + 5 * 0.5
            + c["weak"]["id"]
            + c["market_id"]
        ) / 2
        self.assertAlmostEqual(c["mu_on"], on)
        self.assertAlmostEqual(c["mu_id"], intra)
        self.assertFalse("labels" in b or "labels" in c)
        self.assertNotIn("parent_event_id", str(b["responses"]))

    def test_cold_requires_evidence_counts_sessions_and_preserves_children(self):
        b = estimate(self.args)
        e = event("one", "2026-12-04")
        claim = dict(e, type="guidance", event_id="two")
        self.args["research"]["events"] = [e, claim]
        c = card(self.args, b)
        self.assertEqual(len(c["events"]["impacts"]), 2)
        self.assertIn("NO_COLD_AMPLITUDE", c["gaps"])
        self.assertIsNone(c["events"]["impacts"][0]["on"])
        self.args["research"]["event_priors"] = {
            self.group: dict(
                on_bps=12.0,
                id_bps=5.0,
                source_ref="synthetic",
                approved=True,
                available_at=self.args["at"],
            )
        }
        c = card(self.args, b)
        self.assertEqual(c["events"]["impacts"][0]["k"], 1)
        self.assertAlmostEqual(c["events"]["on"], 12.0 * 2 ** (-1 / 0.9))
        e["first_day"] = "2026-12-02"
        self.assertEqual(card(self.args, b)["events"]["impacts"][0]["mode"], "DECAY_EXPIRED")

    def test_event_dominance_and_cap(self):
        b = estimate(self.args)
        c = card(self.args, b)
        self.args["research"]["upcoming"] = [
            dict(symbol="AA", type=k, scheduled_day=self.args["target"], major=True)
            for k in ("earnings", "macro", "expiry")
        ]
        high = card(self.args, b)
        self.assertEqual(high["regime"]["event"], 0.8)
        self.assertAlmostEqual(high["sigma_day"], c["sigma_day"] * 2.5)
        self.assertEqual(high["mu_on"], c["mu_on"])
        self.assertEqual(high["mu_id"], c["mu_id"])

    def test_sigma_rank_requires_real_complete_history(self):
        days = [
            d for d in self.args["calendar"] if d["open_at"] and d["session_date"] < self.args["target"]
        ][-252:]
        errors = dict(
            sigma=[
                dict(day=r["session_date"], sigma_day=1.0, available_at=r["open_at"], rv_basis="RV_5MIN")
                for r in days
            ]
        )
        c = card(self.args, errors=errors)
        self.assertEqual(c["q_sigma"], 1.0)
        self.assertEqual(c["regime_basis"], "full")
        self.assertIsNone(c["price_proxy_quantile"])
        errors["sigma"][10]["rv_basis"] = "RANGE_PROXY"
        self.assertIsNone(card(self.args, errors=errors)["q_sigma"])
        del errors["sigma"][10]
        self.assertIsNone(card(self.args, errors=errors)["q_sigma"])


class DailyHandoff(unittest.TestCase):
    def test_actual_research_projection_and_tamper(self):
        from trading_system.runtime.research import analyze

        args = sample()
        del args["research"]
        args["research"] = analyze(**args, records=[], previous=None)
        b = estimate(args)
        self.assertEqual(b["status"], "estimated", b.get("gaps"))
        one = card(args, b)
        self.assertIn("AGENT3_INCOMPLETE", one["gaps"])
        self.assertIsNotNone(one["sigma_day"])
        args["research"]["rank"] = 1
        self.assertIn("AGENT3_VERSION", card(args, b)["gaps"])

    def test_frozen_and_reestimated_next_week_keep_asof_data(self):
        initial = sample()
        original = estimate(initial)
        fixed = decode(canonical(original))
        args = sample("2026-12-14")
        row = card(args, fixed)
        self.assertEqual(row["baseline_version"], original["version"])
        self.assertEqual(row["window_end"], "2026-12-11")
        self.assertEqual(fixed, original)
        changed = estimate(args, previous=fixed)
        self.assertEqual(changed["previous_version"], original["version"])
        self.assertNotEqual(changed["version"], original["version"])
        self.assertTrue(changed["review"]["changes"]["alpha_on_bps"]["window_changed"])
        self.assertNotEqual(card(args, changed)["version"], row["version"])
        self.assertEqual(card(args, decode(canonical(fixed))), row)

    def test_separate_premarket_receipt_clock(self):
        args = sample()
        bar = args["panel"]["2026-12-04"]["MB"]
        bar.update(pre_at="2026-12-04T08:29:00-05:00", pre_source="a-different-receipt")
        c = card(args)
        self.assertEqual(c["pre"]["MB"]["available_at"], bar["pre_at"])
        self.assertEqual(c["pre"]["MB"]["source"], bar["pre_source"])
        bar.update(pre_at="2026-12-07T08:30:00-05:00")
        self.assertIn("NO_MARKET_PRE", card(args)["gaps"])

    def test_weak_signals_and_pead_require_eight_observations(self):
        args = sample()
        b = estimate(args)
        x = dict(
            source_ref="source", available_at=args["at"], signal_bps=5.0, expected_bps=1.0, confidence=0.6
        )
        pead = dict(x, eps_error=8.0, prior_eps_errors=[-1.0, 1.0] * 4)
        args["research"]["observations"] = [
            dict(
                symbol="AA",
                inferences=[dict(direction=-0.6, confidence=0.5)],
                weak=dict(short_interest=x, analyst=x, pead=pead),
            )
        ]
        c = card(args, b)
        weak = c["weak"]["components"]
        self.assertLess(weak["inference"], 0)
        self.assertAlmostEqual(weak["pead"], c["weak"]["gain"] * 4 * 0.6)
        self.assertEqual(weak["analyst"], weak["short_interest"])
        pead["prior_eps_errors"].pop()
        self.assertNotIn("pead", card(args, b)["weak"]["components"])

    def test_review_of_matched_outcomes_and_missing_days(self):
        from trading_system.runtime.metrics import compare

        points = [(15.0, 0.0, 10.0, dict(market=(14.0, 10.0))) for _ in range(60)]
        result = compare(points, ["market", "zero"])
        result["conformal"] = {"90": dict(n=60, coverage=0.79, width=21.0)}
        rpt = dict(
            mode="fixture",
            as_of="2026-12-23T19:00:00-05:00",
            overnight=result,
            intraday=result,
            close=result,
            days=[dict(day="2026-12-23", gaps=["LAGGED_DAILY"])],
        )
        review = daily.review(report=rpt)
        self.assertEqual(review["shadow"]["authorized_sessions"], 0)
        self.assertFalse(review["shadow"]["promotion"])
        self.assertIsNone(review["targets"]["close"]["coverage_warning"])
        self.assertEqual(review["targets"]["close"]["conformal"]["90"]["coverage"], 0.79)
        self.assertFalse(any(t["reason"] == "T16_COVERAGE" for t in review["tasks"]))
        self.assertIsNone(review["targets"]["intraday"]["comparisons"]["zero"]["ahead"])
        self.assertFalse(review["targets"]["intraday"]["comparisons"]["market"]["ahead"])
        self.assertEqual(review["gap_counts"]["LAGGED_DAILY"], 1)
        result["paired"]["market"]["n"] -= 1
        with self.assertRaisesRegex(ValueError, "REVIEW_PAIR"):
            daily.review(report=rpt)

    def test_shares_shrinkage_and_risk_budget(self):
        args = sample()
        d = list(args["panel"])[-1]
        quote = args["panel"][d]["AA"]
        quote["rv_buckets_bps2"] = [quote["rv_bps2"]] + [0.0] * 12
        b = estimate(args)
        c = card(args, b)
        self.assertEqual(c["profile_method"], "rv_shrinkage")
        self.assertEqual(b["profiles"]["390"]["sessions"], [d])
        self.assertEqual(b["profiles"]["210"]["sessions"], [])
        self.assertGreater(c["shares"][0], c["shares"][-1])
        self.assertAlmostEqual(fsum(x * x for x in c["sigma_slots"]), c["sigma_day"] ** 2)
        quote["rv_buckets_bps2"][1] = 30.0
        self.assertIn("RV_BUCKETS", estimate(args)["gaps"])

    def test_joint_multiplier_is_relative_to_unshrunk_shape(self):
        args = sample()
        args["calendar"] = calendar_rows(
            date(2025, 1, 1), date(2026, 12, 31), available_at="2024-12-31T15:00:00-05:00"
        )
        for local, other, expected in ((5.0, 1.0, 1.3), (1.0, 5.0, 0.7)):
            labels = independent(args, 30)
            expanded = []
            for r in labels:
                event_data = dict(r["event"], symbols=["PD", "AA"])
                for factor, name in ((local, "AA"), (other, "PD")):
                    expanded.append(
                        dict(
                            r,
                            event=event_data,
                            symbol=name,
                            on_bps=r["on_bps"] * factor,
                            id_bps=r["id_bps"] * factor,
                        )
                    )
            b = estimate(args, expanded)
            (shape,) = b["responses"]["curves"].values()
            self.assertEqual(shape["group_events"], 30)
            self.assertAlmostEqual(shape["raw_scale"], local / 3.0)
            self.assertEqual(shape["scale"], expected)

    def test_blocked_baseline_propagates_source_gaps(self):
        args = sample()
        args["panel"].clear()
        b = estimate(args)
        c = card(args, b)
        self.assertTrue(set(b["gaps"]) < set(c["gaps"]))
        self.assertIn("BASELINE_BLOCKED", c["gaps"])

    def test_future_fields_are_hidden_from_risk_and_fingerprint(self):
        args = sample()
        row = args["panel"]["2026-12-04"]["AA"]
        row.update(pre_at="2026-12-07T07:40:00-05:00", iv_at="2026-12-07T07:41:00-05:00", iv_bps=100)
        one = card(args)
        row.update(pre_bps=10000.0, pre_volume=10000000.0, iv_bps=400.0)
        self.assertEqual(one, card(args))

    def test_aci_must_wait_for_real_feedback_then_watch_rolling_coverage(self):
        args = sample()
        b = estimate(args)
        dates = [d for d in args["calendar"] if d["open_at"] and d["session_date"] < args["target"]]
        feedback = [
            dict(
                day=r["session_date"],
                available_at=r["close_at"],
                error=13.0,
                hits={"80": False, "90": False},
                coverage_scope=coverage_scope(args["settings"]),
                coverage_ready=True,
            )
            for r in dates[-60:]
        ]
        self.assertIn("EARLY_ACI_FEEDBACK", card(args, b, feedback)["gaps"])
        base = list(range(120))
        self.assertNotIn("T16_COVERAGE_ID", card(args, b, base + feedback[:-1])["gaps"])
        c = card(args, b, base + feedback)
        self.assertIn("T16_COVERAGE_ID", c["gaps"])
        self.assertEqual(c["calibration"]["id"]["coverage"]["90"], 0.0)
        feedback[-1]["available_at"] = dates[-1]["open_at"]
        self.assertIn("IMMATURE_ERROR", card(args, b, base + feedback)["gaps"])

    def test_t16_uses_trading_days_without_changing_aci_history(self):
        args = sample()
        args["calendar"] = calendar_rows(
            date(2025, 1, 1), date(2026, 12, 31), available_at="2024-12-31T15:00:00-05:00"
        )
        dates = [d for d in args["calendar"] if d["open_at"] and d["session_date"] < args["target"]]
        dates = dates[-310:]
        b = estimate(args)
        versions, bands, rates = set(), [], []
        for start, mature, alert in ((120, 0, None), (189, 59, None), (190, 60, True), (250, 60, True)):
            with self.subTest(first_miss=start):
                history = [
                    dict(
                        day=d["session_date"],
                        available_at=d["close_at"],
                        error=i % 20,
                        hits={"80": False, "90": False} if start <= i < start + 60 else None,
                        coverage_scope=coverage_scope(args["settings"]),
                        coverage_ready=True,
                    )
                    for i, d in enumerate(dates)
                ]
                c = card(args, b, {"id": history})
                report = c["calibration"]["id"]
                self.assertEqual(report["observations"], 310)
                self.assertEqual(report["updates"], 60)
                self.assertEqual(report["coverage_sessions"], 120)
                self.assertEqual(report["coverage_start"], dates[190]["session_date"])
                self.assertEqual(report["coverage_end"], dates[-1]["session_date"])
                self.assertEqual(report["mature_sessions"], mature)
                self.assertEqual(report["coverage"]["90"], 0.0 if mature else None)
                self.assertIs(report["warning"], alert)
                self.assertEqual("T16_COVERAGE_ID" in c["gaps"], alert is True)
                versions.add(report["version"])
                bands.append(c["bands"]["id"])
                rates.append(report["rates"])
        self.assertEqual(len(versions), 4)
        self.assertTrue(all(band == bands[0] for band in bands))
        self.assertTrue(all(rate == rates[0] for rate in rates))

    def test_t16_sparse_labels_and_strict_coverage_boundary(self):
        args = sample()
        b = estimate(args)
        dates = [d for d in args["calendar"] if d["open_at"] and d["session_date"] < args["target"]]
        # Only alternate trading days have labels. The first one is just outside.
        rows = [
            dict(
                day=d["session_date"],
                available_at=d["close_at"],
                error=10.0,
                hits={"80": False, "90": False},
                coverage_scope=coverage_scope(args["settings"]),
                coverage_ready=True,
            )
            for d in dates[-121::2]
        ]
        seed = list(range(120))
        stale = card(args, b, seed + rows[:-1])["calibration"]["id"]
        self.assertEqual(stale["mature_sessions"], 59)
        self.assertIsNone(stale["warning"])
        future = dict(rows[-1], available_at=args["target"] + "T09:30:00-05:00")
        self.assertEqual(stale, card(args, b, seed + rows[:-1] + [future])["calibration"]["id"])
        for r in rows[1:49]:
            r["hits"]["90"] = True
        for key in ("on", "id", "close"):
            report = card(args, b, {key: seed + rows})["calibration"][key]
            self.assertEqual(report["updates"], 61)
            self.assertEqual(report["mature_sessions"], 60)
            self.assertEqual(report["coverage"]["90"], 0.8)
            self.assertIs(report["warning"], False)
        rows[48]["hits"]["90"] = False
        self.assertIn("T16_COVERAGE_ID", card(args, b, seed + rows)["gaps"])

    def test_quarantined_backfill_is_never_an_event_exposure(self):
        args = sample()
        e = dict(event("held", args["target"]), is_backfill=True, available_at=args["at"])
        args["research"]["events"] = [e]
        self.assertIn("EVENT_NOT_ADMITTED", card(args)["gaps"])

    def test_membership_and_document_identity_are_not_vote_counts(self):
        args = sample()
        args["research"]["companies"] = [
            dict(symbol=name, status="active", category="group") for name in ("AA", "PD", "PE")
        ]
        b = estimate(args)
        self.assertEqual(b["category"], "group")
        peer = args["research"]["companies"][1]
        peer["category"] = "other"
        self.assertIn("MIXED_COHORT", estimate(args)["gaps"])
        peer.update(category="group", status="halted")
        self.assertIn("INACTIVE_MEMBER", estimate(args)["gaps"])
        peer.update(status="active", start=True)
        self.assertIn("START_IN_COHORT", estimate(args)["gaps"])
        peer["start"] = False
        args["research"]["companies"][0]["category"] = "changed"
        self.assertIn("BASELINE_CATEGORY", card(args, b)["gaps"])
        args["research"]["companies"][0]["category"] = "group"
        labels = independent(args, 15)
        labels[-1]["event"]["document_ref"] = labels[-2]["event"]["document_ref"] = "shared"
        (shape,) = estimate(args, labels)["responses"]["curves"].values()
        self.assertEqual(shape["group_events"], 14)
        self.assertIsNone(shape["h_id"][0])


class DailyCoverageReview(unittest.TestCase):
    """Dated synthetic intervals and receipts, isolated from any live journals."""

    def setUp(self):
        from tempfile import TemporaryDirectory
        from trading_system.runtime.book import Book

        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.book = Book(tmp.name, "fixture")
        self.addCleanup(self.book.close)
        self.settings = selection("AA", "MB", "SC")
        sessions = calendar_rows(
            date(2025, 12, 1), date(2026, 11, 27), available_at="2025-11-30T12:00:00-05:00"
        )
        self.days = [s for s in sessions if s["open_at"]][-200:]
        self.last = self.days[-1]["session_date"]
        self.at = self.last + "T18:00:00-05:00"

    def record(self, session, hits, *, settings=None, warm=False, ready=None, fields=None):
        from trading_system.runtime.clock import et

        day = session["session_date"]
        issued = et(day, "09:00").isoformat()
        settings = settings or self.settings
        bands = {
            key: {"80": [-0.5, 0.5], "90": [-1.0, 1.0]} if value is not None else None
            for key, value in hits.items()
        }
        card_data = dict(
            version=day,
            baseline_version="test",
            status="research",
            target=day,
            **coverage_scope(settings),
            at=et(day, "08:30").isoformat(),
            window_end=session["previous_session"],
            mu_close=0.0,
            mu_id=0.0,
            mu_on=0.0,
            sigma_on=1.0,
            sigma_day=1.0,
            sigma_yesterday=1.0,
            market_id=0.0,
            market_on=0.0,
            bands=bands,
        )
        card_data.update(fields or {})
        row = dict(
            day=day,
            symbol="AA",
            settings=settings,
            at=issued,
            issued=True,
            minute_scheduled=False,
            gaps=[],
            revision="v1",
            card=card_data,
            frozen=None,
            checkpoint=dict(model="test", matured_errors=0),
        )

        def activate():
            self.book.send("daily", day, row)
            self.book.send("task", self.book.job, dict(initialization=warm))

        self.book.once("activate/" + day, issued, activate)
        label = dict(
            available_at=ready or session["close_at"],
            observed_at=session["close_at"],
            basis="adjusted",
            **{key: 0.0 if hit else 2.0 for key, hit in hits.items()},
        )
        self.book.once(
            "label/" + day, label["available_at"], lambda: self.book.label("daily", day, label)
        )

    def test_review_window_not_period_totals_and_no_compressed_missing_days(self):
        from trading_system.runtime.metrics import report

        for i, s in enumerate(self.days):
            self.record(s, dict(on=i < 169, id=80 <= i < 176, close=False if i < 139 else None))
        full = report(self.book, self.days[0]["session_date"], self.last, self.at)
        one = report(self.book, self.last, self.last, self.at)
        self.assertEqual(full["part1_coverage"], one["part1_coverage"])
        self.assertEqual(one["intraday"]["conformal"]["90"]["n"], 1)
        self.assertEqual(full["intraday"]["conformal"]["90"]["coverage"], 0.48)
        self.assertGreater(full["overnight"]["conformal"]["90"]["coverage"], 0.8)
        self.assertEqual(full["close"]["conformal"]["90"]["n"], 139)
        for source in (one, full):
            review = daily.review(report=source)
            monitors = review["targets"]
            self.assertIs(monitors["intraday"]["coverage_warning"], False)
            self.assertEqual(monitors["intraday"]["T16"]["coverage_pct"], 80.0)
            self.assertIs(monitors["overnight"]["coverage_warning"], True)
            self.assertEqual(monitors["close"]["T16"]["mature_sessions"], 59)
            self.assertIsNone(monitors["close"]["coverage_warning"])
            alerts = [r["scope"] for r in review["tasks"] if r["reason"] == "T16_COVERAGE"]
            self.assertEqual(alerts, ["overnight"])
        full["intraday"]["T16"]["would_alert"] = True
        with self.assertRaisesRegex(ValueError, "REVIEW_T16_MISMATCH"):
            daily.review(report=full)
        one["part1_coverage"]["days"].pop(4)
        with self.assertRaisesRegex(ValueError, "REVIEW_COVERAGE_VERSION"):
            daily.review(report=one)

    def test_last_closed_session_locks_selection_and_trial(self):
        from trading_system.runtime.metrics import report

        alternate = dict(self.settings, safety={"T16_gap_pp": 20})
        for i, s in enumerate(self.days[-120:]):
            settings = self.settings if i < 60 else alternate
            self.record(s, dict(on=i >= 78, id=i >= 75, close=i >= 79), settings=settings)
        self.book.select(self.last + "T12:00:00-05:00", **self.settings)
        early = report(self.book, self.last, self.last, self.last + "T12:59:59-05:00")
        self.assertEqual(early["part1_coverage"]["last"], "2026-11-25")
        self.assertEqual(early["intraday"]["T16"]["mature_sessions"], 59)
        latest = report(self.book, self.last, self.last, self.at)
        self.assertEqual(latest["part1_coverage"]["last"], self.last)
        self.assertEqual(latest["part1_coverage"]["selection_source"], "activation")
        self.assertEqual(latest["part1_coverage"]["days"][0]["gap"], "OTHER_SELECTION")
        self.assertEqual(latest["intraday"]["T16"]["gap_pp"], 20)
        self.assertEqual(latest["intraday"]["T16"]["mature_sessions"], 60)
        self.assertEqual(latest["intraday"]["T16"]["coverage_pct"], 75)
        targets = daily.review(report=latest)["targets"]
        self.assertFalse(targets["intraday"]["coverage_warning"])
        self.assertIs(targets["overnight"]["coverage_warning"], False)
        self.assertIs(targets["close"]["coverage_warning"], True)

    def test_warmup_is_excluded_missing_and_delayed_labels_occupy_their_sessions(self):
        from trading_system.runtime.metrics import report

        for i, s in enumerate(self.days[-121:]):
            if i != 80:
                self.record(
                    s,
                    dict(on=False, id=False, close=False),
                    warm=i < 60,
                    ready=self.at if i == 120 else None,
                )
        first = self.days[-121]["session_date"]
        initial = report(self.book, first, self.last, self.last + "T17:00:00-05:00")
        self.assertEqual(initial["counts"]["sessions"], 61)
        self.assertEqual(initial["counts"]["settled"], 59)
        self.assertEqual(initial["part1_coverage"]["days"][20]["gap"], "NO_ACTIVATION")
        self.assertEqual(initial["intraday"]["T16"]["sessions"], 61)
        self.assertEqual(initial["intraday"]["T16"]["mature_sessions"], 59)
        self.assertIsNone(initial["intraday"]["T16"]["would_alert"])
        final = report(self.book, first, self.last, self.at)
        self.assertTrue(final["intraday"]["T16"]["would_alert"])
        self.assertEqual(final["intraday"]["conformal"]["90"]["n"], 60)
        self.assertEqual(final["live_shadow_days"], 0)
        self.assertEqual(daily.review(report=final)["shadow"]["authorized_sessions"], 0)

    def test_last_day_without_activation_uses_frozen_v1_and_keeps_gap(self):
        from trading_system.runtime.metrics import report

        first = self.days[-61]["session_date"]
        for s in self.days[-61:-1]:
            self.record(s, dict(on=False, id=False, close=False))
        at = "2026-11-26T23:59:00-05:00"
        cp = dict(target=self.last, revision="v1", settings=self.settings)
        self.book.once("v1", at, lambda: self.book.send("checkpoint", "v1", cp))
        self.book.select(self.last + "T08:00:00-05:00", **dict(self.settings, minutes=3))
        frozen = report(self.book, first, self.last, self.at)
        self.assertEqual(frozen["part1_coverage"]["selection_source"], "v1")
        self.assertEqual(frozen["part1_coverage"]["days"][-1]["gap"], "NO_ACTIVATION")
        self.assertEqual(frozen["intraday"]["T16"]["mature_sessions"], 60)
        self.assertTrue(frozen["intraday"]["T16"]["would_alert"])

    def _scope_check(self, expected, at=None):
        from trading_system.core import instant
        from trading_system.runtime import guard, metrics
        from trading_system.runtime.daily_data import pin
        from trading_system.runtime.engine import Engine

        at = at or self.at
        engine = Engine(self.book, self.days[0]["session_date"], self.last)
        hist = engine._errors(self.settings, at)
        target = engine.dates[self.last]["next_session"]
        result = metrics.report(self.book, self.last, self.last, at)
        review = daily.review(report=result)
        alerts = {}

        def assess():
            alerts.update(guard.assess(self.book, self.settings, engine.dates, at, self.last))

        self.book.once("guard/" + at, at, assess)
        guarded = alerts["PART1"]
        would_alert = True if expected >= 60 else None
        self.assertEqual(guarded["T16"]["mature_sessions"], expected)
        self.assertIs(guarded["T16"]["would_alert"], would_alert)
        self.assertEqual("T16_COVERAGE" in guarded["alerts"], bool(would_alert))
        self.assertEqual(bool(guard.outstanding(self.book, at, "AA", "PART1")), bool(would_alert))
        self.assertEqual(guarded["coverage_scope"], result["part1_coverage"]["scope"])
        for key, name in (("on", "overnight"), ("id", "intraday"), ("close", "close")):
            _, model = daily._interval(
                hist[key], 0.0, instant(at), target, overlay(), "OFF", "RV_5MIN", engine.dates, key
            )
            monitor = result[name]["T16"]
            self.assertEqual(model["scope_ref"], pin(guarded["coverage_scope"]))
            self.assertEqual(monitor["scope_ref"], model["scope_ref"])
            self.assertEqual(monitor["mature_sessions"], expected)
            self.assertEqual(model["mature_sessions"], expected)
            self.assertIs(model["warning"], would_alert)
            self.assertIs(monitor["would_alert"], would_alert)
            self.assertEqual(review["targets"][name]["T16"], monitor)
        return model, result

    def _scope_days(self, changed=None, *, warm=0, late=None):
        for i, session in enumerate(self.days):
            hit = None if i < 140 else False
            self.record(
                session,
                dict(on=hit, id=hit, close=hit),
                warm=i < warm,
                fields=changed if i == 140 else None,
                ready=late if i == 199 else None,
            )

    def test_t16_matches_card_report_and_hold_even_with_a_late_label(self):
        self._scope_days(late=self.at)
        self._scope_check(59, self.last + "T17:59:59-05:00")
        self._scope_check(60)

    def test_t16_one_proxy_day_does_not_trip_the_hold(self):
        self._scope_days({"rv_basis": "RANGE_PROXY"})
        _, result = self._scope_check(59)
        day = result["part1_coverage"]["days"][-60]
        self.assertEqual(day["gap"], "OTHER_INTERVAL_SCOPE")
        self.assertIsNone(day["hits"]["id"])
        self.assertEqual(result["intraday"]["T16"]["sessions"], 120)

    def test_t16_one_iv_change_does_not_trip_the_hold(self):
        self._scope_days({"iv_mode": "ON"})
        self._scope_check(59)

    def test_t16_overlay_same_version_different_content_does_not_trip_the_hold(self):
        self._scope_days({"overlay_ref": "1" * 64})
        self._scope_check(59)

    def test_t16_missing_policy_does_not_trip_the_hold(self):
        self._scope_days({"overlay_version": None})
        self._scope_check(59)

    def test_t16_wrong_instrument_does_not_trip_the_hold(self):
        self._scope_days({"symbol": "ZZ"})
        self._scope_check(59)

    def test_t16_warm_feedback_updates_aci_but_does_not_trip_the_hold(self):
        self._scope_days(warm=141)
        model, result = self._scope_check(59)
        self.assertEqual(model["observations"], 200)
        self.assertEqual(model["updates"], 60)
        self.assertEqual(result["intraday"]["T16"]["sessions"], 59)
