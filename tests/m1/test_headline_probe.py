"""Cross-screen review grouping compared with a pairwise reference on opaque tokens."""
from itertools import product
from unittest import TestCase

if __package__:
    from .headline_probe import A, B, OTHER_VERSION, NO_VERSION, compare, probe
else:
    from headline_probe import A, B, OTHER_VERSION, NO_VERSION, compare, probe


class HeadlineProbe(TestCase):
    def test_scope_version_and_first_occurrence_order(self):
        screens = (
            ("p", "q", "s", (A, B, NO_VERSION, OTHER_VERSION, A)),
            ("p", "q", "s", (B, A, OTHER_VERSION, OTHER_VERSION, NO_VERSION)),
            ("p", "Q", "s", (A,)),
            ("p", "q", "t", (A,)),
        )
        _, groups, conflicts = compare(screens, frozenset({A}))
        self.assertEqual(conflicts, [])
        self.assertEqual(groups, [
            [(0, 0), (0, 4), (1, 1)], [(0, 1)], [(0, 2)], [(0, 3)],
            [(1, 0)], [(1, 2), (1, 3)], [(1, 4)], [(2, 0)], [(3, 0)],
        ])

    def test_last_screen_conflict_freezes_previously_verified_aliases(self):
        screens = (
            ("p", "q", "s", (A, A, OTHER_VERSION, NO_VERSION)),
            ("p", "q", "s", (A, NO_VERSION)),
            ("r", "q", "s", (("r", "i", "i", "v"), ("r", "h", "a", None),
                             ("p", "other", "a", "v"))),
        )
        counts, groups, conflicts = compare(screens, frozenset({A, OTHER_VERSION}))
        self.assertEqual(counts["outside_positions"], 1)
        self.assertEqual(conflicts, [(0, 0), (0, 1), (0, 3), (1, 0), (1, 1), (2, 1)])
        self.assertEqual(groups, [[(0, 2)], [(2, 0)]])

    def test_all_short_sequences_against_independent_reference(self):
        choices = (A, B, OTHER_VERSION, NO_VERSION, ("p", "H", "a", "v"),
                   ("r", "h", "a", "v"), ("p", "x", "a", None))
        for first, middle, last in product(choices, repeat=3):
            screens = (("p", "q", "s", (first, A, middle)), ("p", "q", "s", (B, last)))
            for proofs in (frozenset(), frozenset({A})):
                compare(screens, proofs)

    def test_count_only_redundant_review_work_for_the_same_positions(self):
        rows = probe()
        self.assertEqual([row["verified_versions"] for row in rows], [0, 1, 3])
        self.assertEqual([row["review_groups"] for row in rows], [17, 16, 14])
        for row in rows:
            self.assertEqual(row["screens"], row["complete_scans"])
            self.assertEqual(row["card_visits"], 34)
            self.assertEqual(row["in_scope_positions"], 30)
            self.assertEqual(row["conflict_positions"], 9)
            self.assertEqual(row["reviewable_positions"], 21)
