"""No wall-time thresholds. Both paths must account for every row and late dispute."""
from unittest import TestCase
from unittest.mock import patch

if __package__:
    from . import held_cost_probe as cost
else:
    import held_cost_probe as cost


class ScreenCost(TestCase):
    def test_every_screen_keeps_both_hits_and_all_unselected_rows(self):
        original = cost.held_probe.PublisherReview
        with patch.object(cost, "perf_counter_ns", side_effect=AssertionError("UNTIMED")):
            report = cost.compare()
        self.assertIs(cost.held_probe.PublisherReview, original)
        self.assertEqual(set(report), {"cases"})
        cases = report["cases"]
        self.assertEqual(set(cases), {"normal", "inspect", "first", "second"})
        for name, extra in (("normal", 0), ("inspect", 2), ("first", 2), ("second", 1)):
            ordinary, held = cases[name]["ordinary"], cases[name]["held"]
            self.assertEqual((ordinary["focus"], ordinary["before"]), (14, 0))
            self.assertEqual((held["focus"], held["before"]), (7, 7))
            self.assertEqual(held["results_sha256"], ordinary["results_sha256"])
            self.assertEqual(held["clock_sha256"], ordinary["clock_sha256"])
            for counts in (ordinary, held):
                self.assertEqual((counts["observe"], counts["end"], counts["detail"]), (28, 28, 14))
                self.assertEqual((counts["row"], counts["extra_rows"]), (28 * 48 + extra, 28 * 46))
                self.assertEqual((counts["receipts"], counts["withdrawn"]), (13, 1) if extra else (14, 0))

        # Same number of rows, different placement of the contradictory observation.
        for path in ("ordinary", "held"):
            a, b = cases["inspect"][path], cases["first"][path]
            self.assertEqual((a["clocks"], a["results_sha256"]), (b["clocks"], b["results_sha256"]))
            self.assertNotEqual(a["clock_sha256"], b["clock_sha256"])
            self.assertNotEqual(a["actions_sha256"], b["actions_sha256"])
