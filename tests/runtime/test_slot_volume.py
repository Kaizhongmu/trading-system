"""D290. Approved original quantities reach issuance, display and follow-up."""
from copy import deepcopy
from datetime import timedelta
from math import fsum
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system import slot_volume
from trading_system.core import decode, instant
from trading_system.observations import volume_ratio
from trading_system.runtime import approved_view
from trading_system.runtime.book import Book
from trading_system.runtime.outcomes import bind

if __package__:
    from .test_closed_candles import exercise_model, opened, evidence, sf
else:
    from test_closed_candles import exercise_model, opened, evidence, sf

NAME = "volume_ratio"
METHOD = "same-slot-volume/1"
DAY = sf.DAY
VOLUMES = {
    0: [10] * 19 + [0],
    1: [9] * 19 + [None],
    2: [0] * 20,
    3: [20] * 20,
    15: [50] * 20,
    18: [30] * 20,
}


def build(volumes=VOLUMES, *, change=None, edit_panel=None):
    model, panels = exercise_model((NAME,), profile=None, indices=volumes.keys())
    saved = sf.daily("current")[1]
    review = model["factor_review"]
    dates = [
        row["session_date"]
        for row in saved["clock"]["sessions"]
        if row["session_date"] < DAY and row["session_type"] == "regular"
    ]
    profile = dict(basis=METHOD, days=sorted(dates)[-20:], slots={str(k): v for k, v in volumes.items()})
    # Independent complete warm-up, then 252 each using their own preceding 20 days.
    for offset, group in panels.items():
        for bucket in range(13):
            key = bucket * 15 + offset // 2
            raw = [5 + (j + bucket) % 13 for j in range(272)]
            if key in volumes:
                raw[-20:] = volumes[key]
            for j in range(20, 272):
                before = raw[j - 20 : j]
                ratio = None
                if raw[j] is not None and None not in before and sum(before) > 0:
                    ratio = raw[j] / (sum(before) / 20)
                group[NAME][bucket * 252 + j - 20]["value"] = ratio
        if edit_panel:
            edit_panel(group[NAME])
        review["history"][NAME][str(offset)] = bind(group[NAME])
    if change:
        change(profile)
    review["volume_profile"] = profile
    gates = model["gate_evidence"]
    gates[-1] = bind(review)
    model["verified_digest"] = bind(
        [
            saved["prior"],
            saved["session"],
            model["model"],
            model["table"],
            model["as_of"],
            2,
            model["threshold"],
            gates,
            saved["clock"],
            review,
        ]
    )
    return model, panels


def original(model, panels, i, *, omit=False):
    saved = sf.daily("current")[1]
    _, sig, ev = sf.original(i, "current")
    review = model["factor_review"]
    profile = review["volume_profile"]
    raw = ev["delivery"]["minutes"]["equity"]
    amount = sum(decode(v["raw"].encode())["volume"] for v in raw[-2:])
    daily = profile["slots"][str(i)]
    base = dict(
        basis=METHOD,
        symbol="AA",
        day=DAY,
        prior_card_id=saved["prior"]["prior_card_id"],
        slot=i,
        end=instant(sig.slot_end).isoformat(),
        feed=review["feeds"]["equity"],
        days=profile["days"],
        values=daily,
        panel=bind(panels[2 * i % 30][NAME]),
    )
    ref = bind([METHOD, saved["session"]["calendar_version"], base])
    packet = evidence(model, panels, i, supplied={NAME: (amount / (sum(daily) / 20), ref)})
    if omit:
        packet[2]["approved_refs"].remove(ref)
    return packet


def issue(sample, model, panels, i):
    if i in (1, 2):
        sf.propose(sample, i, verify=False, precomputed=evidence(model, panels, i, ready=False))
    else:
        sf.propose(sample, i, precomputed=original(model, panels, i, omit=i == 18))
    return sample.slot(i)


