"""Check the original scope and the observation boundary on every handoff path."""
from unittest import TestCase

if __package__:
    from .handoff_probe import run
else:
    from handoff_probe import run


class HandoffProbe(TestCase):
    def test_two_exact_groups_only_once_after_independent_approval(self):
        row = run()
        self.assertEqual((row["original_scans"], row["original_positions"]), (2, 12))
        self.assertEqual((row["eligible_groups"], row["eligible_positions"]), (2, 5))
        self.assertEqual((row["select_calls"], row["approve_calls"]), (1, 1))
        self.assertEqual((row["search_calls"], row["fresh_scans"]), (1, 1))
        self.assertEqual((row["binding_calls"], row["bound"]), (1, 2))
        self.assertEqual((row["rechecks"], row["new_screen_visits"]), (2, 15))
        self.assertEqual((row["details"], row["receipts"], row["awaiting_registration"]),
                         (2, 2, 2))
        self.assertTrue(all(type(value) is int for value in row.values()))

    def test_same_selected_positions_but_wrong_revision_or_late_decision(self):
        for fault in ("wrong_version", "expired"):
            with self.subTest(fault=fault):
                row = run(fault)
                self.assertEqual((row["eligible_groups"], row["eligible_positions"]), (2, 5))
                self.assertEqual((row["select_calls"], row["approve_calls"]), (1, 1))
                for key in ("search_calls", "fresh_scans", "binding_calls", "new_screen_visits",
                            "bound", "rechecks", "details", "receipts", "awaiting_registration"):
                    self.assertEqual(row[key], 0, key)

    def test_original_source_cutoff_survives_the_prepared_handoff(self):
        row = run("after_prepare")
        self.assertEqual((row["fresh_scans"], row["new_screen_visits"], row["bound"]), (1, 5, 2))
        for key in ("rechecks", "details", "receipts", "awaiting_registration"):
            self.assertEqual(row[key], 0, key)

    def test_second_revision_at_the_end_of_the_recheck_prevents_opening(self):
        row = run("mixed_recheck")
        self.assertEqual((row["rechecks"], row["new_screen_visits"]), (1, 11))
        self.assertEqual((row["details"], row["receipts"], row["awaiting_registration"]),
                         (0, 0, 0))
