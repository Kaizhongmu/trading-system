"""Isolated arithmetic and clock contracts, not stock observations."""
from math import log, pi, sqrt
from statistics import NormalDist
from unittest import TestCase

from trading_system import stock_scale_metrics as metrics


def point(hm="10:00",member=0,**changes):
    p = dict(slot_end="2001-01-03T"+hm+":00-05:00",member=member,actual_bps=5.,model=1.,
             market_beta=-2.,sigma_bps=1.,zero_sigma_bps=3.,primary=2.,fast=.5,slow=4.,active=True)
    return dict(p,**changes)


class TestStockScale(TestCase):
    def test_nine_gaussians_with_scores(self):
        arms = dict(base=(1.,1.),primary=(1.,2.),fast=(1.,.5),slow=(1.,4.),
                    matched_zero=(0.,2.),matched_beta=(-2.,2.),base_zero=(0.,1.),
                    base_beta=(-2.,1.),zero_native=(0.,3.))
        result = metrics.daily([point()])
        self.assertEqual(set(result["side"]),set(arms))
        for k,(mu,sd) in arms.items():
            row = result["side"][k]
            err = 5.-mu
            self.assertAlmostEqual(row["log_score"],-.5*log(2*pi*sd*sd)-.5*(err/sd)**2)
            self.assertEqual((row["mae"],row["mse"],row["rmse"]),(err,err**2,err))
            self.assertEqual((row["votes"],row["hits"]),(int(mu!=0),int(mu>0)))
            self.assertEqual(row["hit_rate"],(1. if mu>0 else 0.) if mu else None)
            for q,t,m in (("80",.90,10),("90",.95,20)):
                radius = NormalDist().inv_cdf(t)*sd
                self.assertEqual(row["coverage"+q],float(err<=radius))
                self.assertAlmostEqual(row["width"+q],2*radius)
                self.assertAlmostEqual(row["score"+q],2*radius+m*max(0.,err-radius))

    def test_clock_not_surviving_index(self):
        pairs = [point("10:02"),point("10:06",3),point("10:06",1),point("15:54"),point("10:10")]
        result = metrics.daily(pairs,nonoverlap=True)
        self.assertEqual(result["n"],3)
        self.assertEqual(result,metrics.daily(pairs[1:4]))
        self.assertIsNone(metrics.daily(pairs[:1],nonoverlap=True))
        self.assertIsNone(metrics.daily([]))
        self.assertIsNone(metrics.aggregate([None,None]))
        self.assertEqual(metrics.daily([point(slot_end="2001-07-02T10:06:00-04:00")])["day"],"2001-07-02")

    def test_equal_day_vs_direction_and_fallback(self):
        def cold(member,y):
            return point(member=member,primary=1.,fast=1.,slow=1.,active=False,actual_bps=y)
        a = metrics.daily([point(actual_bps=2.)])
        b = metrics.daily([dict(cold(i,y),slot_end="2001-01-04T10:00:00-05:00")
                           for i,y in enumerate((-2.,-2.,0.))])
        self.assertEqual(b["active_n"],0)
        for k in ("primary","fast","slow"):
            self.assertEqual(b["side"][k],b["side"]["base"])
        result = metrics.aggregate([a,None,b])
        self.assertEqual((result["n"],result["days"],result["active_n"]),(4,2,1))
        v = result["side"]["primary"]
        self.assertEqual((v["hits"],v["votes"],v["hit_rate"]),(1,3,1/3))
        self.assertAlmostEqual(v["mae"],(1+7/3)/2)
        self.assertAlmostEqual(v["mse"],(1+19/3)/2)
        self.assertAlmostEqual(v["rmse"],sqrt((1+19/3)/2))
        for k in ("coverage80","coverage90","width80","score90","log_score"):
            self.assertAlmostEqual(v[k],(a["side"]["primary"][k]+b["side"]["primary"][k])/2)
        self.assertIsNone(result["side"]["matched_zero"]["hit_rate"])

    def test_pair_identity_and_date(self):
        for bad in ("2001-01-03T10:06:01-05:00","2001-01-03T10:06:00.000001-05:00",
                    "2001-01-03T15:06:00Z","2001-01-03T10:06:00-04:00",
                    "2001-01-04T10:02:00-05:00","2001-01-03T10:00:00.000000-05:00"):
            with self.assertRaises(ValueError):
                metrics.daily([point(),point(slot_end=bad)],nonoverlap=True)
        with self.assertRaises(ValueError):
            metrics.daily([point(slot_end="2001-01-06T10:06:00-05:00")])
        for t in ("09:58","10:01","15:56"):
            with self.assertRaises(ValueError):
                metrics.daily([point(t)])
        with self.assertRaises(ValueError):
            metrics.daily([point("10:02"),point("10:02")],nonoverlap=True)

    def test_invalid_values_even_on_skipped_slot(self):
        for change in ({"primary":0.},{"sigma_bps":-1.},{"zero_sigma_bps":0},{"fast":float("nan")},
                       {"actual_bps":float("inf")},{"market_beta":False},{"model":None},{"active":0},
                       {"active":False},{"member":4},{"member":-1},{"member":True},{"slow":"1"}):
            with self.assertRaises(ValueError):
                metrics.daily([point(),point("10:02",**change)],nonoverlap=True)
        day = metrics.daily([point()])
        with self.assertRaises(ValueError):
            metrics.aggregate([day,day])
        day["side"]["matched_zero"]["hit_rate"] = 0.
        with self.assertRaises(ValueError):
            metrics.aggregate([day])
