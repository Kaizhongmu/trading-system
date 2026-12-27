"""Anonymous D292 original inputs, independent reviewer and live-clock handoff."""
from copy import deepcopy
from datetime import timedelta
from math import fsum, log, sqrt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system import slot_momentum
from trading_system.core import decode, instant
from trading_system.factor_delivery import SampleGap, observed_factor
from trading_system.runtime import approved_view, approved_settlement
from trading_system.runtime.book import Book
from trading_system.runtime.outcomes import bind

if __package__:
    from .test_closed_candles import exercise_model, opened, evidence, sf
else:
    from test_closed_candles import exercise_model, opened, evidence, sf


PROFILE = "closed-bars/2"
FACTORS = ("momentum_5m", "momentum_15m", "momentum_30m", "c6_body_ratio")
DAY = sf.DAY


def reviewed_inputs(model, panels, index, *, omit=None):
    """Independent original prices, clock and variance integration, no production transforms."""
    _, sig, ev = sf.original(index, "current")
    r = sf.daily("current")[1]
    prior = r["prior"]
    calendar = r["session"]["calendar_version"]
    times = []
    end = instant(sig.slot_end)
    start = instant(r["session"]["open_at"])
    for bucket in prior["variance_shares"]:
        a, b = map(instant, (bucket["bucket_start"], bucket["bucket_end"]))
        n = int((b - a).total_seconds() / 60)
        times.extend((a + timedelta(minutes=i), bucket["share"] / n) for i in range(n))
    rows = [decode(o["raw"].encode()) for o in ev["delivery"]["minutes"]["equity"]]
    delivery = {}
    for n in (5, 15, 30):
        key = f"momentum_{n}m"
        left = end - timedelta(minutes=n)
        mass = fsum(w for t, w in times if left <= t < end) / fsum(w for t, w in times)
        sigma = prior["sigma_day_bps"] * sqrt(mass)
        price = rows[0]["open"] if start == left else rows[-n - 1]["close"]
        original = 10000 * (log(rows[-1]["close"]) - log(price))
        reference = bind([PROFILE, key, bind(prior), calendar, start.isoformat(), end.isoformat(), sigma])
        delivery[key] = (original / sigma, reference)
    packet = evidence(model, panels, index, supplied=delivery)
    if omit:
        packet[2]["approved_refs"].remove(delivery[omit][1])
    return packet


class MomentumScale(TestCase):
    def test_half_day_crosses_bucket_and_ignores_future_mass_location(self):
        start = sf.et(DAY, "09:30")
        # These values are deliberately not a uniform half-day profile.
        def buckets(weights):
            return [
                dict(
                    bucket_start=(start + timedelta(minutes=i * 30)).isoformat(),
                    bucket_end=(start + timedelta(minutes=(i + 1) * 30)).isoformat(),
                    share=w,
                )
                for i, w in enumerate(weights)
            ]

        prior = dict(
            variance_shares=buckets([0.30, 0.15, 0.10, 0.10, 0.10, 0.10, 0.15]),
            cutoff_at=sf.et(DAY, "08:30").isoformat(),
            sigma_day_bps=120,
            prior_card_id="one",
            instrument_id="AA",
        )

        def at(t, calendar="A"):
            return slot_momentum.scales(prior, sf.et(DAY, t).isoformat(), FACTORS, calendar)

        cross = at("10:02")
        for n in (5, 15, 30):
            self.assertAlmostEqual(cross[n]["sigma_bps"], 120 * sqrt((n - 2) * 0.01 + 2 * 0.005))
        self.assertNotEqual(cross[5]["reference_ref"], at("10:02", "B")[5]["reference_ref"])
        prior.update(variance_shares=buckets([0.30, 0.15, 0.15, 0.10, 0.10, 0.10, 0.10]))
        self.assertEqual(cross[5]["sigma_bps"], at("10:02")[5]["sigma_bps"])
        self.assertNotEqual(cross[5]["reference_ref"], at("10:02")[5]["reference_ref"])
        self.assertEqual(at("09:34"), {})
        self.assertEqual(set(at("09:46")), {5, 15})
        self.assertEqual(set(at("12:54")), {5, 15, 30})
        for bad in ("09:29", "10:01", "13:02"):
            with self.assertRaisesRegex(ValueError, "R02_MOMENTUM_CLOCK"):
                at(bad)
        prior.update(variance_shares=buckets([0, 0.45, 0.15, 0.10, 0.10, 0.10, 0.10]))
        with self.assertRaisesRegex(ValueError, "R02_MOMENTUM_SCALE"):
            at("10:00")
        for n in (5, 15, 30):
            with self.assertRaisesRegex(SampleGap, f"R02_MOMENTUM_{n}M_WARMUP"):
                observed_factor(dict(slot_end="unused", post_reset_minutes=n - 1), f"momentum_{n}m")


