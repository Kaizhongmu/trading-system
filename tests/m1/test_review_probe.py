"""Materialized observation and decision counts for the offline matcher probe."""
from types import SimpleNamespace
from unittest import TestCase

if __package__:
    from .review_probe import execute, fixtures, verify
else:
    from review_probe import execute, fixtures, verify


class ReviewProbe(TestCase):
    def run_case(self, case="normal", joint=False):
        args = SimpleNamespace(sources=2, queries=3, cards=8, selected=4, case=case, joint=joint)
        data = fixtures(args)
        first = verify(execute(data, args), args)
        self.assertEqual(first, verify(execute(data, args), args))
        return first["counts"]

    def test_each_surface_is_observed_in_full_even_for_identical_cards(self):
        for case in ("normal", "repeat"):
            counts = self.run_case(case)
            self.assertEqual((counts["packets"], counts["original_cards"],
                              counts["fresh_cards"], counts["live_cards"]), (6, 48, 48, 192))
            self.assertEqual((counts["receipts"], counts["awaiting_registration"]), (24, 24))

    def test_review_scope_is_not_transfer_authority_across_queries(self):
        counts = self.run_case(joint=True)
        self.assertEqual((counts["original_cards"], counts["fresh_cards"],
                          counts["live_cards"], counts["receipts"]), (48, 8, 32, 4))

    def test_late_collisions_keep_ambiguous_and_unread_outcomes(self):
        initial = self.run_case(case="fresh")
        self.assertEqual((initial["ambiguous"], initial["receipts"], initial["live"]), (6, 18, 18))
        closing = self.run_case(case="conflict")
        self.assertEqual((closing["gap"], closing["receipts"], closing["live"]), (18, 6, 12))

    def test_discarded_last_visit_is_a_measurement_failure(self):
        args = SimpleNamespace(sources=1, queries=1, cards=8, selected=4, case="normal", joint=False)
        result = execute(fixtures(args), args)
        log = result[0][0]
        log.remove(("visited", "live", 8))
        with self.assertRaisesRegex(ValueError, "MISSING_VISITS"):
            verify(result, args)
