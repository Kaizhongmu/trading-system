"""Rejection branch tests only. No prices, quotes, watchlist or model."""
import unittest

from trading_system.costs import cost_display
from trading_system.health import Guard, Signal, stopped
from trading_system.realtime import _aligned, _values
from trading_system.kernel import FrozenWeights
from trading_system.core import canonical, decode, instant


class Safety(unittest.TestCase):
    t = "2026-11-27T12:54:00-05:00"
    u = "2026-11-27T12:54:10-05:00"
    s = Signal("i", "2026-11-27", 2, t, "quality")

    def setUp(self):
        self.guard = Guard({})
        self.health = {k: dict(status="READY", end=self.t, available_at=self.u)
                       for k in ("equity", "market", "sector")}
        self.args = dict(at=self.u, health=self.health, halted=False, warm=True, within_window=True)

    def test_cost_equality_and_unknown(self):
        for side in (1, -1):
            for ratio in (0.9, 1):
                self.assertEqual(cost_display(side * ratio, 1, "x")["direction"], "NONE")
            self.assertEqual(cost_display(side, None, None)["outcome"], "UNKNOWN")
            self.assertEqual(cost_display(side, 0, "x")["direction"], "UP" if side > 0 else "DOWN")

    def test_halt_and_warmup_clear_display(self):
        self.assertIsNone(self.guard.inspect(self.s, **self.args))
        for flag, value in (("halted", True), ("warm", False), ("within_window", False)):
            msg = self.guard.inspect(self.s, **dict(self.args, **{flag: value}))
            self.assertEqual(msg["kind"], "NO_PREDICTION")
            self.assertNotIn("p_up", msg)
            self.assertNotIn("r_hat_bps", msg)
            self.assertFalse(self.guard.snapshot())

    def test_index_fault_latched_after_recovery(self):
        for source in ("market", "sector"):
            opened = dict(self.health)
            del opened[source]
            g = Guard({})
            msg = g.inspect(self.s, **dict(self.args, health=opened))
            self.assertEqual(msg["affected_scope"], "ALL")
            self.assertEqual(Guard(g.snapshot()).inspect(self.s, **self.args)["affected_scope"], "ALL")

    def test_equity_stale_is_local(self):
        self.health["equity"]["end"] = "2026-11-27T12:52:00-05:00"
        msg = self.guard.inspect(self.s, **self.args)
        self.assertEqual(msg["affected_scope"], "INSTRUMENT")
        self.assertIn("equity_STALE", msg["reason_codes"])
        self.assertIsNone(self.guard.snapshot()["global"])

    def test_multiscope_json_restart_never_clears_an_alarm(self):
        self.guard.inspect(self.s, **dict(self.args, health={}))
        restored = Guard(decode(canonical(self.guard.snapshot())))
        self.assertTrue(restored.snapshot()["instruments"]["i"])
        self.assertEqual(restored.inspect(self.s, **self.args)["affected_scope"], "ALL")
        with self.assertRaisesRegex(ValueError, "RESTORE"):
            Guard({"null": ["STALE"]})

    def test_late_microsecond_trips_and_cannot_republish(self):
        msg = self.guard.inspect(self.s, **dict(self.args, at="2026-11-27T12:54:10.000001-05:00"))
        self.assertIn("LATENCY", msg["reason_codes"])
        self.assertEqual(msg["affected_scope"], "INSTRUMENT")
        self.assertEqual(self.guard.inspect(self.s, **self.args)["kind"], "NO_PREDICTION")
        with self.assertRaises(ValueError):
            stopped(self.s, "2026-11-27T12:53:59-05:00", "STALE")

    def test_index_unavailable_by_deadline_trips_all(self):
        late = "2026-11-27T12:54:10.000001-05:00"
        self.health["market"]["available_at"] = late
        msg = self.guard.inspect(self.s, **dict(self.args, at=late))
        self.assertEqual(msg["affected_scope"], "ALL")
        self.assertIn("market_STALE", msg["reason_codes"])

    def test_malformed_index_is_a_global_stop(self):
        self.health["sector"] = "BAD"
        msg = self.guard.inspect(self.s, **self.args)
        self.assertEqual(msg["affected_scope"], "ALL")
        self.assertIn("sector_INVALID", msg["reason_codes"])

    def test_parameter_string_cannot_activate_continuous_factor(self):
        row = dict(source_bar_end=self.t, effective_from=self.t, factor_id="x",
                   value=dict(transform="WINSOR_Z", reference_ref="r", r02_decision_ref="d"))
        for refs, reason in (({"r"}, "R02_REFERENCE"), ({"r", "d"}, "R02_UNRESOLVED")):
            with self.assertRaisesRegex(ValueError, reason):
                _values([row], opening=instant("2026-11-27T09:30:00-05:00"),
                        end=instant(self.t), weights=FrozenWeights((("x", 1),)),
                        approved_refs=refs)

    def test_source_must_be_available_before_feature_freeze(self):
        f = dict(vars(self.s), prior_card_id="x", rule_version="r",
                 last_bar_start="2026-11-27T12:52:00-05:00", last_bar_end=self.t,
                 received_at=self.t, available_at=self.u)
        _aligned(self.s, f, "x", "r", instant(self.u), self.health)
        f["available_at"] = "2026-11-27T12:54:09.999999-05:00"
        with self.assertRaisesRegex(ValueError, "FUTURE_FEED"):
            _aligned(self.s, f, "x", "r", instant(self.u), self.health)
