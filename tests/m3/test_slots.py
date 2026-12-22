"""Clock probes and deterministic algebra only."""
from datetime import timedelta
from math import sqrt
import unittest

from trading_system.core import instant
from trading_system.slots import (
    Window, _clock_plan, latency_status, next_slot, step, variance_table,
)
from trading_system.prior import variance_shares
from trading_system.kernel import diagnostics, gate_branch, lookup, mix
from trading_system.flow import choose_flow, event_delta, tick_sign


class Clock(unittest.TestCase):
    opening, close = "2026-11-27T09:30:00-05:00", "2026-11-27T13:00:00-05:00"

    def test_c03_full_six_minutes(self):
        for n in (1, 2, 3, 6):
            times = list(_clock_plan(self.opening, self.close, n))
            self.assertEqual(times[-1], instant("2026-11-27T12:54:00-05:00"))
            self.assertEqual(len(times), 204 // n)
        for n in (True, -2, 0, 4, 5, 1.5):
            with self.assertRaises(ValueError):
                step(n)

    def test_across_two_buckets(self):
        shares = variance_shares(self.opening, self.close, (1, 2, 1, 1, 1, 1, 1))
        table = variance_table(open_at=self.opening, close_at=self.close,
                               slot_minutes=2, shares=shares, sigma_day_bps=1)
        cross = table[instant("2026-11-27T09:58:00-05:00")]
        self.assertAlmostEqual(cross.fraction, 10 / (240 - 28))
        self.assertAlmostEqual(cross.sigma_bps, sqrt(10 / 240))
        self.assertEqual(table[max(table)].fraction, 1)
        self.assertNotIn(instant("2026-11-27T12:56:00-05:00"), table)

    def test_zero_window_never_emits(self):
        table = variance_table(open_at=self.opening, close_at=self.close, slot_minutes=2,
                               shares=variance_shares(self.opening, self.close, (1,) + (0,) * 6),
                               sigma_day_bps=1)
        self.assertLess(max(table), instant("2026-11-27T10:00:00-05:00"))

    def test_ready_and_cancel(self):
        for micros, result in ((10_000_000, "READY"), (10_000_001, "STOP"),
                               (19_999_999, "STOP"), (20_000_000, "CANCEL")):
            self.assertEqual(latency_status(timedelta(microseconds=micros)), result)
        t = instant(self.opening)
        self.assertEqual(next_slot(t + step(2), t, 2), t + 2 * step(2))


class Arithmetic(unittest.TestCase):
    def test_design_d170(self):
        weights = mix(dict(trend=0.5, range_bound=0.3, event=0.2),
                      dict(trend={"x": 2}, range_bound={"x": 0}, event={"x": -1}))
        w = Window("", "", 0.05, 10, 5)
        args = dict(mu_id_bps=100, r_sofar_bps=60, weights=weights, g=1.5, factors={"x": 2})
        result = diagnostics(w, **args)
        self.assertEqual(result["drift_bps"], 2)
        self.assertAlmostEqual(result["r_hat_bps"], 4.4)
        self.assertGreater(result["p_up"], 0.5)
        self.assertEqual(diagnostics(w, **dict(args, r_sofar_bps=300))["drift_bps"], -5)
        with self.assertRaises(ValueError):
            diagnostics(w, **dict(args, factors={}))

    def test_gate_boundaries_and_no_secret_defaults(self):
        def branch(p, news=False, q=0.5):
            return gate_branch(dict(zip(("trend", "range_bound", "event"), p)),
                               major_news=news, q_sigma=q, mu_id_bps=1, sigma_day_bps=2)
        self.assertEqual(branch((0.6, 0.2, 0.2)), "trend_strong")
        self.assertEqual(branch((0.6, 0.2, 0.2), True, 1), "event")
        self.assertEqual(branch((0.6, 0.2, 0.2), False, 0.9), "extreme")
        self.assertEqual(branch((0.4, 0.35, 0.25)), "no_dominant")
        self.assertEqual(branch((0.4, 0.36, 0.24)), "unclassified")
        self.assertEqual(lookup({}, "event", validated=True, beats_unit=False)[1], 1)
        for value, expected in ((0, 0.5), (1, 1), (3, 2)):
            self.assertEqual(lookup({"event": value}, "event", validated=True,
                                    beats_unit=True)[1], expected)
        for valid in (False, True):
            with self.assertRaises(ValueError):
                lookup({}, "event", validated=valid, beats_unit=True)

    def test_best_price_event_terms(self):
        for i, bid in enumerate((1, 2, 3)):
            for j, ask in enumerate((4, 5, 6)):
                self.assertEqual(event_delta((2, 1, 5, 2), (bid, 4, ask, 5)),
                                 (-1, 3, 4)[i] + (-5, -3, 2)[j])
        self.assertIsNone(tick_sign(1, 1, None))
        self.assertEqual(tick_sign(1, 1, -1), -1)
        self.assertEqual(tick_sign(1, 2, -1), 1)

    def test_absent_flow_remains_missing(self):
        t = "2000-01-01T00:00:00Z"
        result = choose_flow(slot_end=t, slot_minutes=2, frozen_at=t, valid_from=t,
                             instrument_id="i", quotes=(), trades=(), manifests={})
        self.assertEqual(result["ofi_mode"], "MISSING")
        self.assertIsNone(result["value"])
