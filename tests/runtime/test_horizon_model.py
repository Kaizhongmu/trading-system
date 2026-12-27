"""Synthetic clocks and bars only. No app state or market archive."""
from copy import deepcopy
from datetime import timedelta
from math import exp, fsum
from unittest import TestCase

from trading_system.core import instant
from trading_system.runtime import candle_signal, horizon_model as hm, signal
from trading_system.runtime.book import selection
from trading_system.runtime.clock import et
from trading_system.runtime.daily_data import versioned
from trading_system.runtime.signal_factors import pin
from trading_system.runtime.signal_kernel import finish_issue
from trading_system.slots import MINUTE
from test_signal import calendar, minutes, prior


def sample_slot(day="2026-11-27", size=90, shock=0.0, rank=None, *, event=None):
    cal = calendar()
    session = next(entry for entry in cal if entry["session_date"] == day)
    opening = instant(session["open_at"])
    duration = (instant(session["close_at"]) - opening) // MINUTE
    settings = selection("TEST", "MKT", "SEC", minutes=2)
    cutoff = et(day, "08:30").isoformat()
    card = prior(day, duration, 2)
    card.update(
        at=cutoff,
        selection_ref=pin(settings),
        q_sigma=rank,
        day_slot=dict(parameters=candle_signal.parameters(settings)),
    )
    del card["version"]
    card = versioned(card)
    model = signal.train(
        settings=settings,
        at=cutoff,
        samples=[],
        calendar=cal,
        previous=None,
        mode="fixture",
        weekly=True,
        candidates=[],
    )
    end = opening + size * MINUTE
    at = (end + timedelta(seconds=8)).isoformat()
    data = minutes(session, size)
    last = data["TEST"][-1]
    last.update(close=last["close"] + shock, low=last["low"] - abs(shock), high=last["high"] + abs(shock))
    params = dict(settings=settings, at=at, session=session, model=model, card=card)
    f = signal.features(minutes=data, **params)
    slot = size // 2 - 1
    p = signal.predict(features=f, slot=slot, event=event, **params)
    f, p = finish_issue(f, p, at)
    cp = dict(card=pin(card), eligible=True, holds=[], settings=settings, target=day, at=cutoff)
    daily = dict(
        day=day,
        symbol="TEST",
        issued=True,
        minute_scheduled=True,
        settings=settings,
        card=card,
        at=et(day, "09:00").isoformat(),
        checkpoint=cp,
    )
    row = dict(
        day=day,
        at=at,
        end=end.isoformat(),
        input_cutoff=at,
        slot=slot,
        symbol="TEST",
        selection=pin(settings),
        features=f,
        prediction=p,
    )
    return row, daily


TARGET = "2026-11-27"
CUTOFF = et(TARGET, "09:00").isoformat()


def fit(samples, horizon=17, groups=hm.DEFAULT_GROUPS):
    return hm.fit(samples, day=TARGET, cutoff=CUTOFF, horizon=horizon, symbol="TEST", groups=groups)


def sample(f, y):
    return dict(features=f, actual_bps=y, matured_at=(instant(f["horizon_end"]) + MINUTE).isoformat())