class DeliveredMomentum(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.b = Book(self.root / "fixture", "fixture")
        self.addCleanup(lambda: self.b.close())

    def test_exact_window_is_saved_read_scored_and_not_replaced_on_restart(self):
        model, panels = exercise_model(FACTORS, PROFILE, indices=(13, 14, 17))
        s = opened(self.b, model)
        locked = s.activate()
        self.assertTrue(locked["slot_ready"], locked.get("gaps"))
        sf.propose(s, 13, precomputed=evidence(model, panels, 13, ready=False), verify=False)
        denied = s.slot(13)
        self.assertEqual(denied["forecast"]["reason_codes"], ["R02_MOMENTUM_30M_WARMUP"])
        self.assertFalse((s.delivery / "13.json").exists())
        for i in (14, 17):
            sf.propose(s, i, precomputed=reviewed_inputs(model, panels, i))
            item = s.slot(i)
            self.assertEqual(item["forecast"]["kind"], "PREDICTION", item["forecast"])
            self.assertEqual(item["forecast"]["prior_card_id"], locked["prior"]["prior_card_id"])
            self.assertEqual({c["factor_id"] for c in item["forecast"]["contributions"]}, set(FACTORS))
        self.b.close()
        self.b = Book(self.root / "fixture", "fixture")
        s.reopen(self.b)
        view = approved_view.project(
            self.b, sf.et(DAY, "10:06:09").isoformat(), symbol="AA", day=DAY, slot=14
        )
        self.assertEqual(view["status"], "mature")
        rec = view["issue"]
        self.assertEqual([z["minutes"] for z in rec["momentum"]], [5, 15, 30])
        self.assertEqual(view["uses"], 2)
        self.assertAlmostEqual(view["label"]["actual_bps"], 10000 * log(105.4 / 104.8))
        self.assertAlmostEqual(
            view["label"]["error_bps"], view["label"]["actual_bps"] - rec["forecast"]["r_hat_bps"]
        )
        part = next(a for a in rec["features"]["factors"] if a["factor_id"] == "momentum_30m")
        self.assertAlmostEqual(
            part["value"]["raw"] * rec["momentum"][-1]["sigma_bps"], 10000 * log(104.8 / 100)
        )
        tampered = deepcopy(self.b.read("approved_forecast", DAY + "/14"))
        ref = rec["momentum"][0]["reference_ref"]
        self.assertIn(ref, tampered["proof"]["approved_refs"])
        tampered["proof"]["approved_refs"].remove(ref)
        with self.assertRaises(ValueError):
            approved_settlement.checked(locked, tampered)
        self.assertEqual(self.b.verify()["pending"], 0)

    def test_signing_rejects_missing_independent_scale(self):
        model, panels = exercise_model(FACTORS, PROFILE, indices=(14,))
        s = opened(self.b, model)
        self.assertTrue(s.activate()["slot_ready"])
        sf.propose(s, 14, precomputed=reviewed_inputs(model, panels, 14, omit="momentum_5m"))
        issue = s.slot(14)["forecast"]
        self.assertEqual(issue["kind"], "NO_PREDICTION")
        self.assertIn("R02_MOMENTUM_5M_REFERENCE", issue["reason_codes"])

    def test_older_review_never_adopts_momentum(self):
        model, _ = exercise_model(("momentum_5m",), "closed-candles/1", indices=())
        self.assertIn("R02_UNSUPPORTED", opened(self.b, model).activate()["gaps"])
