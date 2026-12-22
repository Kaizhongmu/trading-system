"""Anonymized source-clock and complete ordered-stream checks."""
import unittest

if __package__:
    from .seal_probe import compare
else:
    from seal_probe import compare


class FieldSealPaths(unittest.TestCase):
    def _pair(self, case, n=2):
        pair = compare(case)
        for run in pair.values():
            self.assertEqual((run["read"], run["extract"], run["end"], run["row"]), (n, n, n, n * 4))
        self.assertEqual(pair["original"]["early"], "FIELD_PENDING")
        return pair["original"], pair["sealed"]

    def test_short_window_returns_the_exact_existing_manifest(self):
        before, after = self._pair("short")
        self.assertEqual(after["seals"], ["sealed", "sealed"])
        for run in (before, after):
            self.assertEqual((run["status"], run["positions"], run["originals"]),
                             ("complete", (0, 1), 2))

    def test_staggered_sources_never_revisit_the_earlier_original(self):
        before, after = self._pair("staggered")
        self.assertEqual((before["status"], before["positions"]), ("SOURCE_TIMEOUT", ()))
        self.assertEqual(after["seals"], ["sealed", "sealed"])
        self.assertEqual((after["status"], after["positions"], after["originals"]),
                         ("complete", (0, 1), 2))

    def test_exact_cutoff_discards_only_the_unsealed_source(self):
        for edge in (0, 1):
            with self.subTest(edge=edge):
                before, after = self._pair(("p_edge", "q_edge")[edge])
                self.assertEqual(before["status"], "SOURCE_TIMEOUT")
                self.assertEqual(after["seals"][edge], "SOURCE_TIMEOUT")
                self.assertEqual(after["seals"][1 - edge], "sealed")
                self.assertEqual((after["status"], after["positions"], after["originals"]),
                                 ("complete", (1 - edge,), 1))

    def test_global_cutoff_and_clock_failure_override_both_seals(self):
        for case, status in (("batch_edge", "BATCH_TIMEOUT"), ("rollback", "INVALID_CLOCK")):
            with self.subTest(case=case):
                before, after = self._pair(case)
                self.assertEqual(after["seals"], ["sealed", "sealed"])
                for run in (before, after):
                    self.assertEqual((run["status"], run["positions"], run["originals"]),
                                     (status, (), 0))

    def test_same_table_for_two_purposes_preserves_aliases_and_distinct_receipts(self):
        before, after = self._pair("same", n=3)
        for run in (before, after):
            self.assertEqual((run["positions"], run["originals"]), ((0, 1, 2, 3), 3))
            self.assertEqual(run["inspections"], ["inspected"] * 3)

    def test_unrequested_tail_disagreement_withdraws_both_purposes_and_the_alias(self):
        for case in ("swapped", "repeated"):
            with self.subTest(case=case):
                before, after = self._pair(case, n=3)
                self.assertEqual(before["positions"], (0, 1, 2, 3))
                self.assertEqual(after["inspections"], ["inspected", "DOCUMENT_CONFLICT", "inspected"])
                self.assertEqual((after["status"], after["positions"], after["originals"]),
                                 ("complete", (3,), 1))

    def test_later_source_can_invalidate_an_already_sealed_original(self):
        for case in ("cross_same", "cross_swap", "cross_late"):
            with self.subTest(case=case):
                before, after = self._pair(case)
                if case == "cross_late":
                    self.assertEqual(before["status"], "SOURCE_TIMEOUT")
                else:
                    self.assertEqual(before["positions"], (0, 1))
                self.assertEqual(after["seals"], ["sealed", "sealed"])
                self.assertEqual(after["status"], "complete")
                if case == "cross_same":
                    self.assertEqual(after["frozen"], [1, 1])
                    self.assertEqual(after["positions"], (0, 1))
                else:
                    self.assertEqual(after["frozen"], [1, 0])
                    self.assertEqual(after["inspections"], ["inspected", "DOCUMENT_CONFLICT"])
                    self.assertEqual((after["positions"], after["originals"]), ((), 0))
