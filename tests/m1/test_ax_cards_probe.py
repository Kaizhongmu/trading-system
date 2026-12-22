"""Independent outcomes for the raw and already checked in-memory paths."""
from unittest import TestCase

if __package__:
    from .ax_cards_probe import compare
else:
    from ax_cards_probe import compare


class AXCardPaths(TestCase):
    def test_explicit_and_span_fields_follow_one_fresh_scan_and_both_rechecks(self):
        c = compare()
        self.assertEqual((c["packets"], c["select"], c["approve"], c["bindings"]), (7, 7, 7, 7))
        self.assertEqual((c["focus"], c["observe"], c["row"], c["spans"], c["editions"]),
                         (14, 28, 56, 28, 56))
        self.assertEqual((c["recheck"], c["detail"], c["receipts"], c["awaiting_registration"]),
                         (14, 14, 14, 14))

    def test_foreign_edition_and_unknown_tail_at_each_boundary(self):
        for unknown in (False, True):
            for stage in ("initial", "fresh", "first", "second"):
                with self.subTest(stage=stage, unknown=unknown):
                    c = compare(stage, unknown)
                    self.assertEqual(c["conflicts"], 7 if stage == "initial" and not unknown else 0)
                    self.assertEqual(c["ambiguous"], 7 if stage == "fresh" else 0)
                    self.assertEqual(c["AX_MISMATCH"], 7 if stage in ("first", "second") else 0)
                    self.assertEqual(c["AX_HALTED"], 7 if stage == "first" else 0)
                    self.assertEqual(c["gap"], c["AX_MISMATCH"] + c["AX_HALTED"])
                    self.assertEqual(c["row"], 63 if stage == "second" else 49)
                    self.assertEqual(c["row"] - c["editions"], 7 if unknown else 0)
                    self.assertEqual(c["receipts"], 0 if stage == "first" else 7)
                    self.assertEqual(c["receipts"], c["awaiting_registration"])
                    self.assertEqual(c["receipts"], c["detail"])
