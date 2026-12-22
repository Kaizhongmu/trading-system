"""Isolated arithmetic, receipt and cutoff probes. No observations are issued."""
from math import log
import unittest

from trading_system.core import canonical, digest
from trading_system.daily_benchmark import freeze_daily, reconcile_daily
from trading_system.market_feed import HOST


CAL = "2026-12-21T22:00:00Z"
STAMP = "2026-12-24T02:00:00Z"
END = "2026-12-24T18:00:01Z"
ARGS = dict(symbol="X", as_of=STAMP, target="2026-12-24", calendar_available_at=CAL)


def pin(value):
    return digest(canonical(value))


def source(days=(22, 23), at=STAMP, symbol="X"):
    bars = [dict(date=f"2026-12-{d}", open=2, high=5, low=1, close=4 if d != 24 else 5,
                 volume=1) for d in days]
    return dict(symbol=symbol, status="ok", source=HOST, interval="1d", adjustment="raw",
                adjusted=False, bars=bars, observed_at=at, stored_at=at, available_at=at,
                sha256=pin(bars), receipt_id=f"{symbol}-1-{pin([symbol, at, bars])}")


def outcome():
    return source((23, 24), END)


def settle(frozen, actual=None):
    return reconcile_daily(frozen, outcome() if actual is None else actual,
                           as_of=END, frozen_sha256=pin(frozen))


def scope():
    return dict(symbol="X", previous_session="2026-12-23", target=ARGS["target"],
                horizon="open", receipt_digest=pin(source()), currency="USD", price_basis="raw",
                available_at=STAMP)