class VolumeDelivery(TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.folder = Path(root.name).resolve() / "fixture"
        self.b = Book(self.folder, "fixture")
        self.addCleanup(lambda: self.b.close())

    def test_two_half_hours_never_share_a_denominator(self):
        model, panels = build()
        sample = opened(self.b, model)
        approval = sample.activate()
        self.assertTrue(approval["slot_ready"], approval.get("gaps"))
        issues = {}
        for i in VOLUMES:
            rec = issues[i] = issue(sample, model, panels, i)
            if i in (1, 2, 18):
                reason = {1: "R02_VOLUME_MISSING", 2: "R02_VOLUME_ZERO_MEAN", 18: "R02_VOLUME_REFERENCE"}[
                    i
                ]
                self.assertEqual(rec["forecast"]["reason_codes"], [reason])
                self.assertNotIn("volume", rec)
                continue
            self.assertEqual(rec["forecast"]["kind"], "PREDICTION", rec["forecast"])
            raw = rec["features"]["factors"][0]["value"]["raw"]
            self.assertEqual(raw, rec["volume"]["ratio"])
            self.assertEqual(rec["volume"]["mean"], fsum(VOLUMES[i]) / 20)
            self.assertEqual(rec["volume"]["volume"], 20)
            self.assertIn(rec["volume"]["reference"], rec["proof"]["approved_refs"])
            self.assertIn(bind(rec["volume"]), rec["envelope"]["input_snapshot_refs"])
        self.assertEqual(issues[0]["volume"]["ratio"], 20 / 9.5)
        self.assertEqual(issues[15]["volume"]["ratio"], 20 / 50)
        self.assertNotEqual(issues[0]["volume"]["reference"], issues[15]["volume"]["reference"])
        self.b.close()
        self.b = Book(self.folder, "fixture")
        sample.reopen(self.b)
        for i in (0, 15):
            r = approved_view.project(
                self.b, sf.et(DAY, "10:08:09").isoformat(), symbol="AA", day=DAY, slot=i
            )
            self.assertEqual(r["status"], "mature", r.get("settlement_gaps"))
            self.assertEqual(r["issue"]["volume"], issues[i]["volume"])
            self.assertEqual(r["uses"], 3)
            self.assertAlmostEqual(
                r["label"]["actual_bps"] - r["issue"]["forecast"]["r_hat_bps"], r["label"]["error_bps"]
            )
        changed = deepcopy(issues[0])
        changed["volume"]["baseline"]["values"][0] += 1
        changed["volume"]["baseline"]["values"][1] -= 1
        with self.assertRaisesRegex(ValueError, "R02_VOLUME_REFERENCE"):
            slot_volume.checked(approval, changed)
        self.assertEqual(self.b.verify()["pending"], 0)

    def test_calendar_spelling_does_not_change_same_slot_or_skip_a_day(self):
        saved = sf.daily("current")[1]
        m, _ = build({0: [10] * 20})
        session = dict(saved["session"])
        for key in ("open_at", "close_at"):
            session[key] = instant(session[key]).isoformat()
        review = m["factor_review"]
        slot_volume.validate_profile(review, session, saved["clock"])
        review["volume_profile"]["slots"]["192"] = [1] * 20
        with self.assertRaisesRegex(ValueError, "R02_VOLUME_PROFILE"):
            slot_volume.validate_profile(review, session, saved["clock"])

    def test_incomplete_or_shifted_dates_are_not_filled(self):
        model, _ = build({0: [20] * 20}, change=lambda p: p["days"].__setitem__(0, p["days"][1]))
        result = opened(self.b, model).activate()
        self.assertFalse(result["slot_ready"])
        self.assertIn("R02_VOLUME_DATES", result["gaps"])

    def test_a_resealed_negative_history_never_produces_a_forecast(self):
        def invalid(panel):
            panel[251]["value"] = -3.0

        m, p = build({0: [2] * 19 + [0], 3: [8] * 20}, edit_panel=invalid)
        s = opened(self.b, m)
        self.assertTrue(s.activate()["slot_ready"])
        sf.propose(s, 0, verify=False, precomputed=original(m, p, 0))
        f = s.slot(0)["forecast"]
        self.assertEqual(f["reason_codes"], ["R02_VOLUME_HISTORY"])
        self.assertNotIn("r_hat_bps", f)
        self.assertFalse((s.delivery / "0.json").exists())

    def test_zero_ratio_cannot_stand_for_a_positive_quantity_and_the_reverse(self):
        from trading_system.factor_delivery import _history, series_ref, SampleGap

        for i, value in ((250, 0.0), (251, 1.0), (250, False), (250, -0.1), (250, 4.0)):
            with self.subTest(index=i, value=value):

                def bad(panel):
                    panel[i]["value"] = value

                m, p = build({0: [2] * 19 + [0]}, edit_panel=bad)
                r = m["factor_review"]
                ref = series_ref("AA", NAME, r["feeds"])
                with self.assertRaisesRegex(SampleGap, "R02_VOLUME_HISTORY"):
                    _history(p[0][NAME], r, NAME, ref, 0, {}, sf.daily("current")[1]["clock"]["sessions"])

    def test_zero_current_is_observed_not_imputed(self):
        model, _ = build({0: [100] * 19 + [0]})
        prior = sf.daily("current")[1]["prior"]
        end = instant(prior["variance_shares"][0]["bucket_start"]) + timedelta(minutes=2)
        x = dict(raw='{"volume":0}', sha256="a" * 64)
        obs = slot_volume.observation(model["factor_review"], prior, end, {"equity": [x, x]}, "test")
        self.assertEqual(obs["mean"], 95)
        self.assertEqual(obs["ratio"], 0)
        self.assertIsNone(volume_ratio(0, [None] * 20))
        self.assertIsNone(volume_ratio(100, [0] * 20))
