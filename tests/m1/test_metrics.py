"""Scalar and contract probes only. No fabricated prices, votes, companies or label rows."""

import math
from pathlib import Path
from unittest import TestCase

from trading_system.core import instant
from trading_system.labels import (
    LabelStore, _check_fit_days, _event_days, _first_eligible, _segment,
)
from trading_system.observations import (
    historical_match, log_bps, ma_distance, range_position, validate_observation, volume_ratio,
)


class NumericalBoundaries(TestCase):
    def test_log_units(self):
        self.assertEqual(log_bps(1, 1), 0)
        self.assertAlmostEqual(log_bps(1, math.e), 10000)
        self.assertAlmostEqual(log_bps(math.e, 1), -10000)

    def test_positions(self):
        self.assertEqual(range_position(1, 1, 2), 0)
        self.assertEqual(range_position(2, 1, 2), 1)
        self.assertIsNone(range_position(1, 1, 1))
        with self.assertRaises(ValueError):
            range_position(2, 1, 1)

    def test_bad_numbers(self):
        for bad in (False, 0, -1, math.nan, math.inf):
            with self.assertRaises(ValueError):
                log_bps(1, bad)
            with self.assertRaises(ValueError):
                range_position(1, bad, 2)
        for bad in (True, -1, math.nan, math.inf):
            with self.assertRaises(ValueError):
                volume_ratio(bad, [1] * 20)
            with self.assertRaises(ValueError):
                ma_distance([1] * 20, bad)

    def test_fixed_windows_never_impute(self):
        for values in ([], [1] * 19, [1] * 19 + [None]):
            self.assertIsNone(volume_ratio(1, values))
            self.assertIsNone(ma_distance(values, 1))
        self.assertIsNone(volume_ratio(1, [0] * 20))
        self.assertEqual(volume_ratio(0, [1] * 20), 0)
        self.assertEqual(volume_ratio(2, [1] * 20), 2)
        self.assertIsNone(ma_distance([1] * 20, None))
        self.assertIsNone(ma_distance([1] * 20, 0))
        self.assertEqual(ma_distance([1] * 20, 1), 0)
        self.assertAlmostEqual(ma_distance([1] * 19 + [2], 0.5), 0.95)
        with self.assertRaises(ValueError):
            volume_ratio(1, [1] * 21)
        with self.assertRaises(ValueError):
            ma_distance([1] * 21, 1)


class InferenceBoundaries(TestCase):
    def match(self, count, **kwargs):
        return historical_match(count, matching_rule_ref="matching_rule_ref",
                                sample_set_ref="sample_set_ref", **kwargs)

    def test_empty_and_weak(self):
        self.assertEqual(self.match(0)["mode"], "none")
        with self.assertRaises(ValueError):
            self.match(0, summary="summary")
        for count in (1, 2):
            self.assertEqual(self.match(count)["mode"], "weak")
            with self.assertRaises(ValueError):
                self.match(count, summary="summary", confidence=0)

    def test_evidence_required(self):
        self.assertEqual(self.match(3)["mode"], "none")
        for confidence in (0, 1):
            self.assertEqual(self.match(3, summary="summary", confidence=confidence)["mode"],
                             "inference")
        for confidence in (-1, 2, True, math.nan, None):
            with self.assertRaises(ValueError):
                self.match(3, summary="summary", confidence=confidence)
        for count in (True, -1, 0.5):
            with self.assertRaises(ValueError):
                self.match(count)
        with self.assertRaises(ValueError):
            historical_match(1, matching_rule_ref="matching_rule_ref")


class LabelBoundaries(TestCase):
    def test_regular_eligible_only(self):
        from trading_system.labels import _check_eligibility
        _check_eligibility("regular", True)
        for args in [("start", True), ("regular", False), ("regular", 1), ("start", False)]:
            with self.assertRaises(ValueError):
                _check_eligibility(*args)
    def test_trading_indices(self):
        dates = tuple(range(20))
        self.assertEqual(_event_days(dates, 3), (3, tuple(range(3, 14))))
        self.assertEqual(_event_days(dates, 19), (19, (19,)))
        with self.assertRaises(ValueError):
            _event_days(dates, 20)

    def test_beta_window(self):
        days = tuple(range(63))
        eligible = days[-60:]
        _check_fit_days(days, eligible, ())
        _check_fit_days(days, eligible[1:], (eligible[0],))
        for prior, fit, excluded in ((days[:59], eligible, ()), (days, eligible, (3,)),
                                     (days, eligible, (2,)), (days, eligible[:-1], ()),
                                     (days, eligible[1:], (3, 3))):
            with self.assertRaises(ValueError):
                _check_fit_days(prior, fit, excluded)

    def test_strict_after_signal(self):
        # C03 clocks, used as scalar bounds only. No trade or outcome is asserted.
        a, b, c, end = [instant("2026-11-27T" + t + ":00-05:00")
                        for t in ("12:54", "12:56", "12:58", "13:00")]
        self.assertEqual(_first_eligible([a, b, c], a, end, b), 2)
        self.assertIsNone(_first_eligible([a, b, c], a, end, end))
        for times in ([a, end], [a, a], [b, a]):
            with self.assertRaises(ValueError):
                _first_eligible(times, a, end, b)

    def test_gap_has_no_value(self):
        missing = _segment(None, None, None, "unobservable")
        self.assertEqual(missing["state"], "unobservable")
        self.assertIsNone(missing["residual_bps"])
        with self.assertRaises(ValueError):
            _segment(None, None, None, None)

    def test_idempotence_and_atomicity(self):
        # Use schema bytes as opaque SQL inputs only, never as training samples.
        contracts = Path(__file__).resolve().parents[2] / "contracts" / "news"
        a = (contracts / "label.schema.json").read_bytes()
        b = (contracts / "event.schema.json").read_bytes()
        store, other = LabelStore(), LabelStore()
        self.addCleanup(store.close)
        self.addCleanup(other.close)
        key = ("event_id", "instrument_id", 1, 0, "backfill_version")
        next_key = (*key[:3], 1, key[-1])
        self.assertEqual(store._write([(key, a)]), 1)
        self.assertEqual(store._write([(key, a)]), 0)
        self.assertEqual(other._write([(key, b)]), 1)
        with self.assertRaises(ValueError):
            store._write([(next_key, a), (key, b)])
        self.assertEqual(store._write([(next_key, b), (key, a)]), 1)

    def test_no_cross_lane(self):
        store = LabelStore()
        self.addCleanup(store.close)
        with self.assertRaises(ValueError):
            store.backfill({}, sessions=(), as_of="", beta=None, prices=(), backfill_version="")
        with self.assertRaises(ValueError):
            validate_observation({"residual_bps": None}, sessions=(), evidence_ready={})
        package = Path(__file__).resolve().parents[2] / "src" / "trading_system"
        self.assertNotIn(".labels", (package / "observations.py").read_text())
