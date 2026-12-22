"""Closed-form scalar identities only. No market series or approved snapshots."""
import unittest

from trading_system.estimation import coefficient_review, cohort_betas


class JointMoments(unittest.TestCase):
    method = "joint_centered_moments"
    # [[4,1],[1,3]] @ [2,-1] = [7,-1]. The residual sum of squares is 1.
    gram = ((16, 7, -1), (7, 4, 1), (-1, 1, 3))

    def moments(self, n=20):
        return dict(centered_bps2=self.gram, observed_sessions=n,
                    included_dates=tuple(range(n)))

    def test_correlated_factors_jointly_solved(self):
        result = cohort_betas(self.moments(), method=self.method, daily_free_parameters=2)
        self.assertEqual((result["beta_market"], result["beta_sector"]), (2, -1))
        self.assertEqual(result["observed_sessions"], 20)

    def test_method_and_total_parameter_budget_are_explicit(self):
        for method in [None, "", "other"]:
            with self.assertRaisesRegex(ValueError, "BETA_METHOD"):
                cohort_betas(self.moments(), method=method, daily_free_parameters=2)
        for n, p in [(19, 2), (21, 3), (20, 1), (20, True), (20, 2.0)]:
            with self.assertRaises(ValueError):
                cohort_betas(self.moments(n), method=self.method, daily_free_parameters=p)
        result = cohort_betas(self.moments(30), method=self.method, daily_free_parameters=3)
        self.assertEqual(result["daily_free_parameters"], 3)

    def test_duplicate_or_exaggerated_counts(self):
        for dates in [tuple(range(19)), tuple(range(19)) + (18,)]:
            with self.assertRaises(ValueError):
                cohort_betas(dict(self.moments(), included_dates=dates),
                             method=self.method, daily_free_parameters=2)

    def test_singular_asymmetric_and_impossible_cross_products(self):
        for matrix in [None, ((1,),), ((1, 0, 0), (0, 1, 2), (0, 2, 4)),
                       ((1, 0, 0), (0, 0, 0), (0, 0, 1)),
                       ((1, 0, 0), (0, 1, 2), (0, 2, 1)),
                       ((1, 0, 1), (0, 1, 0), (0, 0, 1)),
                       ((1, 7, -1), *self.gram[1:]),
                       ((float("nan"), 7, -1), *self.gram[1:])]:
            with self.assertRaises(ValueError):
                cohort_betas(dict(self.moments(), centered_bps2=matrix),
                             method=self.method, daily_free_parameters=2)


class LiteratureReview(unittest.TestCase):
    def test_tiers_never_compound_and_equality_is_not_excess(self):
        for source, rate, limit in [("published", .42, .084), ("local", .74, .148),
                                    ("unpublished", .74, .148)]:
            result = coefficient_review(-.1, limit, source=source)
            self.assertEqual(result["retention"], rate)
            self.assertEqual(result["retained"], -limit / 2)
            self.assertEqual(result["review_threshold"], limit)
            self.assertFalse(result["review_required"])
            self.assertTrue(coefficient_review(.1, -limit - .001, source=source)["review_required"])

    def test_only_explicit_single_value_and_valid_source(self):
        self.assertEqual(coefficient_review(1, 0, source="local", single_value_ref="r")["retention"],
                         .45)
        for source, ref in [("local", " "), ("published", False), ("unknown", "r")]:
            with self.assertRaises(ValueError):
                coefficient_review(1, 0, source=source, single_value_ref=ref)

    def test_zero_threshold_and_invalid_inputs(self):
        self.assertFalse(coefficient_review(0, 0, source="published")["review_required"])
        self.assertTrue(coefficient_review(0, -.01, source="local")["review_required"])
        for x in [None, float("inf"), float("nan"), True]:
            with self.assertRaises(ValueError):
                coefficient_review(x, 1, source="local")
            with self.assertRaises(ValueError):
                coefficient_review(1, x, source="published")
