"""Synthetic unit inputs only. Never delivered to a journal or feed."""
from copy import deepcopy
from datetime import date, timedelta
from math import erfc, expm1, sqrt
from importlib.util import find_spec
from unittest import TestCase, skipUnless

from trading_system.core import canonical, decode, digest, instant
from trading_system.observations import log_bps
from trading_system.runtime import book, signal
from trading_system.runtime.signal_factors import pin
from trading_system.runtime.signal_kernel import estimate, window
from trading_system.slots import MINUTE
from trading_system.trading_clock import calendar_rows


def calendar():
    return calendar_rows(date(2026, 11, 2), date(2026, 12, 29), available_at="2025-01-01T00:00:00Z")


def prior(day, duration, width, *, mu=50, sigma=100):
    return dict(
        version="fixture-prior",
        target=day,
        symbol="TEST",
        mu_id=mu,
        sigma_day=sigma,
        shares=[width / duration] * (duration // width),
        regime={"trend": 0.6, "range": 0.3, "event": 0.1},
        q_sigma=0.4,
        beta_market=1.5,
        beta_sector=0.5,
        gaps=[],
    )


def minutes(session, size, *, offset=0):
    opening = instant(session["open_at"])
    data = {}
    for index, symbol in enumerate(("TEST", "MKT", "SEC")):
        series = []
        for i in range(size):
            start = opening + i * MINUTE
            price = 100 + ((i + offset) % (7 + index)) * 0.025
            series.append(
                dict(
                    start=start.isoformat(),
                    end=(start + MINUTE).isoformat(),
                    available_at=(start + MINUTE + timedelta(seconds=1)).isoformat(),
                    open=price - 0.01,
                    close=price,
                    high=price + 0.02,
                    low=price - 0.03,
                    vwap=price,
                    volume=100 + i,
                    source="unit-" + symbol,
                    symbol=symbol,
                )
            )
        data[symbol] = series
    return data


class Signal(TestCase):
    def setUp(self):
        self.cal = calendar()
        self.session = next(s for s in self.cal if s["session_date"] == "2026-12-21")
        self.settings = book.selection("TEST", "MKT", "SEC")
        self.card = prior("2026-12-21", 390, 2)
        self.model = signal.train(
            settings=self.settings,
            at="2026-12-20T23:59:00-05:00",
            samples=[],
            calendar=self.cal,
            previous=None,
            mode="fixture",
            weekly=True,
            candidates=[],
        )
        self.open = instant(self.session["open_at"])
        self.data = minutes(self.session, 2)
        self.at = (self.open + 2 * MINUTE + timedelta(seconds=8)).isoformat()

    def test_index_does_not_need_equity_volume_or_halt_flag(self):
        from trading_system.runtime.inputs import validate_bar

        for symbol, kind in (("MKT", "market_index"), ("SEC", "sector_index")):
            for bar in self.data[symbol]:
                bar.update(
                    day=self.session["session_date"],
                    kind="minute",
                    instrument_kind=kind,
                    price_basis="index_points",
                    volume=None,
                    upstream_missing=["volume"],
                    halt_status="not_applicable",
                )
                validate_bar(bar)
        result = self.features()
        self.assertFalse(result["gaps"], result)
        for changes in ({"instrument_kind": "equity"}, {"upstream_missing": []}, {"price_basis": "raw"}):
            with self.assertRaises(ValueError):
                validate_bar(dict(self.data["MKT"][0], **changes))
        self.data["TEST"][0].update(
            volume=None,
            upstream_missing=["volume"],
            price_basis="index_points",
            instrument_kind="market_index",
        )
        self.assertIn("SYMBOL_MINUTE_VOLUME", self.features()["gaps"])

    def context(self):
        return dict(
            at=self.at, settings=self.settings, session=self.session, model=self.model, card=self.card
        )

    def features(self):
        return signal.features(minutes=self.data, **self.context())

    def predict(self, f=None, slot=0, **kw):
        f = self.features() if f is None else f
        return signal.predict(features=f, slot=slot, **self.context(), **kw)

    def test_cold_frozen_and_restored(self):
        self.model = decode(canonical(self.model))
        f = self.features()
        self.assertFalse(f["gaps"])
        self.assertNotIn("actual_bps", f)
        result = self.predict(decode(canonical(f)))
        self.assertEqual(f["transform_at"], self.model["fit_at"])
        self.assertEqual(result["transform_at"], f["transform_at"])
        self.assertEqual(result["status"], "RESEARCH_DRIFT")
        expected = (50 - log_bps(99.99, 100.025)) * 3 / 194
        self.assertAlmostEqual(result["drift"], expected)
        self.assertAlmostEqual(result["sigma_bps"], 100 * sqrt(3 / 195))
        self.assertAlmostEqual(result["percent"], 100 * expm1(expected / 10000))
        self.assertAlmostEqual(result["p_up"], erfc(-expected / result["sigma_bps"] / sqrt(2)) / 2)
        self.assertEqual(instant(result["horizon_end"]), self.open + 8 * MINUTE)
        self.assertEqual(result["cost"]["outcome"], "UNKNOWN")
        self.assertEqual(result["direction"], "NONE")
        self.assertIsNone(result["controls"]["ofi"])
        self.assertAlmostEqual(result["controls"]["market"], 1.5 * log_bps(99.99, 100.025))
        self.assertEqual(result["controls"]["zero"], 0.0)
        self.assertFalse(result["published"] or result["orders"])
        self.assertEqual(self.predict(f), result)

    def test_future_unknown_reordered_duplicate_and_halt(self):
        original = deepcopy(self.data)
        for problem in ("future", "unknown", "duplicate", "halt", "identity", "reverse", "no_market"):
            with self.subTest(problem=problem):
                self.data = deepcopy(original)
                rows = self.data["TEST"]
                if problem == "future":
                    rows.extend(minutes(self.session, 3)["TEST"][-1:])
                elif problem == "unknown":
                    rows[-1]["available_at"] = (instant(self.at) + timedelta(seconds=1)).isoformat()
                elif problem == "duplicate":
                    rows[1] = rows[0]
                elif problem == "halt":
                    rows[-1]["halt_status"] = "halted"
                elif problem == "identity":
                    rows[-1]["symbol"] = "OTHER"
                elif problem == "reverse":
                    rows.reverse()
                else:
                    del self.data["MKT"]
                f = self.features()
                self.assertTrue(f["gaps"])
                self.assertEqual(f["quality"]["global_stop"], problem == "no_market")
                p = self.predict(f)
                self.assertIsNone(p["mean_bps"])
                self.assertFalse(p["contributions"])

    def test_deadlines_and_session_end(self):
        self.at = (self.open + 2 * MINUTE + timedelta(seconds=10)).isoformat()
        f = self.features()
        self.assertIsNotNone(self.predict(f)["mean_bps"])
        self.at = (instant(self.at) + timedelta(microseconds=1)).isoformat()
        self.assertEqual(self.predict(f)["gaps"], ["SLOT_STOP"])
        self.at = (self.open + 2 * MINUTE + timedelta(seconds=20)).isoformat()
        self.assertEqual(self.predict(f)["gaps"], ["SLOT_CANCEL"])
        self.at = (self.open + 386 * MINUTE).isoformat()
        self.assertEqual(self.predict(f)["gaps"], ["INCOMPLETE_HORIZON"])

    def test_cannot_swap_inputs_or_models_after_freeze(self):
        f = self.features()
        for test in ("prior", "feature", "digest", "slot", "wrong_session", "intraday", "different_fit"):
            with self.subTest(test=test):
                card, model, feat = map(deepcopy, (self.card, self.model, f))
                args = dict(self.context(), card=card, model=model, features=feat, slot=0)
                if test == "prior":
                    card["mu_id"] = 40
                elif test == "feature":
                    feat["raw"]["market_bps"] = 999
                elif test == "digest":
                    model["regimes"] = {"trend": {}}
                elif test == "slot":
                    args["slot"] = 1
                elif test == "wrong_session":
                    args["session"] = dict(self.session, session_date="2026-12-22")
                elif test in ("intraday", "different_fit"):
                    model["fit_at"] = self.at if test == "intraday" else "2026-12-21T08:00:00-05:00"
                    del model["digest"]
                    model["digest"] = pin(model)
                self.assertIsNone(signal.predict(**args)["mean_bps"])

    def test_cost_boundaries_and_drift_clipping(self):
        self.card["mu_id"] = -1e6
        initial = self.predict()
        self.assertEqual(initial["mean_bps"], -0.5 * initial["sigma_bps"])
        last = self.data["TEST"][-1]
        last.update(spread_bps=abs(initial["mean_bps"]), slippage_bps=0)
        self.assertEqual(self.predict()["direction"], "NONE")
        last.update(spread_bps=0.1, slippage_bps=0.2)
        self.assertAlmostEqual(self.predict()["estimated_cost_bps"], 0.3)
        self.assertIsNone(self.predict()["cost_bps"])
        self.assertEqual(self.predict()["direction"], "NONE")

    def test_true_flow_never_substitutes_a_proxy(self):
        for row in self.data["TEST"]:
            row.update(ofi=3, signed_method="tick_rule", signed_volume=-10)
        f = self.features()
        self.assertEqual(f["ofi_mode"], "SIGNED_VOLUME_PROXY")
        self.assertIsNone(f["raw"]["ofi"])
        self.data["TEST"][-1]["available_at"] = self.at
        f = self.features()
        self.assertEqual(f["ofi_mode"], "SIGNED_VOLUME_PROXY")
        self.assertIsNone(f["raw"]["ofi"])
        self.assertEqual(f["raw"]["signed_volume"], -20.0)
        self.assertIsNone(self.predict(f)["controls"]["ofi"])
        del self.data["TEST"][0]["signed_method"]
        self.assertEqual(self.features()["ofi_mode"], "MISSING")

    def test_longer_windows_restart_at_halt(self):
        self.data = minutes(self.session, 32)
        self.at = (self.open + 32 * MINUTE + timedelta(seconds=2)).isoformat()
        full = self.features()
        self.assertIsNotNone(full["raw"]["momentum_30m"])
        self.assertIn("c12_close_pos", full["raw"])
        self.assertIsNotNone(full["raw"]["vwap_distance"])
        self.data["TEST"][28]["halt_status"] = "halted"
        self.data["TEST"][29]["halt_status"] = "resumed"
        tail = self.features()
        self.assertEqual(tail["quality"]["restart_minute"], 30)
        self.assertIsNone(tail["raw"]["vwap_distance"])
        self.assertIsNone(tail["raw"]["momentum_5m"])
        self.assertNotIn("c12_close_pos", tail["raw"])

    def test_slot_width_and_short_day(self):
        for width in (1, 2, 3, 6):
            self.session = next(s for s in self.cal if s["session_date"] == "2026-12-24")
            self.settings["minutes"] = width
            self.model = signal.train(
                settings=self.settings,
                at="2026-12-23T23:59:00-05:00",
                samples=[],
                calendar=self.cal,
                previous=None,
                weekly=False,
                candidates=[],
            )
            self.card = prior("2026-12-24", 210, width)
            self.data = minutes(self.session, 204)
            self.at = (instant(self.session["open_at"]) + 204 * MINUTE + timedelta(seconds=5)).isoformat()
            result = self.predict(slot=204 // width - 1)
            self.assertAlmostEqual(result["sigma_bps"], 100 * sqrt(6 / 210))
            self.assertEqual(instant(result["horizon_end"]), instant(self.session["close_at"]))
            self.assertLessEqual(abs(result["drift"]), 0.5 * result["sigma_bps"])

    def test_probability_mixture_and_event_gate(self):
        win = window(self.card, 0, self.open + 2 * MINUTE, 390, 2)
        fit = dict(
            regimes=dict(trend={"x": 4}, range={"x": 1}, event={"x": -2}),
            gate=dict(event=0.6, trend_strong=1.5),
        )
        result = estimate(win, self.card, 50, {"x": 2}, fit)
        self.assertAlmostEqual(result["mean_bps"], 7.5)
        self.assertAlmostEqual(result["g_equal_one"], 5.0)
        event = estimate(win, self.card, 50, {"x": 2}, fit, major=True)
        self.assertAlmostEqual(event["mean_bps"], 3.0)
        self.card["q_sigma"] = None
        self.assertAlmostEqual(estimate(win, self.card, 50, {"x": 2}, fit)["mean_bps"], 5.0)

    def test_late_clock_does_not_mask_benchmark_outage(self):
        self.at = (self.open + 2 * MINUTE + timedelta(seconds=11)).isoformat()
        del self.data["SEC"]
        features = self.features()
        self.assertTrue(features["quality"]["global_stop"])
        self.assertEqual(features["gaps"], ["SECTOR_NO_MINUTES", "SLOT_STOP"])

    def test_gap_flags_flow_availability_and_incomplete_packet(self):
        self.data["TEST"][-1].update(is_gap=True)
        self.assertIsNone(self.predict()["mean_bps"])
        self.data["TEST"][-1].update(is_gap=False, halted=True)
        self.assertIsNone(self.predict()["mean_bps"])
        self.data["TEST"][-1].update(halted=False)
        for row in self.data["TEST"]:
            row.update(ofi=2.0, ofi_available_at=row["start"])
        self.assertEqual(self.features()["ofi_mode"], "MISSING")
        self.data["TEST"][-1].update(flow_evidence={"quotes": []})
        self.assertEqual(self.features()["ofi_mode"], "MISSING")
        self.assertIsNotNone(self.predict()["mean_bps"])

    def test_position_interactions_and_separate_overnight(self):
        self.card["previous_close"] = 101.0
        f = self.features()
        self.assertIn("c2_doji_body_ratio_x_low_distance", f["raw"])
        self.assertEqual(
            f["raw"]["c2_doji_body_ratio_x_low_distance"],
            f["raw"]["c2_doji_body_ratio"] * f["raw"]["low_distance"],
        )
        self.assertAlmostEqual(f["raw"]["overnight_gap_bps"], log_bps(101.0, 99.99))
        self.assertAlmostEqual(f["r_sofar_bps"], log_bps(99.99, 100.025))

    @skipUnless(find_spec("jsonschema") and find_spec("rfc3986_validator"), "Requires runtime schemas")
    def test_s36_verified_receipt_and_expiry(self):
        from test_signal_review import example

        # Build fresh test evidence with the current slot's clocks and cost.
        sample = example(self.session["session_date"], self.session, 1)["row"]["execution"]
        last = self.data["TEST"][-1]
        last["spread_bps"] = 0.1
        last["slippage_bps"] = 0.2
        self.card["mu_id"] = -1000
        proof = dict(
            verified_ref="fixture",
            source="unit",
            instrument_id="TEST",
            slot=0,
            slot_end=last["end"],
            effective_at=last["end"],
            valid_until=(instant(self.at) + MINUTE).isoformat(),
            available_at=(instant(self.at) - timedelta(seconds=1)).isoformat(),
            costs=sample["costs"],
            samples=sample["samples"],
        )
        last["cost_evidence"] = proof
        self.assertEqual(self.predict()["direction"], "DOWN")
        self.assertEqual(self.predict()["cost_bps"], 0.3)
        for field, x in (
            ("slot", 1),
            ("slot", False),
            ("instrument_id", "OTHER"),
            ("source", ""),
            ("available_at", (instant(self.at) + MINUTE).isoformat()),
            ("valid_until", self.at),
        ):
            last["cost_evidence"] = dict(proof, **{field: x})
            self.assertIsNone(self.predict()["cost_bps"])
            self.assertEqual(self.predict()["direction"], "NONE")

    @skipUnless(find_spec("jsonschema") and find_spec("rfc3986_validator"), "Requires runtime schemas")
    def test_best_quote_ofi_requires_contiguous_venue_bound_evidence(self):
        self.data = minutes(self.session, 4)
        end = self.open + 4 * MINUTE
        self.at = (end + timedelta(seconds=8)).isoformat()
        quotes = []
        for i in (1, 2):
            t = self.open + i * MINUTE
            quotes.append(
                canonical(
                    dict(
                        kind="best_quotes",
                        instrument_id="TEST",
                        venue_scope="fixture",
                        source_ref="test",
                        exchange_at=t.isoformat(),
                        sequence=i,
                        available_at=t.isoformat(),
                        bid_price=2.0,
                        ask_price=3.0,
                        bid_size=100 + 5 * i,
                        ask_size=200,
                    )
                )
            )
        proof = dict(
            verified_ref="unit",
            instrument_id="TEST",
            slot_end=end.isoformat(),
            available_at=(end + timedelta(seconds=7)).isoformat(),
            manifests={"best_quotes": ["fixture", "test", list(map(digest, quotes))]},
            quotes=[q.decode() for q in quotes],
        )
        last = self.data["TEST"][-1]
        last["flow_evidence"] = proof
        self.assertEqual(self.features()["ofi_mode"], "TRUE_OFI")
        self.assertEqual(self.features()["raw"]["ofi"], 5.0)
        last["flow_evidence"] = dict(proof, available_at=self.at)
        self.assertEqual(self.features()["ofi_mode"], "MISSING")
        last["flow_evidence"] = proof
        proof["manifests"]["best_quotes"][0] = "other"
        self.assertEqual(self.features()["ofi_mode"], "MISSING")

    def test_strict_major_event_clock_and_training_replay(self):
        from trading_system.runtime.signal_training import _check_sample
        from trading_system.runtime.signal_checks import _issued

        t = self.open + 2 * MINUTE
        flag = dict(available_at=t.isoformat(), intensity=0.8, major=True)
        self.assertIsNone(self.predict(event=flag)["mean_bps"])
        flag["available_at"] = (t - timedelta(microseconds=1)).isoformat()
        original = self.features()
        pred = self.predict(original, event=flag)
        self.assertEqual(pred["gate_branch"], "event")
        row = dict(
            features=original,
            day=self.session["session_date"],
            slot=0,
            card=self.card,
            prediction=pred,
            cost_bps=None,
            matured_at=(t + 6 * MINUTE).isoformat(),
            actual_bps=1,
        )
        checked = _check_sample(row, self.session, self.settings, instant(self.session["close_at"]))
        self.assertTrue(checked["major"])
        self.assertEqual(checked["key"], "event")
        checked["z"] = {"x": 1}
        fit = dict(
            regimes=dict(trend={"x": 1}, range={"x": 1}, event={"x": 1}),
            gate=dict(event=0.6, trend_strong=1.5),
        )
        self.assertEqual(_issued(checked, fit)["gate"], 0.6)
        flag["available_at"] = (t - 10 * MINUTE).isoformat()
        self.assertEqual(self.predict(original, event=flag)["gate_branch"], "trend_strong")
