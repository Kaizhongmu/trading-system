"""Independent fixture for the predeclared RT18 path from opening to maturity."""
from copy import deepcopy
from math import log
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system.core import instant
from trading_system.runtime import approved_view
from trading_system.runtime.book import Book
from trading_system.runtime.outcomes import bind

if __package__:
    from .test_closed_candles import evidence, exercise_model, opened, sf
else:
    from test_closed_candles import evidence, exercise_model, opened, sf

PLAN = dict(
    method="reviewed-opening-drift/1", starts={"c2_close_pos": 0, "c6_body_ratio": 2}, first_factor_slot=2
)


def setup_model(indices=(0, 1, 2, 3, 5), plan=PLAN, profile="closed-candles/1"):
    m, panels = exercise_model(tuple(plan["starts"]), indices=indices, profile=profile)
    review = m["factor_review"]
    review["opening_plan"] = deepcopy(plan)
    gates = m["gate_evidence"]
    gates[-1] = bind(review)
    saved = sf.daily("current")[1]
    m["verified_digest"] = bind(
        [
            saved["prior"],
            saved["session"],
            m["model"],
            m["table"],
            m["as_of"],
            2,
            m["threshold"],
            gates,
            saved["clock"],
            review,
        ]
    )
    return m, panels


def expected(model, panels, index, *, signed=True):
    waiting = ["c6_body_ratio"] if index < 2 else []
    m, sig, ev = evidence(model, panels, index, waiting=waiting)
    f = ev["features"]
    state = dict(
        model_used="WARMUP_DRIFT" if waiting else "VALIDATED",
        waiting=waiting,
        first_factor_slot=2,
        plan_digest=bind(PLAN),
    )
    pin = bind([PLAN["method"], f["prior_card_id"], instant(sig.slot_end).isoformat(), state])
    if signed:
        ev["approved_refs"].add(pin)
    return (m, sig, ev), dict(state, reference=pin)


def observe(book, indices=(0, 1, 2, 3, 5)):
    m, panels = setup_model(indices)
    sample = opened(book, m)
    locked = sample.activate()
    assert locked["slot_ready"], locked.get("gaps")
    records = []
    for i in indices:
        packet, state = expected(m, panels, i)
        sf.propose(sample, i, precomputed=packet)
        rec = sample.slot(i)
        assert rec["forecast"]["kind"] == "PREDICTION", rec["forecast"]
        assert rec["application"] == state
        records.append(rec)
    return sample, records