class DailyBenchmarkTests(unittest.TestCase):
    def test_two_horizons_raw_no_day_credit(self):
        frozen = freeze_daily(source(), **ARGS)
        self.assertEqual(frozen["session"]["session_type"], "early_close")
        comparison = settle(frozen)
        self.assertTrue(comparison["mature"])
        self.assertFalse(comparison["eligible"] or frozen["eligible"])
        for key, end in (("open", 2), ("close", 5)):
            row = comparison["horizons"][key]
            x = 10000 * log(end / 4)
            self.assertAlmostEqual(row["actual_bps"], x)
            zero = row["zero_return"]
            self.assertAlmostEqual(zero["residual_bps"], x)
            self.assertAlmostEqual(zero["absolute_error_bps"], abs(x))
            self.assertAlmostEqual(zero["squared_error_bps2"], x*x)
            self.assertIsNone(zero["log_score"])
            for name in ("previous_volatility", "market_beta"):
                self.assertIsNone(row[name]["mean_bps"])
                self.assertIsNone(row[name]["residual_bps"])
                self.assertIn("MISSING_SIGMA", row[name]["issues"])

    def test_late_anchor_is_never_backfilled_in_plan(self):
        f = freeze_daily(source((22,)), **ARGS)
        self.assertIn("MISSING_PREVIOUS_CLOSE", f["issues"])
        self.assertIsNone(f["previous_close"])
        pending = settle(f, source())
        self.assertFalse(pending["mature"])
        self.assertIsNone(pending["horizons"]["close"]["actual_bps"])
        self.assertIn("MISSING_TARGET_BAR", pending["issues"])
        missing = settle(f, source((24,), END))
        self.assertFalse(missing["mature"])
        self.assertIn("MISSING_OUTCOME_ANCHOR", missing["issues"])
        completed = settle(f)
        self.assertIn("MISSING_PREVIOUS_CLOSE", completed["issues"])
        self.assertEqual(completed["previous_close"], 4)
        self.assertIsNone(f["previous_close"])
        self.assertFalse(completed["eligible"])

    def test_invalid_clocks_gaps_and_basis(self):
        for change in (dict(target="2026-12-25"), dict(as_of="2026-12-24T14:30:00Z"),
                       dict(calendar_available_at=END), dict(symbol="Z")):
            with self.assertRaises(ValueError):
                freeze_daily(source(), **dict(ARGS, **change))
        for receipt in (source((21, 23)), source((23, 22)), source((22, 23, 24)),
                        source(at=END), source((22, 22)), dict(source(), adjusted=True),
                        dict(source(), currency="EUR"), dict(source(), interval="1m")):
            with self.assertRaises(ValueError):
                freeze_daily(receipt, **ARGS)
        for field, value in (("volume", 0), ("close", 6), ("halt_status", "halted")):
            r = source()
            r["bars"][1][field] = value
            with self.assertRaises(ValueError):
                freeze_daily(r, **ARGS)

    def test_revised_anchor_and_future_outcome(self):
        f = freeze_daily(source(), **ARGS)
        revised = outcome()
        revised["bars"][0]["close"] = 3
        with self.assertRaisesRegex(ValueError, "PREVIOUS_BAR_REVISED"):
            settle(f, revised)
        for receipt in (source((23, 24), "2026-12-24T17:59:59Z"), dict(outcome(), symbol="Y"),
                        dict(outcome(), adjustment="splits"), source((22, 24), END)):
            with self.assertRaises(ValueError):
                settle(f, receipt)
        old_pin = pin(f)
        f["horizons"]["open"]["zero_return"]["sigma_bps"] = 1
        with self.assertRaisesRegex(ValueError, "FROZEN_CHANGED"):
            reconcile_daily(f, outcome(), as_of=END, frozen_sha256=old_pin)

    def test_same_receipt_identity_requires_same_content(self):
        original = source()
        f = freeze_daily(original, **ARGS)
        self.assertFalse(settle(f, original)["mature"])
        mixed = dict(outcome(), receipt_id=original["receipt_id"])
        for substituted in (mixed, dict(original, request_seconds=0.1)):
            with self.assertRaisesRegex(ValueError, "RECEIPT_CONFLICT"):
                settle(f, substituted)

    def test_reviewed_sigma_only(self):
        sigma = dict(scope(), kind="sigma_bps", benchmark="previous_volatility", value=21)
        def inputs(s):
            return dict(sigmas={"open": {"previous_volatility": s}}, verified_inputs={pin(s)})
        f = freeze_daily(source(), **ARGS, **inputs(sigma))
        r = settle(f)["horizons"]
        self.assertIsNotNone(r["open"]["previous_volatility"]["log_score"])
        self.assertIsNone(r["close"]["previous_volatility"]["log_score"])
        self.assertIsNone(r["open"]["zero_return"]["log_score"])
        for bad in (dict(value=0), dict(value=True), dict(available_at=END),
                    dict(horizon="close"), dict(benchmark="zero_return")):
            with self.assertRaises(ValueError):
                freeze_daily(source(), **ARGS, **inputs(dict(sigma, **bad)))
        with self.assertRaisesRegex(ValueError, "UNREVIEWED_CONTROL"):
            freeze_daily(source(), **ARGS, sigmas=inputs(sigma)["sigmas"])

    def test_no_realized_market_substitution(self):
        market = source(symbol="SPY")
        evidence = dict(scope(), proxy="SPY", market_digest=pin(market),
                        kind="preopen_market_forecast", beta=1.1, expected_market_bps=10)
        def inputs(e):
            return dict(market=market, market_forecast={"open": e}, verified_inputs={pin(e)})
        f = freeze_daily(source(), **ARGS, **inputs(evidence))
        self.assertEqual(f["horizons"]["open"]["market_beta"]["mean_bps"], 11)
        self.assertIsNone(f["horizons"]["close"]["market_beta"]["mean_bps"])
        self.assertIsNone(settle(f)["horizons"]["open"]["market_beta"]["log_score"])
        short = source((23,), symbol="SPY")
        change = dict(inputs(dict(evidence, market_digest=pin(short))), market=short)
        with self.assertRaisesRegex(ValueError, "UNALIGNED_MARKET_HISTORY"):
            freeze_daily(source(), **ARGS, **change)
        for bad in (dict(available_at=END), dict(kind="realized"), dict(proxy="INDEX"),
                    dict(market_digest="wrong")):
            with self.assertRaises(ValueError):
                freeze_daily(source(), **ARGS, **inputs(dict(evidence, **bad)))
