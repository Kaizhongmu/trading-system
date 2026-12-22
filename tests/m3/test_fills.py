"""Execution boundaries using duration and scalar identities only."""
from datetime import timedelta
import unittest

from trading_system.fills import _cost_pair, _first_pair, _quantiles, execution
from trading_system.slots import HORIZON


class FillChecks(unittest.TestCase):
    def test_delay_shifts_exit_not_forecast_target(self):
        slot = timedelta()
        issued = timedelta(seconds=1)
        entry = issued + timedelta(microseconds=1)
        close = entry + HORIZON
        times = [slot, entry, slot + HORIZON, close]
        self.assertEqual(_first_pair(times, issued, close), ((1, 3), None))
        self.assertEqual(_first_pair(times, issued, slot + HORIZON), (None, "NO_REGULAR_EXIT"))

    def test_no_assumed_time_priority(self):
        self.assertEqual(_first_pair([0, 1], 1, 2), (None, "AMBIGUOUS_ENTRY_ORDER"))
        self.assertEqual(_first_pair([], 0, 1), (None, "NO_REGULAR_ENTRY"))
        self.assertEqual(_first_pair([2], 0, 1), (None, "NO_REGULAR_ENTRY"))

    def test_explicit_quantile_policy(self):
        self.assertEqual(_quantiles([1, 2, 3, 4], "nearest_rank"), (2.5, 3))
        self.assertEqual(_quantiles([1, 2, 3, 4], "linear"), (2.5, 3.25))
        self.assertEqual(_quantiles([1], "linear"), (1, 1))
        for values, policy in (([1], None), ([], "linear"), ([-1], "linear")):
            with self.assertRaises(ValueError):
                _quantiles(values, policy)

    def test_no_self_authorized_execution_or_missing_stress(self):
        with self.assertRaisesRegex(ValueError, "COST_PAIR"):
            _cost_pair([], None, None, None, None, None)
        with self.assertRaisesRegex(ValueError, "EXECUTION_BINDING"):
            execution({}, session={}, tape={}, costs=[], samples=[], time_bucket="",
                      p75_method=None, as_of="", verified_digest=None)
