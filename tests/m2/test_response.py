"""Scalar checks of stage 2 guards. No fabricated historical observations."""
import unittest

from trading_system.core import instant
from trading_system.response import (
    _age, _check_tail, _endpoints, _point_counts, _segment, history_weight,
)


class ResponseChecks(unittest.TestCase):
    def test_stale_weight_anchor(self):
        cutoff = instant("2000-01-03T23:59:00-05:00")
        _check_tail("2000-01-04", (), cutoff)
        with self.assertRaisesRegex(ValueError, "STALE_CALENDAR"):
            _check_tail("2000-01-03", (), cutoff)

    def test_day_zero_and_ten(self):
        order = dict(zip("abcdefghijk", range(11)))
        _age(order, "a", "a", 0)
        _age(order, "a", "k", 10)
        for end, k in (("a", 1), ("k", 11), ("x", 1), ("a", False)):
            with self.assertRaises(ValueError):
                _age(order, "a", end, k)

    def test_no_imputation(self):
        self.assertEqual(_point_counts({0: {"a"}, 10: {"a", "b"}}), (1,) + (0,) * 9 + (2,))
        for state in ("unobservable", "not_applicable"):
            self.assertIsNone(_segment({"state": state}, None))
            with self.assertRaises(ValueError):
                _segment({"state": state, "residual_bps": 0}, None)

    def test_half_life_is_explicit(self):
        self.assertEqual(history_weight(0, 63), 1)
        self.assertEqual(history_weight(252, 252), 0.5)
        for age, half in ((-1, 63), (1, None), (1, 62), (1, 757), (True, 63)):
            with self.assertRaises(ValueError):
                history_weight(age, half)

    def test_delayed_revision_and_wrong_endpoints(self):
        bounds = dict(opening=1, closing=5, previous=0)
        _endpoints("overnight", (0, 1), **bounds, partial=False, usable=1)
        _endpoints("intraday", (3, 5), **bounds, partial=True, usable=2)
        for side, span, partial, usable in (("overnight", (0, 1), False, 2),
                                            ("overnight", (0, 1), True, 0),
                                            ("intraday", (2, 5), True, 2),
                                            ("intraday", (1, 4), False, 0)):
            with self.assertRaises(ValueError):
                _endpoints(side, span, **bounds, partial=partial, usable=usable)
