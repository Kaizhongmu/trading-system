"""Admission, scheduler, payout and expiry at the original application boundary."""
from datetime import timedelta
from math import log, erfc, sqrt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system.core import canonical, validate
from trading_system.runtime import approved_view as view, approved_settlement as scoring
from trading_system.runtime.book import Book
from trading_system.runtime.engine import Engine

if __package__:
    from .approved_slot_fixture import Sample, DAY, SETTINGS, et
else:
    from approved_slot_fixture import Sample, DAY, SETTINGS, et


class ShadowTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.b = Book(self.home / "fixture", "fixture")
        self.addCleanup(lambda: self.b.close())

    def start(self, **changes):
        s = Sample(self.b, **changes)
        day = s.activate()
        self.assertTrue(day["slot_ready"], day["gaps"])
        return s

    def query(self, when, slot=None):
        params = dict(symbol=["AA"], day=[DAY])
        if slot is not None:
            params["slot"] = [str(slot)]
        return view.historical(self.home, params, "fixture", lambda: et(DAY, when))

    def test_final_market_read_counts_against_ten_seconds(self):
        from trading_system.runtime import approved_source

        self.deadline(approved_source, "market_from_feed")

    def test_final_envelope_counts_against_ten_seconds(self):
        from trading_system.runtime import approved_shadow

        self.deadline(approved_shadow, "_message")

    def deadline(self, obj, method):
        from unittest.mock import patch
        from trading_system.core import instant

        s = self.start()
        for i in (0, 1):
            s.deliver(i)
            original = getattr(obj, method)
            now = s.jobs["slot", str(i)].when + timedelta(milliseconds=1999 if i else 0)
            s.e.clock = lambda: now

            def delayed(*args, **kwargs):
                nonlocal now
                result = original(*args, **kwargs)
                now += timedelta(milliseconds=2)
                return result

            with patch.object(obj, method, side_effect=delayed):
                r = s.slot(i)
            if i:
                self.assertEqual(r["forecast"]["reason_codes"], ["LATE_COMPUTE"])
                self.assertNotIn("proof", r)
                self.assertNotIn("market_control", r)
                self.assertNotIn("features", r)
                self.assertFalse(scoring.checked(self.b.read("approved_day", DAY), r))
            else:
                self.assertEqual(r["forecast"]["kind"], "PREDICTION")
                expected = 8002
                self.assertAlmostEqual(r["forecast"]["latency_ms"], expected)
                self.assertLessEqual(instant(r["forecast"]["issued_at"]), now)
        self.b.verify()

    def test_halted_peer_prevents_activation_of_prior_and_model(self):
        if __package__:
            from .test_research_runtime import article, checked, ref
        else:
            from test_research_runtime import article, checked, ref
        s = Sample(self.b)
        doc = article(
            symbols=["BB"],
            domains=["g"],
            **{
                key: et(DAY, "08:0" + str(i)).isoformat()
                for i, key in enumerate(
                    ("published_at", "first_seen_at", "body_seen_at", "first_knowable_at", "available_at")
                )
            }
        )
        event = dict(
            kind="listing",
            symbol="BB",
            article_refs=[ref(doc)],
            status_ref=ref(doc),
            by="author",
            status="halted",
            available_at=et(DAY, "08:59").isoformat(),
        )
        for item in checked(doc) + checked(event):
            s.e.feed.put(dict(kind="news", fixture=True, available_at=item["available_at"], record=item))
        original = s.activate()
        self.assertFalse(original["issued"])
        self.assertFalse(original["slot_ready"])
        self.assertEqual(original["gaps"], ["INACTIVE_MEMBER"])
        normal = self.b.read("daily", DAY)
        self.assertIn("INACTIVE_MEMBER", normal["gaps"])
        self.assertEqual(normal["inactive_peers"], ["BB"])
        s.deliver(0)
        self.assertEqual(s.slot(0)["forecast"]["reason_codes"], ["INACTIVE_MEMBER"])

    def test_part2_hold_preserves_independently_available_day(self):
        from trading_system.runtime import guard

        s = Sample(self.b, event="current")
        at = et(DAY, "08:59").isoformat()
        self.b.once("existing-hold", at, lambda: guard.trip(self.b, at, "PART2", "AA", ["SLOT_DEADLINE"]))
        original = s.activate()
        self.assertTrue(original["issued"])
        self.assertFalse(original["slot_ready"])
        self.assertEqual(original["gaps"], ["HOLD_PART2"])
        self.assertEqual(self.query("09:01")["daily"]["prior"], original["prior"])
        self.assertIn("daily", view.current(self.b, et(DAY, "09:01").isoformat(), enabled=True))
        s.deliver(0)
        self.assertEqual(s.slot(0)["forecast"]["reason_codes"], ["HOLD_PART2"])
        self.assertTrue(guard.outstanding(self.b, et(DAY, "09:35").isoformat(), "AA", "PART2"))

    def test_no_halt_flag_required_for_an_approved_index_label(self):
        from copy import deepcopy
        from trading_system.core import digest, decode
        from approved_slot_fixture import original

        s = self.start()
        s.deliver(0)
        issued = s.slot(0)
        self.assertEqual(issued["forecast"]["kind"], "PREDICTION")
        model, signal, values = original(3, False)
        values = deepcopy(values)
        for role in ("market", "sector"):
            for item in values["delivery"]["minutes"][role][2:]:
                bar = decode(item["raw"].encode())
                bar["halt_status"] = "not_applicable"
                raw = canonical(bar)
                item.update(raw=raw.decode(), sha256=digest(raw))
        s.deliver(3, review=False, source=(model, signal, values))
        self.assertEqual(self.query("09:38", 0)["settlement_gaps"], ["WAITING_FOR_SETTLEMENT"])
        self.assertIn("NO_SLOT_REVIEW", s.slot(3)["forecast"]["reason_codes"])
        outcome = self.query("09:38:08", 0)
        self.assertEqual(outcome["status"], "mature")
        self.assertEqual(outcome["issue"]["forecast"], issued["forecast"])
        for role, actual in (
            ("equity", 58.651194524),
            ("market", -23.557136925),
            ("sector", 11.757790890),
        ):
            self.assertAlmostEqual(outcome["label"]["realized"][role], actual)
        self.assertEqual(self.b.verify()["labels"], 1)

    def test_due_gap_is_not_pending_or_a_label(self):
        s = self.start()
        s.deliver(0)
        s.slot(0)
        self.assertEqual(self.query("09:37:59", 0)["status"], "pending")
        missed = self.query("09:38", 0)
        self.assertIsNone(missed["label"])
        self.assertEqual(missed["status"], "missing")
        self.assertEqual(missed["settlement_gaps"], ["SHADOW_LABEL_GAP"])
        s.deliver(3)
        self.assertEqual(self.query("09:38", 0)["settlement_gaps"], ["WAITING_FOR_SETTLEMENT"])
        s.slot(3)
        self.assertEqual(self.query("09:38:08", 0)["status"], "mature")
        self.assertEqual(self.query("09:38:08", 0)["settlement_gaps"], [])
        self.assertEqual(self.query("09:38", 0)["status"], "unsettled")
        self.assertEqual(self.query("15:59")["status"], "pending")
        self.assertEqual(self.query("16:00")["settlement_gaps"], ["SHADOW_LABEL_GAP"])
        self.assertEqual(self.b.verify()["labels"], 1)

    def test_restart_different_code_can_report_stop_but_keeps_prior_history(self):
        s = self.start()
        s.deliver(0)
        first = s.slot(0)
        s.reopen(self.b)
        s.e.shadow.code = "b" * 64
        s.deliver(1)
        stopped = s.slot(1)
        self.assertEqual(stopped["forecast"]["reason_codes"], ["SHADOW_CODE_CHANGED"])
        self.assertEqual(stopped["envelope"]["versions"]["code"], "b" * 64)
        self.assertEqual(self.query("09:36", 1)["status"], "stopped")
        self.assertEqual(self.query("09:36", 0)["issue"]["forecast"], first["forecast"])
        self.assertEqual(self.query("09:36")["uses"], 1)
        with self.assertRaises(ValueError):
            scoring.checked(self.b.read("approved_day", DAY), dict(first, code="b" * 64))

    def test_regular_scheduler_delivery_label_gap_and_next(self):
        s = self.start()
        at = et(DAY, "09:32:08")
        s.deliver(0)
        s.e.shadow.prime(s.e, at - timedelta(seconds=5))
        self.assertIsNotNone(s.e.shadow.prepared)
        self.assertIsNone(self.b.read("approved_forecast", DAY + "/0"))
        rec = s.slot(0)
        f = rec["forecast"]
        self.assertEqual(f["kind"], "PREDICTION", f)
        self.assertEqual(f["prior_card_id"], self.b.read("approved_day", DAY)["prior"]["prior_card_id"])
        self.assertEqual(f["cost"]["outcome"], "UNKNOWN")
        self.assertEqual(f["cost"]["direction"], "NONE")
        self.assertEqual(f["ofi_mode"], "MISSING")
        self.assertAlmostEqual(
            f["r_hat_bps"], f["drift_bps"] + sum(v["contribution_bps"] for v in f["contributions"])
        )
        self.assertAlmostEqual(f["p_up"], erfc(-f["r_hat_bps"] / sqrt(2) / f["sigma_6min_bps"]) / 2)
        self.assertEqual(rec["envelope"]["status"], "READY")
        self.assertTrue(rec["envelope"]["is_shadow"])
        self.assertFalse(rec["envelope"]["is_backfill"])
        self.assertEqual(
            rec["envelope"]["versions"]["model"], self.b.read("approved_day", DAY)["model_version"]
        )
        self.assertEqual(
            rec["envelope"]["depends_on"],
            [self.b.read("approved_day", DAY)["prior_envelope"]["message_id"]],
        )
        self.assertEqual(self.query("09:32:08", 0)["status"], "pending")
        self.assertEqual(view.current(self.b, at.isoformat(), enabled=True)["live"]["forecast"], f)
        self.assertNotIn("live", view.current(self.b, at.isoformat(), enabled=False))
        self.assertNotIn("live", view.current(self.b, et(DAY, "09:34").isoformat(), enabled=True))
        s.deliver(1, review=False)
        withheld = s.slot(1)
        self.assertEqual(withheld["forecast"]["reason_codes"], ["NO_SLOT_REVIEW"])
        self.assertNotIn("r_hat_bps", withheld["forecast"])
        self.assertEqual(self.query("09:34:08", 1)["status"], "stopped")
        self.b.close()
        self.b = Book(self.home / "fixture", "fixture")
        s.reopen(self.b)
        self.assertEqual(s.slot(0), rec)
        self.assertEqual(s.slot(1), withheld)
        for i in (2, 3):
            s.deliver(i)
            self.assertEqual(s.slot(i)["forecast"]["kind"], "PREDICTION")
        self.assertIsNone(self.query("09:38:07", 0)["label"])
        reported = self.query("09:38:08", 0)
        label = reported["label"]
        self.assertEqual(reported["issue"]["forecast"], f)
        self.assertEqual(label["forecast_id"], f["forecast_id"])
        self.assertAlmostEqual(label["actual_bps"], 10000 * log(102.60 / 102))
        self.assertAlmostEqual(label["error_bps"], 10000 * log(102.60 / 102) - f["r_hat_bps"])
        self.assertAlmostEqual(label["realized"]["market"], 10000 * log(101.76 / 102))
        base = reported["daily"]["weekly"]["baseline"]["beta_market"]["estimate"]
        first = reported["issue"]["market_control"]
        self.assertEqual(first["first_kind"], "open")
        self.assertAlmostEqual(first["mean_bps"], base * 10000 * log(102 / 100))
        self.assertAlmostEqual(
            label["controls"]["market"]["error_bps"], 10000 * log(102.6 / 102) - first["mean_bps"]
        )
        self.assertEqual(first["sigma_bps"], f["sigma_6min_bps"])
        self.assertEqual(first["at"], f["issued_at"])
        third = self.query("09:38:08", 2)["issue"]["market_control"]
        self.assertEqual(third["first_kind"], "close")
        self.assertAlmostEqual(third["mean_bps"], base * 10000 * log(101.84 / 101.92))
        self.assertEqual(self.query("09:32:09", 0)["issue"]["market_control"], first)
        from trading_system.runtime.approved_shadow import _message

        day = self.b.read("approved_day", DAY)
        older = rec.copy()
        del older["market_control"]
        older["envelope"] = _message(day, older, code=day["code"])
        self.assertNotIn(
            "market", scoring.minute_label(s.e.feed, day, older, label["available_at"])["controls"]
        )
        changed = dict(rec, market_control=dict(first, stop_price=101.76))
        changed["envelope"] = _message(day, changed, code=day["code"])
        with self.assertRaisesRegex(ValueError, "SHADOW_MARKET_CHANGED"):
            scoring.checked(day, changed)
        self.assertAlmostEqual(label["realized"]["sector"], 10000 * log(102.12 / 102))
        self.assertEqual(self.query("09:38:09")["uses"], 3)
        self.assertEqual(self.b.verify()["labels"], 1)
        self.assertNotIn("daily", view.current(self.b, et(DAY, "16:00").isoformat(), enabled=True))
        self.assertEqual(self.query("16:03", 0)["label"], label)
        for extra in (dict(symbol=["BB"]), dict(run=[""]), dict(slot=["-1"]), dict(slot=["00"])):
            params = dict(dict(day=[DAY], symbol=["AA"], slot=["0"]), **extra)
            with self.assertRaises(ValueError):
                view.historical(self.home, params, "fixture", lambda: et(DAY, "16:03"))
        for change in (
            dict(symbol="BB"),
            dict(slot=1),
            dict(production=True),
            dict(day_credit=False),
            dict(forecast=dict(f, r_hat_bps=1)),
        ):
            with self.assertRaises(ValueError):
                scoring.checked(self.b.read("approved_day", DAY), dict(rec, **change))

    def test_independent_refusal_does_not_authorize_replay_or_a_later_revision(self):
        s = self.start()
        s.deliver(0, witness=dict(reviewer="part2"))
        s.deliver(1, witness=dict(verified_at=et(DAY, "09:34:10").isoformat()))
        s.deliver(2, witness=dict(receipt="0" * 64))
        s.deliver(3, prices=False)
        for i, code in enumerate(
            (
                "SHADOW_SLOT_REVIEW",
                "SHADOW_RECEIPT_CLOCK",
                "INVALID_OR_INCOMPLETE_SNAPSHOT",
                "SHADOW_MINUTE_GAP",
            )
        ):
            with self.subTest(i=i):
                rec = s.slot(i)
                validate("predictions.forecast", rec["forecast"])
                self.assertEqual(rec["forecast"]["kind"], "NO_PREDICTION")
                self.assertIn(code, rec["forecast"]["reason_codes"])
                self.assertFalse(rec["day_credit"])
                self.assertFalse(self.b.has("result/final"))
        self.assertEqual(self.b.verify()["labels"], 0)
        self.assertEqual(self.query("09:39")["uses"], 0)
        self.assertEqual(self.query("09:39", 0)["status"], "stopped")

    def test_changed_bytes_after_preparation_and_stale_conditions(self):
        s = self.start()
        s.deliver(0)
        s.e.shadow.prime(s.e, et(DAY, "09:32:01"))
        self.assertIsNotNone(s.e.shadow.prepared)
        p = s.delivery / "0.json"
        p.write_bytes(p.read_bytes() + b" ")
        self.assertIn("INPUT_PIN", s.slot(0)["forecast"]["reason_codes"])
        s.deliver(1)
        row = s.slot(1)
        now = row["at"]
        self.assertIn("live", view.current(self.b, now, enabled=True))
        path = s.verifier / "1.json"
        path.write_bytes(path.read_bytes() + b" ")
        self.assertNotIn("live", view.current(self.b, now, enabled=True))
        self.assertEqual(self.query("09:36", 1)["issue"]["forecast"], row["forecast"])
        s.deliver(2)
        s.e.clock = lambda: et(DAY, "09:36:11")
        self.assertIsNone(s.slot(2))
        self.assertTrue(self.b.has(s.jobs["slot", "2"].key))
        self.assertIsNone(s.slot(2))

    def test_missing_model_leaves_real_m2_card_and_stops_m3(self):
        s = Sample(self.b)
        (s.delivery / "model.json").write_bytes(canonical({}))
        row = s.activate()
        self.assertTrue(row["issued"])
        self.assertFalse(row["slot_ready"])
        self.assertEqual(self.query("09:30")["daily"]["prior"], row["prior"])
        self.assertEqual(s.slot(0)["forecast"]["reason_codes"], ["INPUT_PIN"])
        self.assertEqual(self.b.verify()["labels"], 0)

    def test_scope_and_environment_not_interchangeable(self):
        s = Sample(self.b, alter=dict(fixture=False))
        self.assertEqual(s.activate()["gaps"], ["MIXED_DATA"])
        self.assertFalse(self.query("09:02")["daily"]["issued"])
        self.assertEqual(s.slot(0)["forecast"]["reason_codes"], ["MIXED_DATA"])
        replay = Book(self.home / "replay", "replay")
        try:
            with self.assertRaisesRegex(ValueError, "SHADOW_MODE"):
                Engine(replay, DAY, DAY, shadow=s.e.shadow)
        finally:
            replay.close()

    def test_missing_external_profile_has_specific_recovery(self):
        self.b.select(et(DAY, "08:00").isoformat(), **SETTINGS)
        from trading_system.runtime.approved_shadow import Session

        e = Engine(self.b, DAY, DAY, shadow=Session(self.home))
        jobs = e.tasks(DAY, SETTINGS)
        for name in ("activate", "slot"):
            e.execute(next(t for t in jobs if t.name == name))
        self.assertEqual(self.query("09:33")["daily"]["gaps"], ["CONFIG_MISSING"])
        self.assertEqual(self.query("09:33", 0)["issue"]["forecast"]["reason_codes"], ["CONFIG_MISSING"])
