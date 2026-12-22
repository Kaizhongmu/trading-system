"""Count focus checks, result confirmations and every subsequent visit separately."""
from unittest import TestCase

if __package__:
    from .held_probe import compare
else:
    from held_probe import compare


class HeldPaths(TestCase):
    def _checks(self, paths, rows):
        ordinary, held = paths["ordinary"], paths["held"]
        self.assertEqual((ordinary["focus"], ordinary["before"], ordinary["approved_hold"]),
                         (14, 0, 0))
        self.assertEqual((held["focus"], held["before"], held["approved_hold"]), (7, 7, 7))
        self.assertEqual((held["scan_hold"], held["before_hold"], held["inspect_hold"]), (7, 7, 7))
        for counts in paths.values():
            self.assertEqual((counts["select"], counts["approve"], counts["bind"]), (7, 7, 7))
            self.assertEqual((counts["observe"], counts["end"], counts["row"]), (28, 28, rows))
            self.assertEqual(counts["detail"], 14)

    def test_reordered_cards_preserve_all_independently_approved_results(self):
        paths = compare()
        self._checks(paths, 56)
        for counts in paths.values():
            self.assertEqual((counts["receipts"], counts["withdrawn"]), (14, 0))

    def test_late_row_on_inspection_or_either_ticket_withdraws_an_earlier_receipt(self):
        for stage in ("inspect", "first", "second"):
            with self.subTest(stage=stage):
                paths = compare(stage)
                self._checks(paths, 57 if stage == "second" else 58)
                for counts in paths.values():
                    self.assertEqual((counts["receipts"], counts["withdrawn"]), (13, 1))
