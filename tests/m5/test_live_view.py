"""Clock, scalar and failure boundaries only. No test portfolio or forecast."""
from datetime import timedelta
from math import erfc, expm1, sqrt
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from trading_system.core import instant
from trading_system.costs import cost_display
from trading_system.kernel import diagnostics, FrozenWeights
from trading_system.live_view import (
    _arithmetic, _audit_cost, _feature_clock, _freshness, _latency, _scope, _slot, _status,
    _tail, project, unavailable,
)


class LiveBoundaries(unittest.TestCase):
    def test_no_previous_snapshot_and_no_release_toggle(self):
        state = unavailable()
        self.assertEqual(state, dict(page="real_time", mode="unavailable", notices=[], rows=[],
                                    published_at=None, valid_until=None, list_version=None, status={}))
        state["rows"].append(None)
        self.assertEqual(unavailable()["rows"], [])
        opaque = SimpleNamespace(raw=b"opaque", envelope=b"opaque")
        with self.assertRaisesRegex(ValueError, "LIVE_BINDING"):
            project(as_of=None, view=opaque, packets={}, manifest={}, verified_digest=None)
        with self.assertRaises(TypeError):
            project(as_of=None, view=opaque, packets={}, manifest={}, verified_digest=None,
                    release=True)

    def test_late_stop_visible_only_in_its_grid_cell(self):
        start = instant("2000-01-01T09:30:00-05:00")
        close = start + timedelta(minutes=210)
        for minutes in (1, 2, 3, 6):
            size = timedelta(minutes=minutes)
            end = close - size
            late = end + timedelta(seconds=20)
            self.assertEqual(_slot(start, close, end, minutes, late, late), close)
            for invalid, issued, now in ((start, start, late), (end, start, late),
                                         (end, late, close), (end, late, end),
                                         (end + timedelta(seconds=1), late, late)):
                with self.assertRaisesRegex(ValueError, "LIVE_SLOT"):
                    _slot(start, close, invalid, minutes, issued, now)
            with self.assertRaisesRegex(ValueError, "LIVE_SLOT"):
                _slot(start, close, start + size, minutes, start + size, start + size * 2)

    def test_numeric_chain_deadline_and_declared_elapsed(self):
        start = instant("2000-01-01T00:00:00Z")
        limit = start + timedelta(seconds=10)
        extra = timedelta(microseconds=1)
        _latency(start, limit, limit, 10000)
        _latency(start, start + extra, limit, 0.001)
        for issued, public, ms in ((limit, limit + extra, 10000), (limit, limit, 9999),
                                   (start - extra, limit, 0), (limit, limit - extra, 10000)):
            with self.assertRaisesRegex(ValueError, "LIVE_LATENCY"):
                _latency(start, issued, public, ms)

    def test_aggregate_units_probability_and_clamp(self):
        _arithmetic(0, [1, -1], 1, 0, 0, 0.5)
        _arithmetic(1, [1], 2, 2, 100 * expm1(2 / 10000), 0.5 * erfc(-1 / sqrt(2)))
        for args in [(0, [], 1, 0, 0, 0.5), (1, [-1], 1, 0, 0, 0.5),
                     (0, [1], 1, 0, 0, 0.5), (0, [0], 1, 0, 1, 0.5),
                     (0, [0], 1, 0, 0, 0.6), (0, [0], 0, 0, 0, 0.5)]:
            with self.assertRaisesRegex(ValueError, "LIVE_ARITHMETIC"):
                _arithmetic(*args)

    def test_direct_kernel_scalar_parity(self):
        # Only the arithmetic kernel. No forecast, security, market input or receipt.
        window = SimpleNamespace(fraction=0.5, sigma_bps=2, cap_bps=1)
        values = diagnostics(window, mu_id_bps=-3, r_sofar_bps=0,
                             weights=FrozenWeights((("x", 1), ("y", -1))),
                             g=1.5, factors={"x": 0.125, "y": 0.5})
        _arithmetic(values["drift_bps"], [r["contribution_bps"] for r in values["contributions"]],
                    values["sigma_6min_bps"], values["r_hat_bps"], values["r_hat_percent"],
                    values["p_up"])

    def test_feature_freeze_before_issuance_and_et_day(self):
        clock = dict(slot_end="2000-01-02T00:00:00Z", last_bar_start="2000-01-01T18:58:00-05:00",
                     last_bar_end="2000-01-01T19:00:00-05:00", received_at="2000-01-02T00:00:01Z",
                     available_at="2000-01-02T00:00:02Z")
        end, issued = instant(clock["slot_end"]), instant("2000-01-02T00:00:03Z")
        freeze = _feature_clock(clock, end, issued, 2, "2000-01-01")
        self.assertEqual(freeze, instant(clock["available_at"]))
        for key, bad in (("last_bar_start", clock["slot_end"]), ("last_bar_end", clock["received_at"]),
                         ("available_at", clock["slot_end"]), ("received_at", issued.isoformat()),
                         ("available_at", "2000-01-02T00:00:03.000001Z")):
            with self.assertRaisesRegex(ValueError, "LIVE_FEATURE_CLOCK"):
                _feature_clock(dict(clock, **{key: bad}), end, issued, 2, "2000-01-01")
        with self.assertRaisesRegex(ValueError, "LIVE_FEATURE_CLOCK"):
            _feature_clock(clock, end, issued, 2, "2000-01-02")

    def test_daily_age_and_missing_feed_evidence(self):
        t = instant("2000-01-01T00:00:00Z")
        frozen = t + timedelta(seconds=1)
        names = ("equity", "sector", "market")
        health = {name: dict(status="READY", end=t.isoformat(), available_at=frozen.isoformat())
                  for name in names}
        for age in (0, 1, None):
            _freshness(age, health, t, frozen, 2)
            with self.assertRaisesRegex(ValueError, "LIVE_HEALTH"):
                _freshness(age, None, t, frozen, 2)
            for name in names:
                missing = dict(health)
                item = missing.pop(name)
                late = dict(item, available_at=(frozen + timedelta(microseconds=1)).isoformat())
                for invalid in (missing, {**missing, name: late}):
                    with self.assertRaisesRegex(ValueError, "LIVE_HEALTH"):
                        _freshness(age, invalid, t, frozen, 2)
        for age, health in ((None, None), (None, {}), (1.001, None), (0, {})):
            with self.assertRaisesRegex(ValueError, "LIVE_(AGE|HEALTH)"):
                _freshness(age, health, t, t, 2)

    def test_absent_cost_or_exact_coverage_and_frozen_cutoff(self):
        unknown = cost_display(1, None, None)
        _audit_cost(unknown, 1, None, {}, set())
        with self.assertRaisesRegex(ValueError, "LIVE_COST"):
            _audit_cost(dict(unknown, direction="UP"), 1, None, {}, set())
        # Opaque input for a call-boundary check only. No quote or trade sample.
        t = "2000-01-01T00:00:00Z"
        receipt = dict(available_at=t, effective_from=t, valid_until=None, payload_ref="r")
        proof = dict(cost_ref="r", cost=dict(as_of=t), prior_ref="a", feature_ref="b",
                     cost_receipt=receipt,
                     available_at="2000-01-01T00:00:00Z", time_bucket="k")
        with patch("trading_system.live_view.checked_cost", return_value=1) as checker:
            _audit_cost(cost_display(1, 1, "r"), 1, None, proof, {"r"})
            self.assertEqual(checker.call_args.kwargs["as_of"], proof["available_at"])
            with self.assertRaisesRegex(ValueError, "LIVE_COST_REF"):
                _audit_cost(unknown, 1, None, proof, set())
            late = "2000-01-01T00:00:00.000001Z"
            for override in (dict(available_at=late), dict(effective_from=late),
                             dict(valid_until=t), dict(payload_ref="another")):
                with self.assertRaisesRegex(ValueError, "LIVE_COST_CLOCK"):
                    _audit_cost(unknown, 1, None, dict(proof, cost_receipt=receipt | override), {"r"})

    def test_index_failure_never_local(self):
        _scope(["equity_STALE"], "INSTRUMENT")
        for code in ("market_STALE", "sector_UNAVAILABLE"):
            _scope([code], "ALL")
            with self.assertRaisesRegex(ValueError, "LIVE_GLOBAL_FAULT"):
                _scope([code], "INSTRUMENT")
        with self.assertRaisesRegex(ValueError, "LIVE_CODE"):
            _scope(["x=1"], "ALL")

    def test_early_close_uses_real_six_minute_end(self):
        close = instant("2026-11-27T13:00:00-05:00")
        full, tail = close - timedelta(minutes=6), close - timedelta(minutes=2)
        _tail(full, close, ["WARMING"])
        _tail(tail, close, ["INCOMPLETE_HORIZON"])
        for t, fault in ((full, "INCOMPLETE_HORIZON"), (tail, "WARMING")):
            with self.assertRaisesRegex(ValueError, "LIVE_TAIL"):
                _tail(t, close, [fault])

    def test_local_fault_never_broadcast(self):
        for code in ("equity_STALE", "EQUITY_UNAVAILABLE", "WARMING", "HALTED"):
            _scope([code], "INSTRUMENT")
            with self.assertRaisesRegex(ValueError, "LIVE_LOCAL_FAULT"):
                _scope(["CIRCUIT_OPEN", code], "ALL")

    def test_shadow_duration_requires_specific_provenance(self):
        fields = dict(h_state="h", g_state="g", mature_event_days=0, shadow_days=0, report_id="r")
        for pin in (None, "", "s"):
            self.assertEqual(_status(fields, pin), dict(h="h", g="g", event_days=0))
        self.assertEqual(_status(fields, "r"), dict(h="h", g="g", event_days=0, factor_days=0))
        with self.assertRaisesRegex(ValueError, "LIVE_STATUS"):
            _status(dict(fields, g_state="x=1"), None)
