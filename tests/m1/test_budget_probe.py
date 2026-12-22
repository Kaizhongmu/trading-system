"""Boundary checks for declared cost scenarios, not throughput estimates."""
import unittest

if __package__:
    from .budget_probe import compare
else:
    from budget_probe import compare


class BudgetSensitivity(unittest.TestCase):
    def _full(self, run, seconds):
        self.assertEqual((run["status"], run["elapsed"]), ("complete", seconds))
        self.assertEqual((run["focus"], run["observe"], run["end"], run["row"]), (42, 84, 84, 168))
        self.assertEqual((run["bind"], run["detail"], run["receipts"], run["projected"]),
                         (21, 42, 42, 42))
        self.assertEqual(run["withheld"], 0)
        if "source_seconds" in run:
            self.assertEqual(run["source_seconds"], [seconds // 7] * 7)

    def test_same_work_at_one_second_per_action(self):
        for run in compare("one").values():
            self._full(run, 168)

    def test_two_seconds_crosses_joint_cutoff_without_increasing_any_source_limit(self):
        runs = compare("two")
        joint = runs["joint"]
        self.assertEqual((joint["status"], joint["elapsed"], joint["detail"], joint["receipts"]),
                         ("SOURCE_TIMEOUT", 300, 36, 0))
        self._full(runs["independent"], 336)

    def test_every_approval_really_costs_the_declared_wait(self):
        runs = compare("review")
        for label, times in (("joint", 1), ("independent", 7)):
            self._full(runs[label], 168 + 10 * times)
            self.assertEqual((runs[label]["approve"], runs[label]["waited"]), (times, 10 * times))

    def test_approval_and_binding_timeouts_reserve_different_positions(self):
        for case, delay, details, gaps in (("approval_timeout", 294, 36, 0),
                                           ("binding_timeout", 286, 38, 6)):
            with self.subTest(case=case):
                runs = compare(case)
                joint, split = runs["joint"], runs["independent"]
                self.assertEqual((joint["status"], joint["elapsed"], joint["receipts"]),
                                 ("SOURCE_TIMEOUT", 300, 0))
                self.assertEqual((split["status"], split["elapsed"], split["waited"]),
                                 ("complete", 444, delay))
                self.assertEqual((split["detail"], split["selected_gaps"]), (details, gaps))
                self.assertEqual((split["projected"], split["receipts"], split["withheld"]),
                                 (36, 36, 6))
                self.assertEqual(split["source_seconds"], [24, 24, 24, 300, 24, 24, 24])

    def test_short_batch_cutoff_is_global_and_never_exports_a_prefix(self):
        for run in compare("batch_timeout").values():
            self.assertEqual((run["status"], run["elapsed"]), ("BATCH_TIMEOUT", 100))
            self.assertGreater(run["detail"], 0)
            self.assertEqual((run["receipts"], run["projected"], run["withheld"]), (0, 0, 42))
