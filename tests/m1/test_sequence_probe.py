"""The same approved rows and observations through both card formats."""
import unittest

if __package__:
    from .sequence_probe import compare, contrast
else:
    from sequence_probe import compare, contrast


class SequencePaths(unittest.TestCase):
    def test_single_scope_api_does_not_authorize_a_mixed_sheet(self):
        c = compare("single")
        self.assertEqual((c["focus"], c["observe"], c["row"], c["bind"]), (21, 21, 42, 0))
        self.assertEqual((c["select"], c["approve"], c["detail"], c["receipts"]), (1, 1, 0, 0))

    def test_same_observations_with_and_without_explicit_first_recheck(self):
        for reuse, c in zip((False, True), contrast()):
            with self.subTest(reuse=reuse):
                self.assertEqual((c["select"], c["approve"], c["bind"]), (1, 1, 21))
                self.assertEqual((c["initial_focus"], c["fresh_focus"]), (21, 21))
                self.assertEqual((c["first_observe"], c["second_observe"]), (21, 21))
                self.assertEqual((c["observe"], c["row"], c["detail"]), (84, 168, 42))
                self.assertEqual((c["receipts"], c["awaiting_registration"], c["gap"]), (42, 42, 0))
                self.assertEqual((c["focus"], c["ticket_focus"], c["initial_recheck"],
                                  c["adjacent_recheck"]), (42, 0, 21, 21) if reuse else (63, 21, 0, 21))

    def test_nonadjacent_return_to_the_original_scope_repeats_both_scans(self):
        c = compare("return")
        self.assertEqual((c["focus"], c["bind"], c["observe"], c["row"]), (44, 22, 88, 176))
        self.assertEqual((c["recheck"], c["detail"], c["receipts"]), (44, 44, 44))

    def test_final_screen_tail_cancels_only_the_affected_earlier_receipt(self):
        for stage in ("fresh", "first", "second"):
            for change in ("version", "unknown", "foreign", "title"):
                with self.subTest(stage=stage, change=change):
                    c = compare(stage + "_" + change)
                    self.assertEqual((c["observe"], c["row"], c["detail"]), (84, 169, 42))
                    self.assertEqual((c["gap"], c["receipts"], c["awaiting_registration"]), (1, 41, 41))

    def test_first_publisher_has_one_retry_for_all_three_queries(self):
        c = compare("retry")
        self.assertEqual((c["retried"], c["gap"], c["receipts"]), (1, 2, 40))
        self.assertEqual((c["observe"], c["row"], c["detail"]), (82, 164, 40))
        self.assertEqual((c["query"], c["recheck"]), (4, 39))

    def test_final_duplicate_receipt_halts_without_exporting_a_prefix(self):
        c = compare("duplicate")
        self.assertEqual((c["bind"], c["detail"], c["receipts"]), (21, 42, 0))
