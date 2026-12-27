"""Synthetic nightly records, never fed into an application book."""
from datetime import date, timedelta
from unittest import TestCase

from trading_system.core import canonical, decode, instant
from trading_system.runtime import book, signal
from trading_system.runtime.signal_factors import pin
from trading_system.runtime.signal_training import (
    SEED,
    collect,
    eligible,
    folds,
    observed_history,
    standardize,
)
from trading_system.slots import MINUTE
from trading_system.trading_clock import calendar_rows


def evidence(factor="c2_marubozu"):
    return dict(
        factor=factor,
        work="Synthetic hypothesis",
        year=2025,
        chapter_or_page="Test 1",
        applicability="Unit test only",
        first_known_at="2025-01-03T12:00:00Z",
        verified_at="2025-01-03T13:00:00Z",
        verified_ref="test-check",
        evidence_key="proof-1",
        applicability_checked=True,
        qualitative=True,
    )


def create_calendar():
    return calendar_rows(date(2025, 1, 1), date(2026, 12, 29), available_at="2024-12-30T00:00:00Z")


def training_samples(cal, settings, freezes=None):
    """A compact 24-day training ledger, distinct from the raw-minute tests."""
    result = []
    width = settings["minutes"]
    for j, s in enumerate(cal):
        day = s["session_date"]
        start = instant(s["open_at"])
        duration = (instant(s["close_at"]) - start) // MINUTE
        card = dict(
            version="fixture/" + day,
            target=day,
            symbol="TEST",
            mu_id=0.0,
            sigma_day=100.0,
            shares=[width / duration] * (duration // width),
            regime={"trend": 0.6, "range": 0.3, "event": 0.1},
            q_sigma=0.4,
            beta_market=1.0,
            beta_sector=0.0,
            gaps=[],
        )
        for i in range((duration - 6) // width):
            t = start + (i + 1) * width * MINUTE
            raw = dict(
                c2_upper_long=(i + j) % 3 == 0,
                c2_lower_long=(i + j) % 2 == 0,
                c2_doji_body_ratio=(i + j) % 4 == 0,
                volume=10 + i + j,
                market_bps=0.1,
                ofi=None,
            )
            f = dict(
                slot=i,
                day=day,
                scope=["TEST", "MKT", "SEC", width, "D249-297/LIVE-01/1"],
                duration=duration,
                slot_end=t.isoformat(),
                available_at=t.isoformat(),
                card_digest=pin(card),
                raw=raw,
                gaps=[],
                quality=dict(restart_minute=0, cost_receipt=None),
                r_sofar_bps=0.01,
                ofi_mode="MISSING",
                cost_bps=None,
            )
            if freezes and day in freezes:
                f["transform_at"] = freezes[day]
            f["digest"] = pin(f)
            pred = dict(
                day=day,
                slot=i,
                features_digest=f["digest"],
                card_version=card["version"],
                slot_end=t.isoformat(),
                horizon_end=(t + 6 * MINUTE).isoformat(),
                issued_at=t.isoformat(),
                status="RESEARCH_DRIFT",
                mean_bps=0.0,
                cost_bps=None,
            )
            if freezes and day in freezes:
                pred["transform_at"] = freezes[day]
            pred["digest"] = pin(pred)
            result.append(
                dict(
                    day=day,
                    slot=i,
                    features=f,
                    card=card,
                    prediction=pred,
                    actual_bps=(1 if (i + j) % 3 else -1),
                    cost_bps=None,
                    matured_at=(t + 6 * MINUTE).isoformat(),
                )
            )
    return result


class Learning(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cal = create_calendar()
        cls.sessions = [r for r in cls.cal if r["open_at"]]
        cls.settings = book.selection("TEST", "MKT", "SEC", minutes=6)

    def propose(self, sources, old=None, day="2026-12-21"):
        return signal.propose(
            settings=self.settings,
            at=day + "T23:59:00-05:00",
            previous=old,
            calendar=self.cal,
            sources=sources,
        )

    def train(
        self, *, samples=(), previous=None, candidates=(), day="2026-12-21", weekly=True, observed=None
    ):
        return signal.train(
            settings=self.settings,
            at=day + "T23:59:00-05:00",
            calendar=self.cal,
            previous=previous,
            weekly=weekly,
            samples=samples,
            observed=observed,
            candidates=candidates,
            mode="fixture",
        )

    def test_sources_cutoff_dedup_limit_and_definition(self):
        bad = [
            None,
            {},
            dict(evidence(), applicability_checked=False),
            dict(evidence(), verified_at="2026-12-22T23:59:00-05:00"),
            dict(evidence(), chapter_or_page=" "),
        ]
        self.assertEqual(self.propose(bad), [])
        sources = [
            evidence(x)
            for x in (
                "c2_marubozu",
                "c2_marubozu",
                "c2_spinning_top",
                "momentum_5m_x_volume_ratio",
                "gate_lookup",
            )
        ]
        cards = self.propose(bad + sources)
        self.assertEqual(len(cards), 3)
        self.assertEqual(len({c["rule_key"] for c in cards}), 3)
        self.assertEqual(cards[0]["thresholds"]["central"], "0.90")
        model = self.train(candidates=cards)
        self.assertIn("S31_S34_WARMUP", model["candidate_decisions"][0]["reasons"])
        self.assertFalse(model["active"] or model["shadow"])
        cards[0]["formula"] = "0"
        altered = self.train(candidates=cards)
        self.assertEqual(altered["candidate_decisions"][0]["status"], "REJECTED")

    def test_cooldown_crosses_holidays_and_new_source_must_be_new(self):
        dates = [x["session_date"] for x in self.sessions if x["session_date"] <= "2026-12-21"]
        (card,) = self.propose([evidence()])
        prior = self.train(day=dates[-21])
        prior["rejections"] = [
            dict(
                session=dates[-21],
                identity=card["candidate_id"],
                rule_key=card["rule_key"],
                evidence_keys=["proof-1"],
                rejected_at=dates[-21] + "T23:59:00-05:00",
            )
        ]
        self.assertEqual(self.propose([evidence()], prior), [])
        self.assertEqual(self.propose([dict(evidence(), evidence_key="renamed")], prior), [])
        new = dict(
            evidence(),
            evidence_key="proof-2",
            first_known_at="2026-12-21T19:00:00Z",
            verified_at="2026-12-21T20:00:00Z",
        )
        self.assertEqual(len(self.propose([new], prior)), 1)
        self.assertEqual(len(self.propose([evidence()], prior, "2026-12-22")), 1)

    def test_weekly_refit_is_purged_and_persistent(self):
        dates = [
            d
            for d in self.sessions
            if d["session_date"] <= "2026-12-21" and d["session_type"] == "regular"
        ][-24:]
        rows = training_samples(dates, self.settings)
        model = self.train(samples=rows)
        self.assertTrue(model["training"]["refit"], model["training"]["exclusions"])
        self.assertEqual(set(model["regimes"]), {"trend", "range", "event"})
        self.assertEqual(model["study"]["last_day"], dates[-2]["session_date"])
        self.assertIn("NO_VALIDATED_MODEL", model["gaps"])
        self.assertIsNone(model["active"])
        self.assertFalse(model["training"]["live_day_credit"])
        self.assertEqual(model, decode(canonical(model)))
        original = pin(model)
        rows[-1]["actual_bps"] = 777
        changed = self.train(samples=rows)
        self.assertEqual(model["version"], changed["version"])
        retained = self.train(samples=rows, previous=model, weekly=False, day="2026-12-22")
        self.assertEqual(retained["version"], model["version"])
        self.assertEqual(pin(model), original)
        self.assertFalse(retained["training"]["refit"])
        self.assertNotIn("actual_bps", canonical(model).decode())
        self.assertNotIn("features", canonical(model).decode())

    def test_missing_or_unmatured_labels_do_not_become_a_day(self):
        dates = [d for d in self.sessions if d["session_date"] <= "2026-12-21"][-2:]
        rows = training_samples(dates, self.settings)
        self.assertEqual(self.train(samples=rows)["training"]["complete_sessions"], 2)
        for row in [
            dict(rows[0], matured_at="2026-12-23T00:00:00Z"),
            dict(rows[0], actual_bps=None),
            dict(rows[0], matured_at=None),
            dict(rows[0], cost_bps=False),
            dict(rows[0], slot=False),
        ]:
            model = self.train(samples=[row, *rows[1:]])
            self.assertEqual(model["training"]["complete_sessions"], 1)
            self.assertTrue(model["training"]["exclusions"])
        duplicate = self.train(samples=[rows[0], *rows])
        self.assertEqual(duplicate["training"]["complete_sessions"], 1)
        self.assertIn("DUPLICATE_OR_UNORDERED", duplicate["training"]["exclusions"])

    def test_cannot_fit_intraday_or_cross_environments(self):
        args = dict(
            settings=self.settings,
            samples=[],
            previous=None,
            weekly=True,
            candidates=[],
            calendar=self.cal,
        )
        with self.assertRaisesRegex(ValueError, "NO_INTRADAY_FIT"):
            signal.train(**args, at="2026-12-21T10:30:00-05:00")
        args["previous"] = self.train()
        with self.assertRaisesRegex(ValueError, "CROSS_ENVIRONMENT_MODEL"):
            signal.train(**args, at="2026-12-22T23:59:00-05:00", mode="local")

    def test_late_label_cannot_rewrite_an_earlier_transform(self):
        days = [
            d
            for d in self.sessions
            if d["session_date"] <= "2026-12-02" and d["session_type"] == "regular"
        ][-21:]
        key = "2026-12-02"
        rows = training_samples(days, self.settings)
        self.assertEqual((rows[-128]["day"], rows[-128]["slot"]), ("2026-12-01", 0))
        rows[-128]["matured_at"] = "2026-12-03T07:00:00Z"

        def snapshot(at):
            closed, _, samples, _ = collect(rows, self.cal, self.settings, at)
            panel, profiles = standardize(closed, samples, 6, SEED, fit=True)
            self.assertEqual(len(panel[key]), 64)
            slots = [(p["z"], p["raw"]["volume_ratio"]) for p in panel[key]]
            return slots, len(profiles["390"]["volumes"])

        before, early_count = snapshot("2026-12-02T22:00:00Z")
        after, late_count = snapshot("2026-12-03T09:00:00Z")
        self.assertEqual(before, [({}, None)] * 64)
        self.assertEqual(before, after)
        self.assertEqual((early_count, late_count), (0, 64))

        # A separate on-time observation ledger was already complete at both
        # evaluations. The delayed label cannot change the original transform.
        transformed = []
        for at in ("2026-12-02T22:00:00Z", "2026-12-03T09:00:00Z"):
            closed, _, samples, _ = collect(rows, self.cal, self.settings, at)
            raw, errors = observed_history((r["features"] for r in rows), closed, self.settings, at, SEED)
            self.assertFalse(errors)
            panel, _ = standardize(closed, samples, 6, SEED, fit=True, history=raw)
            transformed.append([(p["z"], p["raw"]["volume_ratio"]) for p in panel[key]])
        self.assertEqual(transformed[0], transformed[1])
        self.assertTrue(all(z and ratio is not None for z, ratio in transformed[0]))

        # An overnight delivery after the actual model freeze, even before
        # this session opened, cannot fill the day in that historical model.
        frozen = "2026-12-02T04:59:00Z"
        rows = training_samples(days, self.settings, freezes={key: frozen})
        rows[-128]["matured_at"] = "2026-12-02T07:00:00Z"
        self.assertEqual(snapshot("2026-12-02T22:00:00Z")[0], before)
        rows[-128]["matured_at"] = frozen
        timely, _ = snapshot("2026-12-02T22:00:00Z")
        self.assertTrue(all(z and ratio is not None for z, ratio in timely))

    def test_recovery_after_a_gap_does_not_need_predictions_to_rebuild_the_window(self):
        sessions = [
            s
            for s in self.sessions
            if s["session_type"] == "regular" and s["session_date"] >= "2025-11-03"
        ][:47]
        freezes = {
            target["session_date"]: prior["session_date"] + "T23:59:00-05:00"
            for prior, target in zip(sessions, sessions[1:])
        }
        rows = training_samples(sessions, self.settings, freezes=freezes)
        # 20 calibration days, 2 fit days and the one-day embargo. The next
        # session is entirely absent. Later days have observations only.
        accepted = rows[: 23 * 64]
        prior = self.train(
            samples=accepted,
            observed=(r["features"] for r in accepted),
            day=sessions[22]["session_date"],
        )

        def issue(index, model):
            f = rows[64 * index]["features"]
            return signal.predict(
                settings=self.settings,
                slot=0,
                at=f["available_at"],
                session=sessions[index],
                features=f,
                card=rows[64 * index]["card"],
                model=model,
            )

        self.assertEqual(issue(23, prior)["status"], "RESEARCH_FIT")
        for index in (24, 43, 44, 46):
            with self.subTest(recovery_day=index - 23):
                ledger = [*accepted, *rows[24 * 64 : index * 64]]
                model = self.train(
                    samples=accepted,
                    observed=(r["features"] for r in ledger),
                    weekly=False,
                    previous=prior,
                    day=sessions[index - 1]["session_date"],
                )
                info = model["training"]
                self.assertEqual(info["observed_slots"], len(ledger))
                self.assertEqual(info["observations"], len(accepted))
                self.assertEqual(info["complete_sessions"], 23)
                self.assertEqual(info["live_day_credit"], 0)
                self.assertEqual(info["seasonal_streak"], index - 24)
                self.assertEqual(prior["version"], model["version"])
                pred = issue(index, model)
                stats = model["seasonal"]["390"]["slots"]
                if index < 44:
                    self.assertEqual(stats, {})
                    self.assertEqual(pred["gaps"], ["FACTOR_NOT_READY"])
                    self.assertIn("R02_WARMUP", model["gaps"])
                else:
                    self.assertEqual(len(stats), 64)
                    self.assertEqual(pred["status"], "RESEARCH_FIT")
                    self.assertNotIn("R02_WARMUP", model["gaps"])
                prior = model

    def test_raw_feature_ledger_rejects_late_mixed_incomplete_and_unbound_slots(self):
        day = next(s for s in self.sessions if s["session_date"] == "2026-12-21")
        rows = training_samples([day], self.settings)
        raw = [r["features"] for r in rows]
        first = raw[0]
        late = (instant(first["slot_end"]) + timedelta(seconds=11)).isoformat()

        def changed(**fields):
            f = dict(first, **fields)
            del f["digest"]
            f["digest"] = pin(f)
            return [f, *raw[1:]]

        for tape in (
            [],
            raw[1:],
            [first, *raw],
            [dict(first, digest="bad"), *raw[1:]],
            changed(available_at=late),
            changed(card_digest="other"),
            changed(quality={"restart_minute": 2}),
            changed(actual_bps=1.0),
            changed(transform_at=first["slot_end"]),
        ):
            model = self.train(samples=rows, observed=iter(tape))
            self.assertEqual(model["training"]["observed_sessions"], 0)
            self.assertEqual(model["training"]["complete_sessions"], 0)
            self.assertIn("MISSING_OR_DIFFERENT_OBSERVATION", model["training"]["exclusions"])
        mismatch = self.train(samples=rows, observed=changed(raw=dict(first["raw"], volume=123)))
        self.assertEqual(mismatch["training"]["observed_sessions"], 1)
        self.assertEqual(mismatch["training"]["complete_sessions"], 0)

    def test_exact_walk_forward_boundaries(self):
        days = {d["session_date"]: d for d in self.sessions[:273]}
        panel = {}
        for name, row in days.items():
            t = instant(row["open_at"]) + 2 * MINUTE
            panel[name] = [dict(slot=0, end=t, ready=t + 6 * MINUTE)]
        panel[list(days)[0]][0]["ready"] = instant(days[list(days)[253]]["open_at"])
        first, second = folds(panel, days)
        self.assertEqual(len(first["train_keys"]), 251)
        self.assertEqual(first["deferred"], 1)
        self.assertEqual(first["embargoed"], 1)
        self.assertEqual(first["test_dates"], list(days)[253:263])
        self.assertEqual(second["test_dates"], list(days)[263:273])
        self.assertFalse(set(first["test_dates"]).intersection(second["test_dates"]))

        # A timely sibling may not be recovered by a later as-of rerun if
        # this complete trading day was unavailable at the original fold.
        d = next(iter(days))
        t = panel[d][0]["end"] + 2 * MINUTE
        panel[d].append(dict(slot=1, end=t, ready=t + 6 * MINUTE))
        replay = next(folds(panel, days))
        self.assertEqual(replay["train_keys"], first["train_keys"])
        self.assertEqual(replay["deferred"], 2)
        self.assertEqual(eligible(panel, [d], [], as_of=replay["fit_at"]), [])

    def test_waiting_pool_survives_reload_without_duplicate_proposals(self):
        cards = self.propose([evidence()])
        model = self.train(candidates=cards)
        saved = decode(canonical(model))
        self.assertEqual(self.propose([evidence()], saved, "2026-12-22"), [])
        next_model = self.train(previous=saved, weekly=False, day="2026-12-22")
        item = next_model["candidate_pool"]["c2_marubozu"]
        self.assertEqual(item["card"], cards[0])
        self.assertEqual(item["status"], "PENDING")
        self.assertNotIn("c2_marubozu", next_model["factors"])

    def test_malformed_prediction_invalidates_its_day(self):
        dates = [d for d in self.sessions if d["session_date"] <= "2026-12-21"][-1:]
        rows = training_samples(dates, self.settings)
        rows[0]["prediction"] = dict(issued_at=rows[0]["matured_at"], mean_bps=0)
        model = self.train(samples=rows)
        self.assertEqual(model["training"]["complete_sessions"], 0)
        self.assertIn("PREDICTION_NOT_SEALED", model["training"]["exclusions"])
