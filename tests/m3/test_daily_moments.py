"""Exact arithmetic only. Compare the daily test to ungrouped rational sums."""
from fractions import Fraction
from math import inf, nextafter, sqrt
from unittest import TestCase

from trading_system import training
from trading_system.core import canonical


def reference(clusters, aggregation, alternative):
    daily, missing = [], []
    for day, values in clusters.items():
        if not values or None in values:
            missing.append(day)
            continue
        total = sum(Fraction(str(v)) for v in values)
        daily.append(total / len(values) if aggregation == "mean" else total)
    n, summed = len(daily), sum(daily)
    report = dict(paired_sessions=n, mean=float(summed/n) if n else None,
                  excluded_sessions=tuple(missing), aggregation=aggregation, alternative=alternative)
    if n < 2 or min(daily) == max(daily):
        return dict(report, status="UNAVAILABLE", reason="NO_STANDARD_ERROR")
    t2 = (n-1)*summed**2 / (n*sum(x*x for x in daily) - summed**2)
    magnitude = sqrt(t2)
    if magnitude in (2, 3) and t2 != magnitude**2:
        magnitude = nextafter(magnitude, inf if t2 > magnitude**2 else 0)
    t = -magnitude if summed < 0 else magnitude
    return dict(report, status="MEASURED", t=t,
                p_raw=training._p_value(t if alternative=="greater" else -t,n-1))


class DailyMoments(TestCase):
    def compare(self, clusters):
        for aggregation, side in (("mean","greater"),("sum","less")):
            expected = reference(clusters, aggregation, side)
            for kind in (list, tuple, iter):
                actual = training.day_test({k:kind(v) for k,v in clusters.items()},
                                           aggregation=aggregation, alternative=side)
                self.assertEqual(canonical(actual),canonical(expected))

    def test_window_replacement_and_mixed_denominators(self):
        rows = {1:[0.001], 2:[Fraction(1,7),-2,0.03], 3:[], 4:[0.2,None],
                5:[1e-18], 6:[-0.0], 7:[Fraction(-1,13)], 8:[0.001]}
        self.compare(rows)
        self.compare({**rows,1:[-0.001],2:[None]})
        self.compare(dict(reversed(list(rows.items()))))
        self.compare({1:[-1], 2:[1]})
        self.compare({1:[], 2:[None]})
        self.compare({1:[1], 2:[1.,1.]})

    def test_neighbors_of_strict_thresholds(self):
        for v in (-0.021,nextafter(-0.021,inf),nextafter(-0.021,-inf)):
            self.compare(dict(enumerate([[v],[0.0042]]*5)))
        for v in (0,1e-19,-1e-19):
            self.compare(dict(enumerate([[v],[1]]*5)))

    def test_bad_input_precedes_later_clusters_but_missing_excludes_whole_day(self):
        def unread():
            raise AssertionError("advanced beyond invalid cluster")
            yield
        for bad in (True, "1", inf, -inf, float("nan"), 10**400):
            with self.assertRaisesRegex(ValueError,"FINITE_NUMBER"):
                training.day_test({0:[1],1:iter([bad]),2:unread()},aggregation="sum",alternative="less")
            skipped = training.day_test({1:iter([bad,None])},aggregation="sum",alternative="less")
            self.assertEqual(skipped["excluded_sessions"],(1,))
