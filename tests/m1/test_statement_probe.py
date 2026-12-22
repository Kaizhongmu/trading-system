"""Anonymous whole-batch cell matching and request-order regression."""
from dataclasses import replace
from unittest import TestCase

if __package__:
    from .statement_probe import KEY, Q2, WANTED, compare
else:
    from statement_probe import KEY, Q2, WANTED, compare


class StatementProbe(TestCase):
    def test_periods_units_gaps_and_last_duplicate(self):
        counts, positions = compare()
        self.assertEqual(positions, ((2,), (5,), (0, 9), (7,), (0, 9), (3,), (6,), ()))
        self.assertEqual((counts["requests"], counts["missing"], counts["ambiguous"]), (8, 1, 2))
        for side, passes, visits in (("baseline", 8, 80), ("indexed", 1, 10)):
            self.assertEqual(counts[side], dict(reads=1, extractions=1, traversals=passes,
                                                completed=passes, cell_visits=visits))

    def test_request_order_and_aliases_are_preserved(self):
        self.assertEqual(compare(WANTED[::-1])[1],
                         ((), (6,), (3,), (0, 9), (7,), (0, 9), (5,), (2,)))
        self.assertEqual(compare((Q2, Q2, Q2))[1], ((0, 9),) * 3)

    def test_populated_table_without_an_exact_hit_retains_every_gap(self):
        keys = (replace(KEY, unit="other"), replace(Q2, column_ref="c3"))
        counts, matches = compare(keys)
        self.assertEqual((matches, counts["missing"]), (((), ()), 2))
