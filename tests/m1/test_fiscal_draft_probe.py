"""Exercise real locator and routing logic without completing any company row."""
from unittest import TestCase

if __package__:
    from .fiscal_draft_probe import compare
else:
    from fiscal_draft_probe import compare


class DraftPaths(TestCase):
    def test_equal_original_and_evidence_visits_despite_different_selection_sizes(self):
        for size in (16, 32):
            with self.subTest(selected=size):
                result = compare(size)
                self.assertIs(result["matches"], True)
                self.assertEqual((result["inputs"], result["quarters"], result["originals"]),
                                 (size, 4, 1))
                self.assertEqual(result["locator_components"], 14 * size)
                for path in ("ordinary", "routed"):
                    c = result[path]
                    self.assertEqual((c["read"], c["extract"], c["extract_cells"], c["extract_ends"]),
                                     (1, 1, 32, 1))
                    self.assertEqual((c["proof"], c["proof_cells"], c["proof_ends"]), (1, 32, 1))
                for sheet in ("plan", "review"):
                    self.assertNotIn(sheet, result["ordinary"])
                    c = result["routed"]
                    self.assertEqual((c[sheet], c[sheet + "_metrics"], c[sheet + "_primaries"]),
                                     (1, size, 4))

    def test_swapping_two_valid_physical_positions_invalidates_the_issued_copy(self):
        for size in (16, 32):
            with self.subTest(selected=size):
                self.assertIs(compare(size, swap=True)["matches"], False)
