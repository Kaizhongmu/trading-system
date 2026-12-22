"""Opaque relationship keys and numerical invariants, no business fixtures."""
import unittest

from trading_system.cohort import Panel, _combine, _moments, _window, group_members, review_digest
from trading_system.core import validate


class Membership(unittest.TestCase):
    def group(self, *rows, **choices):
        return group_members(rows, category_id="g", representatives=choices)

    def test_single_primary_and_exclusions(self):
        r = "i", "a", "regular", "g", "halted"
        members, excluded = self.group(r, r, ("j", "b", "start", "g", "active"),
                                       ("k", None, "benchmark", "g", "unlisted"),
                                       ("l", "c", "regular", "h", "active"))
        self.assertEqual(members, (("a", "halted"),))
        self.assertEqual(set(excluded), {("b", "START"), ("k", "BENCHMARK"),
                                         ("c", "OTHER_PRIMARY")})

    def test_multiple_classes_are_not_independent_names(self):
        first = "i", "a", "regular", "g", "active"
        second = "i", "b", "regular", "g", "active"
        with self.assertRaisesRegex(ValueError, "SHARE_CLASS_REQUIRED"):
            self.group(first, second)
        self.assertEqual(self.group(first, second, i="b"),
                         ((("b", "active"),), (("a", "OTHER_SHARE_CLASS"),)))
        for conflict in [("j", "a", "regular", "g", "active"),
                         ("i", "c", "regular", "h", "active")]:
            with self.assertRaises(ValueError):
                self.group(first, conflict)

    def test_no_unapproved_default_input(self):
        with self.assertRaisesRegex(ValueError, "MISSING_EXCHANGE"):
            _window([], {"NYSE"}, None, 21)
        with self.assertRaisesRegex(ValueError, "SCHEMA_predictions.cohort"):
            validate("predictions.cohort", {})


class IndependentDays(unittest.TestCase):
    def test_change_requires_distinct_review_even_with_same_refs(self):
        panel = Panel("", "", "", "", (), (), (), (), ())
        def binding(value=0, segment="overnight", ddof=1):
            return review_digest(value, panel=panel, weights={}, segment=segment,
                                 variance_ddof=ddof)
        self.assertEqual(len({binding(), binding(1), binding(segment="intraday"),
                              binding(ddof=0)}), 4)

    def test_weighted_day_once_without_gap_reweighting(self):
        one = (1, "a", (1, 2, 3))
        two = (1, "b", (3, 2, 3))
        three = (2, "a", (2, 3, 4))
        full, missing = _combine((1, 2, 3), ("a", "b"), {"a": .25, "b": .75},
                                 [one, two, three])
        self.assertEqual(full, {1: (2.5, 2, 3)})
        self.assertEqual(missing, {2: ("b",), 3: ("a", "b")})

    def test_no_added_day_or_displaced_factor(self):
        one = (1, "a", (1, 2, 3))
        for bad in [one, (1, "b", (1, 3, 2)), (2, "a", (1, 2, 3)),
                    (1, "b", (True, 2, 3)), (1, "b", (float("inf"), 2, 3))]:
            with self.assertRaises(ValueError):
                _combine((1,), ("a", "b"), {"a": .5, "b": .5}, [one, bad])
        for weights in [{}, {"a": 1}, {"a": True, "b": 0}, {"a": .4, "b": .5}]:
            with self.assertRaises(ValueError):
                _combine((1,), ("a", "b"), weights, ())

    def test_cross_products_and_explicit_variance_only(self):
        x = ((1, 1, 2), (3, 3, 0))
        self.assertIsNone(_moments((), 0)["mean_bps"])
        self.assertIsNone(_moments(x, None)["volatility_bps"])
        self.assertIsNone(_moments(x[:1], 1)["variance_bps2"])
        self.assertEqual(_moments(x, 0)["volatility_bps"], 1)
        result = _moments(x, 1)
        self.assertEqual(result["mean_bps"], 2)
        self.assertEqual(result["variance_bps2"], 2)
        self.assertEqual(result["centered_bps2"][0], (2, 2, -2))
        for invalid in [True, -1, 1.5]:
            with self.assertRaises(ValueError):
                _moments(x, invalid)
