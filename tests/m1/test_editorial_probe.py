"""Count physical reads, originals, fields and projected positions independently."""
import json
import unittest

if __package__:
    from .editorial_probe import compare
else:
    from editorial_probe import compare


class EditorialProbe(unittest.TestCase):
    def counts(self, case):
        report = compare(case)
        self.assertNotIn("private", json.dumps(report))
        self.assertEqual((report["read_requests"], report["receipts"], report["originals"]),
                         (6, 2, 3))
        self.assertEqual((report["requests"], report["requested_fields"]), (8, 21))
        self.assertEqual(report["checked_fields"] + sum(report["gaps"].values()), 21)
        self.assertFalse(report["registered"] or report["delivered"])
        return report

    def test_only_authorized_overlap_reduces_tasks_and_preserves_every_requested_position(self):
        shared, separate = self.counts("shared"), self.counts("separate")
        self.assertEqual(shared["by_field"], dict(translated_title=5, domains=5, body=5))
        self.assertEqual(separate["by_field"], dict(translated_title=8, domains=7, body=6))
        self.assertEqual((shared["planned_fields"], separate["planned_fields"]), (15, 21))
        for report in (shared, separate):
            self.assertEqual(report["checked_fields"], 21)
            self.assertEqual(report["by_status"], dict(checked_fields=4, partial_scope=2, pending_time=2))

    def test_restoring_an_original_cannot_release_its_initially_held_positions(self):
        report = self.counts("missing")
        self.assertEqual((report["supplied_originals"], report["planned_fields"]), (2, 12))
        self.assertEqual(report["original_gaps"], {"NO_ORIGINAL": 1})
        self.assertEqual(report["gaps"], {"NO_ORIGINAL": 5})
        self.assertEqual((report["held_fields"], report["by_status"]["incomplete"]), (5, 2))

    def test_final_change_holds_all_its_scopes_but_not_equal_bytes_on_another_receipt(self):
        report = self.counts("changed")
        self.assertEqual((report["supplied_originals"], report["planned_fields"]), (3, 15))
        self.assertEqual(report["gaps"], {"ORIGINAL_MISMATCH": 13})
        self.assertEqual(report["by_status"], dict(incomplete=5, pending_time=2, checked_fields=1))

    def test_one_missing_translation_or_invalid_review_affects_only_its_exact_recipients(self):
        for case, reason, positions in (("partial", "NO_ANSWER", 3), ("blank", "INVALID_FIELD", 2),
                                        ("unsigned", "AWAITING_REVIEW", 1),
                                        ("blank_review", "INVALID_REVIEW", 1),
                                        ("stale", "REVIEW_MISMATCH", 2), ("late", "REVIEW_CLOCK", 2)):
            with self.subTest(case=case):
                report = self.counts(case)
                self.assertEqual(report["planned_fields"], 15)
                self.assertEqual(report["gaps"], {reason: positions})
                self.assertEqual(report["by_status"]["incomplete"], positions)