class OpeningReview(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.book = Book(self.root / "fixture", "fixture")
        self.addCleanup(lambda: self.book.close())

    def test_drift_then_full_release(self):
        s, records = observe(self.book)
        for i in (0, 1):
            f = records[i]["forecast"]
            self.assertEqual(f["contributions"], [])
            self.assertEqual(f["r_hat_bps"], f["drift_bps"])
            self.assertEqual(f["cost"]["direction"], "NONE")
        cap = 4.5 * (6 / 390) ** 0.5 / 2
        expected_drift = (s.daily["prior"]["mu_id_bps"] - 10000 * log(102 / 100)) * 6 / 388
        self.assertAlmostEqual(records[0]["forecast"]["r_hat_bps"], max(-cap, min(cap, expected_drift)))
        self.assertEqual(len(records[2]["forecast"]["contributions"]), 2)
        s.e.execute(s.jobs["review", ""])
        s.e.execute(s.jobs["prepare", "v1"])
        self.book.close()
        self.book = Book(self.root / "fixture", "fixture")
        s.reopen(self.book)
        r = approved_view.project(
            self.book, sf.et(sf.DAY, "23:59:01").isoformat(), symbol="AA", day=sf.DAY, slot=0
        )
        self.assertEqual(r["status"], "mature")
        self.assertEqual(r["uses"], 5)
        self.assertEqual(r["issue"]["application"], records[0]["application"])
        y = 10000 * log(102.6 / 102)
        self.assertAlmostEqual(r["label"]["actual_bps"], y)
        self.assertAlmostEqual(r["label"]["error_bps"], y - records[0]["forecast"]["r_hat_bps"])
        self.assertEqual(r["review"]["opening_samples"], 2)
        self.assertEqual(r["review"]["factor_samples"], 1)
        self.assertEqual(r["review"]["metrics"]["n"], 3)
        self.assertEqual(r["review"]["pairs"]["zero"]["n"], 1)
        self.assertEqual(r["review"]["issued"], 5)
        self.assertEqual(r["first_issue"]["model_used"], "WARMUP_DRIFT")
        self.assertIn(bind(records[0]["application"]), records[0]["envelope"]["input_snapshot_refs"])
        self.assertEqual(r["training"][0]["complete"], 0)
        self.assertEqual(r["training"][0]["decision"], "RETAIN")
        self.assertFalse(r["review"]["panel"])
        self.assertEqual(self.book.verify()["pending"], 0)

    def test_window_length_must_be_the_actual_factor_bound(self):
        m, _ = setup_model(
            (0,), dict(PLAN, first_factor_slot=3, starts={"c2_close_pos": 0, "c6_body_ratio": 3})
        )
        row = opened(self.book, m).activate()
        self.assertFalse(row["slot_ready"])
        self.assertIn("R02_OPENING_PLAN", row["gaps"])

    def test_same_clock_cannot_use_a_missing_or_stale_approval(self):
        m, panels = setup_model((0, 1, 2))
        s = opened(self.book, m)
        self.assertTrue(s.activate()["slot_ready"])
        old_ref = None
        for i in (0, 1, 2):
            packet, state = expected(m, panels, i, signed=False)
            if old_ref:
                packet[2]["approved_refs"].add(old_ref)
            sf.propose(s, i, precomputed=packet)
            stopped = s.slot(i)
            self.assertEqual(stopped["forecast"]["reason_codes"], ["R02_OPENING_REFERENCE"])
            self.assertNotIn("application", stopped)
            old_ref = state["reference"]

    def test_clock_does_not_hide_missing_observations_or_allow_early_factors(self):
        from trading_system.core import canonical
        from trading_system.factor_delivery import inspect_minutes, checked_values

        model, panels = setup_model((0, 2))
        saved = sf.daily("current")[1]
        frozen = canonical(
            dict(
                review=model["factor_review"],
                session=saved["session"],
                prior=saved["prior"],
                as_of=model["as_of"],
                sessions=saved["clock"]["sessions"],
            )
        )
        for i in (0, 2):
            (_, _, ev), state = expected(model, panels, i)
            d, f = ev["delivery"], ev["features"]
            _, tapes = inspect_minutes(frozen, d["minutes"], health=ev["health"])

            def receive(features):
                return checked_values(
                    frozen, d, features=features, tapes=tapes, approved_refs=ev["approved_refs"]
                )

            z = receive(f)
            self.assertEqual(set(z), set(PLAN["starts"]) - set(state["waiting"]))
            for j in (0, 1):
                changed = deepcopy(f)
                v = changed["factors"][j]
                if i == 0 and j == 1:
                    v["value"] = f["factors"][0]["value"]
                else:
                    v["value"] = dict(transform="MISSING", reason="RT18_CLOCK_WARMUP")
                with self.assertRaises(ValueError):
                    receive(changed)
            if i == 0:
                tapes[0][0]._reset = 1
                with self.assertRaisesRegex(ValueError, "R02_OPENING_INTERRUPTED"):
                    receive(f)

    def test_momentum_waiting_then_usable_prices(self):
        from trading_system.core import decode
        from trading_system import slot_momentum
        from math import sqrt, fsum

        key = "momentum_5m"
        plan = dict(PLAN, starts={key: 2})
        model, panels = setup_model((0, 2, 3), plan, "closed-bars/2")
        saved = sf.daily("current")[1]
        prior = saved["prior"]
        sample = opened(self.book, model)
        self.assertTrue(sample.activate()["slot_ready"])
        start = instant(saved["session"]["open_at"]).isoformat()
        for i in (0, 2, 3):
            _, sig, original = sf.original(i, "current")
            closed = instant(sig.slot_end).isoformat()
            if i == 0:
                packet = evidence(model, panels, i, waiting=(key,))
            else:
                mins = [decode(o["raw"].encode()) for o in original["delivery"]["minutes"]["equity"]]
                weights = [b["share"] / 30 for b in prior["variance_shares"] for _ in range(30)]
                scale = prior["sigma_day_bps"] * sqrt(fsum(weights[:5]) / fsum(weights))
                delta = 10000 * (log(mins[-1]["close"]) - log(mins[-6]["close"]))
                reference = bind(
                    [
                        "closed-bars/2",
                        key,
                        bind(prior),
                        saved["session"]["calendar_version"],
                        start,
                        closed,
                        scale,
                    ]
                )
                packet = evidence(model, panels, i, supplied={key: (delta / scale, reference)})
            state = dict(
                model_used="VALIDATED" if i else "WARMUP_DRIFT",
                waiting=[] if i else [key],
                first_factor_slot=2,
                plan_digest=bind(plan),
            )
            ref = bind([plan["method"], prior["prior_card_id"], closed, state])
            packet[2]["approved_refs"].add(ref)
            sf.propose(sample, i, precomputed=packet)
            r = sample.slot(i)
            self.assertEqual(r["forecast"]["kind"], "PREDICTION", r["forecast"])
            if i == 0:
                self.assertEqual(r["forecast"]["contributions"], [])
                with self.assertRaisesRegex(ValueError, "R02_MOMENTUM_CLOCK"):
                    slot_momentum.reviewed({}, r["features"], r["proof"])
        for i in (0, 2):
            view = approved_view.project(
                self.book, sf.et(sf.DAY, "09:38:09").isoformat(), symbol="AA", day=sf.DAY, slot=i
            )
            if i:
                self.assertEqual(view["issue"]["momentum"][0]["minutes"], 5)
            else:
                self.assertEqual(view["status"], "mature")
                self.assertNotIn("momentum", view["issue"])

    def _priced(self, s, m, panels, i):
        from datetime import timedelta

        if __package__:
            from .test_approved_cost import cost_packet
        else:
            from test_approved_cost import cost_packet

        from unittest.mock import patch

        market = sf.qa._slot_inputs(s.daily, i, rising=True, spread=0.01)
        with patch.object(sf, "original", return_value=market):
            (_, sig, ev), state = expected(m, panels, i)
        task = s.jobs["slot", str(i)]
        sf.deliver_panel(s, ev, i)
        sf.stocks.deliver(s.root, s.pin, s.e.feed, sf.SETTINGS, ev)
        price, _, receipt = cost_packet(i, sig, ev, 0.01)
        s.e.feed.put(receipt)
        s.e.shadow.prime(s.e, task.when - timedelta(seconds=6))
        sf.witness_proposal(s, i, m, ev, verified_cost=price)
        s.e.shadow.prime(s.e, task.when - timedelta(seconds=2))
        return task, state, s.slot(i)

    def test_warmup_never_suggests_a_trade_even_when_the_return_exceeds_cost(self):
        from datetime import timedelta
        from trading_system.core import validate

        m, panels = setup_model((0, 2))
        s = opened(self.book, m)
        self.assertTrue(s.activate()["slot_ready"])
        for i in (0, 2):
            task, state, rec = self._priced(s, m, panels, i)
            f = rec["forecast"]
            c = f["cost"]
            self.assertEqual((c["outcome"], c["round_trip_cost_bps"]), ("COVERED", 0.03))
            now = (task.when + timedelta(seconds=1)).isoformat()
            self.assertEqual(approved_view.current(self.book, now, enabled=True)["live"]["forecast"], f)
            self.assertEqual(
                approved_view.project(self.book, now, symbol="AA", day=sf.DAY, slot=i)["issue"][
                    "forecast"
                ],
                f,
            )
            if i == 0:
                self.assertEqual(c["direction"], "NONE")
                self.assertEqual(c["restriction"], "WARMUP_DRIFT")
                self.assertEqual(c["opening_ref"], state["reference"])
                bad = dict(c, direction="DOWN")
            else:
                self.assertEqual(c["direction"], "DOWN")
                self.assertNotIn("restriction", c)
                bad = dict(
                    c, direction="NONE", restriction="WARMUP_DRIFT", opening_ref=state["reference"]
                )
            with self.assertRaisesRegex(ValueError, "SCHEMA_"):
                validate("predictions.forecast", dict(f, cost=bad))

    def test_a_longer_interaction_must_keep_the_current_position_operand(self):
        from trading_system.core import canonical, decode
        from trading_system.factor_delivery import inspect_minutes, snapshot

        key = "c6_marubozu_x_vwap_distance"
        plan = dict(PLAN, starts={key: 2})
        m, panels = setup_model((0,), plan)
        saved = sf.daily("current")[1]
        frozen = canonical(
            dict(
                review=m["factor_review"],
                session=saved["session"],
                prior=saved["prior"],
                as_of=m["as_of"],
                sessions=saved["clock"]["sessions"],
            )
        )
        _, _, ev = evidence(m, panels, 0, waiting=(key,))
        f = ev["features"]

        def produce():
            _, (tapes, _) = inspect_minutes(frozen, ev["delivery"]["minutes"], health=ev["health"])
            return snapshot(tapes, saved["prior"], m["factor_review"], f["slot_end"], f["available_at"])

        self.assertEqual(produce()["application"]["waiting"], [key])
        item = ev["delivery"]["minutes"]["equity"][0]
        bar = decode(item["raw"].encode())
        self.assertGreater(bar["volume"], 0)
        bar.update(vwap=None, missing_fields=sorted(set(bar["missing_fields"]) | {"vwap"}))
        item.update(raw=canonical(bar).decode(), sha256=bind(bar))
        with self.assertRaisesRegex(ValueError, "R02_OPENING_OPERAND"):
            produce()

    def test_old_directional_warmup_does_not_disable_other_records(self):
        from trading_system import slot_opening
        from trading_system.runtime import approved_settlement
        from unittest.mock import patch

        m, panels = setup_model((0, 2))
        s = opened(self.book, m)
        day = s.activate()
        # Reproduce the old emitter on an anonymous fixture only.
        with patch.object(slot_opening, "cost", side_effect=lambda result, _: result):
            _, _, first = self._priced(s, m, panels, 0)
        self.assertEqual(first["forecast"]["cost"]["direction"], "DOWN")
        _, _, normal = self._priced(s, m, panels, 2)
        self.book.close()
        self.book = Book(self.root / "fixture", "fixture")
        s.reopen(self.book)
        at = sf.et(sf.DAY, "09:36:09").isoformat()
        with self.assertRaisesRegex(ValueError, "R02_OPENING_DIRECTION"):
            approved_settlement.checked(day, first)
        for i in (None, 0, 2):
            result = approved_view.project(self.book, at, symbol="AA", day=sf.DAY, slot=i)
            self.assertEqual(result["uses"], 1)
            self.assertEqual(result["excluded_slots"], [0])
            self.assertEqual(result["first_issue"]["slot"], 2)
            if i == 0:
                self.assertEqual(result["status"], "excluded")
                self.assertIsNone(result["label"])
                self.assertNotIn("issue", result)
                self.assertEqual(result["excluded_issue"]["snapshot"], first["envelope"]["snapshot_hash"])
            if i == 2:
                self.assertEqual(result["issue"]["forecast"], normal["forecast"])
        self.assertEqual(self.book.read("approved_forecast", sf.DAY + "/0"), first)
        now = approved_view.current(self.book, at, enabled=True)
        self.assertEqual(now["live"]["forecast"], normal["forecast"])
        self.assertEqual(now["history"][0]["slots"][-1][2:], [None, False])
        self.assertEqual(self.book.verify()["pending"], 0)
