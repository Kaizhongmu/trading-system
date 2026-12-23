"""Synthetic open-to-close arithmetic only. No historical or live material."""
from copy import deepcopy
from datetime import date, timedelta
from math import log, pi, sqrt
from statistics import NormalDist
from unittest import TestCase

from trading_system import preopen_signal as signal
from trading_system.core import canonical, decode


def _panel(size=61):
    return [dict(day=(date(2001,1,1)+timedelta(days=i)).isoformat(),
                 values=dict.fromkeys("ABCD",1.)) for i in range(size)]


class PreopenSignal(TestCase):
    def test_json_method_and_rolling_pair_boundary(self):
        self.assertEqual(signal.PRIOR,(15,30,60))
        self.assertEqual(signal.ARMS,("signal","zero","alpha","weak","strong"))
        self.assertEqual(decode(canonical(signal.METHOD)),signal.METHOD)
        self.assertEqual(signal.METHOD["schema"],"HIST-26")
        self.assertIsNone(signal.fit([]))
        self.assertIsNone(signal.fit(_panel(60)))
        self.assertEqual(signal.fit(_panel())["n"],60)
        history = _panel(123)
        history[1]["values"]["A"] = 1e6
        history[2]["values"]["A"] = -12.
        full = signal.fit(history)
        self.assertEqual(full,signal.fit(history[-121:]))
        self.assertEqual((full["n"],full["through"]),(120,history[-1]["day"]))
        self.assertEqual(full["sigma"],dict.fromkeys("ABCD",1.))
        self.assertEqual(full,decode(canonical(full)))

    def test_uncentered_variance_and_exact_zero_guard(self):
        rows = _panel()
        for row in rows[1:]:
            row["values"] = dict(zip("ABCD",(0.,-1.,2.,-3.)))
        model = signal.fit(rows)
        for i,k in enumerate("ABCD"):
            self.assertAlmostEqual(model["sigma"][k],sqrt(2/3*i*i+3.5/3))
        # A flat member borrows from the others. The lag-only day adds no variance.
        for row in rows[1:]:
            row["values"] = dict.fromkeys("ABCD",0.)
        with self.assertRaisesRegex(ValueError,"PREOPEN_SIGMA"):
            signal.fit(rows)

    def test_clipped_lag_and_ridge_denominator(self):
        rows = _panel()
        rows[0]["values"] = dict.fromkeys("ABCD",100.)
        for i,row in enumerate(rows[1:]):
            row["values"] = dict.fromkeys("ABCD",1. if i%4<2 else -1.)
        model = signal.fit(rows)
        # Per member x*y sums to 3+1 and x*x to 9+59.
        for arm,p in (("signal",30),("weak",15),("strong",60)):
            self.assertAlmostEqual(model["slope"][arm],4/(68+p))
        rows = _panel()
        self.assertEqual(set(signal.fit(rows)["slope"].values()),{.25})
        for row in rows[::2]:
            row["values"] = dict.fromkeys("ABCD",-1.)
        self.assertEqual(set(signal.fit(rows)["slope"].values()),{-.25})

    def test_alpha_is_separate_and_all_arms_share_risk(self):
        model = signal.fit(_panel())
        lag = dict(zip("ABCD",(9.,-20.,0.,1.)))
        alpha = dict(zip("ABCD",(-2.,-1.,1.,2.)))
        before = deepcopy((model,lag,alpha))
        plain = signal.predict(model,lag)
        points = signal.predict(model,lag,alpha)
        self.assertEqual(before,(model,lag,alpha))
        self.assertNotIn("alpha",signal.grade(plain,alpha))
        for k,expected in zip("ABCD",(.75,-.75,0.,.25)):
            self.assertEqual(points[k]["signal"],[expected,1.])
            self.assertEqual(points[k]["zero"],[0.,1.])
            self.assertEqual(points[k]["alpha"],[alpha[k],1.])
            self.assertEqual({a:v for a,v in points[k].items() if a!="alpha"},plain[k])
            self.assertEqual({s for _,s in points[k].values()},{1.})

    def test_gaussian_sums_widths_and_zero_exclusion(self):
        model = signal.fit(_panel())
        model["sigma"] = dict.fromkeys("ABCD",2.)
        actual = dict(zip("ABCD",(2.7,3.4,0.,-1.)))
        lag = dict(zip("ABCD",(2.,-2.,3.,0.)))
        grades = signal.grade(signal.predict(model,lag,actual),actual)
        self.assertEqual(tuple(grades),signal.ARMS)
        z = grades["zero"]
        self.assertEqual((z["hits"],z["votes"],z["h80"],z["h90"]),(0,0,2,3))
        self.assertAlmostEqual(z["w80"],16*NormalDist().inv_cdf(.9))
        self.assertAlmostEqual(z["w90"],16*NormalDist().inv_cdf(.95))
        sq = 2.7**2+3.4**2+1
        self.assertAlmostEqual(z["square_sum"],sq)
        self.assertAlmostEqual(z["abs_sum"],7.1)
        self.assertAlmostEqual(z["log_sum"],-2*log(2*pi)-4*log(2)-sq/8)
        self.assertEqual((grades["signal"]["hits"],grades["signal"]["votes"]),(1,2))
        self.assertEqual((grades["alpha"]["votes"],grades["alpha"]["abs_sum"]),(3,0.))

    def test_reject_order_members_and_nonfinite_even_during_warmup(self):
        rows = _panel()
        for bad in (rows[::-1],rows[:1]*2,[dict(rows[0],day="not-a-day")],
                    [dict(rows[0],values=dict(A=1.,B=1.,C=1.))],
                    [rows[0],dict(rows[1],values=dict.fromkeys("ABCE",0.))]):
            with self.assertRaises(ValueError):
                signal.fit(bad)
        for bad in (False,float("inf"),float("nan"),"1",None):
            rows[0]["values"]["A"] = bad
            with self.assertRaises(ValueError):
                signal.fit(rows[:1])
        rows[2]["values"]["A"] = 1e308
        with self.assertRaises(ValueError):
            signal.fit(rows[1:]+_panel(62)[61:])

    def test_refuse_bad_nested_model_and_unpaired_scores(self):
        model = signal.fit(_panel())
        values = dict.fromkeys("ABCD",1.)
        points = signal.predict(model,values,values)
        for key,value in (("n",True),("n",121),("through","x"),("slope",dict(model["slope"],weak=.26)),
                          ("sigma",dict(values,A=0.)),("version","other")):
            with self.assertRaises(ValueError):
                signal.predict(dict(model,**{key:value}),values)
        for bad in (True,float("-inf"),float("nan")):
            broken = dict(values,B=bad)
            for args in ((model,broken),(model,values,broken),(dict(model,sigma=broken),values),
                         (dict(model,slope=dict(model["slope"],strong=bad)),values)):
                with self.assertRaises(ValueError):
                    signal.predict(*args)
            with self.assertRaises(ValueError):
                signal.grade(points,broken)
        for arm,point in (("weak",[False,1.]),("strong",[0.,2.]),("zero",[1.,1.]),
                          ("alpha",[0.,True]),("signal",[float("nan"),1.]),("signal",[0.])):
            bad = deepcopy(points)
            bad["B"][arm] = point
            with self.assertRaises(ValueError):
                signal.grade(bad,values)
        del points["B"]["alpha"]
        with self.assertRaises(ValueError):
            signal.grade(points,values)
        with self.assertRaises(ValueError):
            signal.predict(model,values,dict.fromkeys("ABCE",1.))
