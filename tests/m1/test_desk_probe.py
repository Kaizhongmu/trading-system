"""Manual desk rehearsal on the anonymous seven-publisher control."""
from unittest import TestCase

if __package__:
    from .desk_probe import _Desk, _reconcile, compare
else:
    from desk_probe import _Desk, _reconcile, compare


class DeskPaths(TestCase):
    def test_prompts_preserve_control_actions_clock_sequence_and_original_positions(self):
        for case, selected, receipts, binds, details, observations in (
                ("one", 42, 42, 21, 42, 84),
                ("approval_timeout", 36, 36, 18, 36, 75),
                ("binding_timeout", 42, 36, 20, 38, 79)):
            with self.subTest(case=case):
                result = compare(case)
                self.assertEqual((result["requests"], result["screens"], result["publishers"]), (42, 21, 7))
                self.assertEqual((result["selected"], result["receipts"], result["read_groups"],
                                  result["withheld"]), (selected, receipts, receipts, selected - receipts))
                self.assertGreater(result["clocks"], 0)
                self.assertEqual(result["prompts"], dict(begin=7, scan=21, sequence=7, inspect=binds,
                                                         take=details, ticket=details * 2,
                                                         finish_source=7, finish=1))
                actions = result["actions"]
                self.assertEqual((actions["approve"], actions["bind"], actions["detail"]), (7, binds, details))
                self.assertEqual((actions["observe"], actions["end"]), (observations, observations))

    def test_valid_row_from_a_different_card_cannot_replace_a_later_publisher_position(self):
        for case in ("approval_timeout", "binding_timeout"):
            desk = _Desk(case)
            result = desk.exercise(True)
            _reconcile(desk, *result)
            rows = desk.account["requests"]
            later = (entry for r in rows if r["source"] == 4 for entry in r["waiting"])
            first = next(later)
            second = next(entry for entry in later if entry["row"] != first["row"])
            first["row"] = second["row"]
            with self.assertRaisesRegex(ValueError, "^APPLICANT$"):
                _reconcile(desk, *result)