class HorizonModel(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.history = []
        for day, count, positive in (("2026-11-24", 8, 2), ("2026-11-25", 12, 9)):
            for i in range(count):
                sign = 1 if i < positive else -1
                row, daily = sample_slot(day, 32 + 2 * i, 0.2 * sign, 0.3)
                cls.history.append((row, daily, sign))
        cls.samples = [sample(hm.features(r, d, 17), y) for r, d, y in cls.history]
        cls.row, cls.daily = sample_slot()
        cls.current = hm.features(cls.row, cls.daily, 17)

    def test_newton_matches_equal_day_score_equations_and_daily_prior(self):
        m = fit(self.samples)
        self.assertEqual((m["status"], m["days"], m["n"]), ("ready", 2, 20))
        self.assertEqual(m["prior_p_up"], 0.5)  # pooled rows would give 11/20
        self.assertEqual(m, fit(self.samples[::-1] + [self.samples[0]]))
        self.assertEqual(m, fit(self.samples, groups=("daily", "state", "residual")))

        def vector(f):
            v = f["values"]
            return [1, *v["residual"], *v["state"], *v["daily"]]

        def probability(f):
            return 1 / (1 + exp(-fsum(x * b for x, b in zip(vector(f), m["weights"]))))

        for j, b in enumerate(m["weights"]):
            error = fsum(
                (probability(s["features"]) - (s["actual_bps"] > 0))
                * vector(s["features"])[j]
                / (16 if i < 8 else 24)
                for i, s in enumerate(self.samples)
            )
            self.assertAlmostEqual(error + 0.10 * b, 0, places=8)
        self.assertAlmostEqual(hm.predict(m, self.current), probability(self.current))
        self.assertGreater(m["weights"][1], 0)
        self.assertFalse(any(m[k] for k in ("production", "orders", "published")))

    def test_arbitrary_minutes_and_early_close(self):
        versions = set()
        for horizon in (1, 6, 17, 30, 60, 120):
            f = hm.features(self.row, self.daily, horizon)
            self.assertEqual(instant(f["horizon_end"]) - instant(f["end"]), horizon * MINUTE)
            samples = [sample(hm.features(r, d, horizon), y) for r, d, y in self.history]
            m = fit(samples, horizon)
            self.assertTrue(0 < hm.predict(m, f) < 1)
            versions.add(m["version"])
            if horizon != 17:
                with self.assertRaises(ValueError):
                    hm.predict(m, self.current)
        self.assertEqual(len(versions), 6)
        for h in (0, True, 1.5, 121, 391):
            with self.assertRaises(ValueError):
                hm.features(self.row, self.daily, h)

    def test_maturity_as_of_nonflat_both_classes_and_no_leakage(self):
        clean = fit(self.samples)
        early = self.samples[0]
        current = dict(features=self.current)  # today's label must not even be read
        future = dict(early, matured_at=et(TARGET, "09:01").isoformat(), actual_bps=-99)
        premature = dict(early, matured_at=early["features"]["issued_at"], actual_bps=-99)
        other = dict(features=hm.features(*self.history[0][:2], 6))
        self.assertEqual(clean, fit(self.samples + [current, future, premature, other]))
        for dropped in (future, premature, dict(early, actual_bps=0)):
            m = fit([dropped] + self.samples[1:])
            self.assertEqual((m["n"], m["status"], m["prior_p_up"]), (19, "insufficient", None))
            self.assertIsNone(hm.predict(m, self.current))
        self.assertEqual(fit([dict(s, actual_bps=1) for s in self.samples])["reason"], "ONE_CLASS")
        with self.assertRaisesRegex(ValueError, "CONFLICT"):
            fit(self.samples + [dict(early, actual_bps=-99)])
        with self.assertRaisesRegex(ValueError, "CLOCK"):
            hm.fit([], symbol="TEST", day=TARGET, horizon=17, cutoff=et(TARGET, "10:00").isoformat())

    def test_unavailable_inputs_cannot_be_substituted(self):
        self.assertEqual(hm.missing_groups(self.current, hm.GROUPS), ["event", "ofi", "quantile"])
        self.assertIsNone(self.current["q_sigma"])
        for group in ("event", "ofi"):
            m = fit(self.samples, groups=(group,))
            self.assertEqual((m["reason"], m["missing_counts"]), ("MISSING_GROUPS", {group: 20}))
            self.assertIsNone(hm.predict(m, self.current))
        m = fit(self.samples, groups=("stock", "quantile", "candle", "trend"))
        self.assertEqual(m["status"], "ready")
        self.assertIsNone(hm.predict(m, self.current))
        self.assertEqual(hm.missing_groups(self.current, m["groups"]), ["quantile"])
        self.assertIsNotNone(hm.predict(m, hm.features(*sample_slot(rank=0.5), 17)))
        for groups in (("daily", "daily"), ("no_such_group",), ()):
            with self.assertRaisesRegex(ValueError, "GROUPS"):
                fit([], groups=groups)

    def test_reject_damaged_scope_clocks_and_same_digest_claim(self):
        row = deepcopy(self.row)
        row["features"]["raw"]["slot_bps"] += 1
        for bad in (row, dict(self.row, symbol="OTHER"), dict(self.row, at=self.row["end"])):
            with self.assertRaises(ValueError):
                hm.features(bad, self.daily, 17)
        with self.assertRaises(ValueError):
            hm.features(self.row, dict(self.daily, at=self.row["end"]), 17)
        altered = deepcopy(self.current)
        altered["values"]["stock"][0] = 1
        with self.assertRaises(ValueError):
            hm.predict(fit(self.samples), altered)
        with self.assertRaises(ValueError):
            hm.predict(dict(fit(self.samples), weights=[1]), self.current)

    def test_event_validity_and_true_ofi_only(self):
        end = instant(self.current["end"])
        known, seen = (end - 2 * MINUTE).isoformat(), (end - MINUTE).isoformat()
        event = dict(
            symbol="TEST",
            major=True,
            intensity=0.9,
            event_id="test",
            version="fixture",
            first_known_at=known,
            assessed_at=known,
            available_at=seen,
            observed_at=seen,
        )
        for flag, expected in (
            (event, [0.9]),
            (dict(event, observed_at=end.isoformat()), None),
            (dict(event, symbol="OTHER"), None),
            (
                dict(
                    event,
                    assessed_at=(end - 10 * MINUTE).isoformat(),
                    first_known_at=(end - 11 * MINUTE).isoformat(),
                ),
                None,
            ),
        ):
            self.assertEqual(hm.features(*sample_slot(event=flag), 17)["values"]["event"], expected)
        # The upstream flow adapter authenticates the tape. Here a numeric value
        # without that adapter's receipt, or any proxy, must remain missing.
        f = dict(quality={}, raw={"ofi": 3}, ofi_mode="TRUE_OFI")
        p = dict(ofi_mode="TRUE_OFI")
        self.assertIsNone(hm._ofi(f, p))
        f["quality"]["flow_receipt"] = dict(
            source="test", venue="fixture", reference="proof", version="v1"
        )
        self.assertEqual(hm._ofi(f, p), [0.75])
        self.assertIsNone(hm._ofi(dict(f, ofi_mode="SIGNED_VOLUME_PROXY"), p))
        with self.assertRaises(ValueError):
            hm.fit([], symbol="TEST", day="20261127", horizon=17, cutoff=CUTOFF)
