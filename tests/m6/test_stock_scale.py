"""Synthetic math and clock controls for HIST-25. No archives."""
from datetime import date, timedelta
from math import cos, exp, fsum, sqrt, tau
from unittest import TestCase

from trading_system import replay_beta, stock_scale as scale
from trading_system.core import canonical, decode


def panel():
    start = date(2022,7,11)
    days = [(start+timedelta(days=7*(i//5)+i%5)).isoformat() for i in range(20)]
    return [(d,[[sqrt(5.)]*78,None,[2.]*78,[0.]*78]) for d in days]


def at(clock="10:00"):
    return "2022-08-09T"+clock+":00-04:00"


class StockScale(TestCase):
    def test_closed_five_minute_series_and_mass(self):
        data = panel()
        prices = {i:(1.,2.,1.,2.) for i in range(570,960)}
        for _,tape in data:
            tape[0] = replay_beta._five_minute(prices)
            tape[2] = [float(k+1) for k in range(13) for _ in range(6)]
        model = decode(canonical(scale.fit(data,1)))
        self.assertEqual(set(model["members"]),{"0","2","3"})
        self.assertEqual(model["members"]["0"],dict(n=20,active=False,variance=None))
        v = model["members"]["2"]["variance"]
        self.assertEqual(len(v),13)
        self.assertAlmostEqual(fsum(v),fsum(k*k/5 for k in range(1,14)))
        self.assertTrue(all(x>0 for x in v))
        self.assertNotAlmostEqual(v[0],.2)

    def test_log_harmonic_and_market_independence(self):
        data = panel()
        expected = [exp(.75*cos(tau*(i+.5)/13)) for i in range(13)]
        for _,tape in data:
            tape[0] = [sqrt(x*5) for x in expected for _ in range(6)]
        model = scale.fit(data,1)
        for a,b in zip(model["members"]["0"]["variance"],expected):
            self.assertAlmostEqual(a,b)
        for _,tape in data:
            tape[1] = [-99.]*78
        self.assertEqual(model,scale.fit(data,1))

    def test_holes_retain_actual_age_and_threshold(self):
        rows = panel()
        for i,(_,tape) in enumerate(rows):
            tape[0] = [sqrt(5.)*(2 if i==19 else 1)]*78 if i%2 else None
            tape[2] = None if i<11 else [10.]*78
        model = scale.fit(rows,1)
        row = model["members"]["0"]
        self.assertEqual(row["n"],10)
        # The nine earlier surviving observations are ages 2,4,...,18.
        expected = 1+3/fsum(2**(-i/10) for i in range(0,20,2))
        for x in row["variance"]:
            self.assertAlmostEqual(x,expected)
        self.assertEqual(model["members"]["2"],dict(n=9,active=False,variance=None))
        for i in (2,3):
            self.assertEqual(scale.scales(model,i,at(),2.),dict(active=False,primary=2.,slow=2.,fast=2.))

    def test_overlap_and_log_shrinkage(self):
        model = scale.fit(panel(),1)
        model["members"]["0"]["variance"] = [10.,1.,4.]+[1.]*10
        for stamp,var in (("10:00",6),("10:24",6),("10:26",12),("10:28",18),
                          ("10:30",24),("15:54",6)):
            result = scale.scales(model,0,at(stamp),3.)
            self.assertIs(result["active"],True)
            for key,k in (("primary",10),("fast",5),("slow",20)):
                self.assertAlmostEqual(result[key],3*(var/9)**(.5*20/(20+k)))
        for prior,ratio in ((.01,2.),(1e4,.5)):
            result = scale.scales(model,0,at(),prior)
            for key in ("primary","fast","slow"):
                self.assertEqual(result[key],ratio*prior)

    def test_reject_bad_panel(self):
        data = panel()
        for bad in (data[:-1],data+[data[-1]],data[::-1],[data[0]]+data[:-1],
                    [("bad",data[0][1])]+data[1:],[(data[0][0],[None]*3)]+data[1:]):
            with self.assertRaises(ValueError):
                scale.fit(bad,1)
        for value in (True,None,float("inf"),float("nan"),1e300):
            data[0][1][1] = [value]*78
            with self.assertRaises(ValueError):
                scale.fit(data,1)
        data[0][1][1] = [1.]*77
        with self.assertRaises(ValueError):
            scale.fit(data,1)

    def test_invalid_scope_and_clock_even_on_fallback(self):
        model = scale.fit(panel(),1)
        for member in (1,True,-1,4,"2"):
            with self.assertRaises(ValueError):
                scale.scales(model,member,at(),1.)
        for prior in (True,0,-1.,float("nan"),float("inf")):
            with self.assertRaises(ValueError):
                scale.scales(model,3,at(),prior)
        for slot in (at("09:58"),at("15:56"),at("10:01"),at().replace("00-04","01-04"),
                     at().replace("-04:00","-05:00"),"2022-08-09T14:00:00Z",
                     at().replace("08-09","08-05"),at().replace("08-09","08-06")):
            with self.assertRaises(ValueError):
                scale.scales(model,3,slot,1.)
        for n in (True,9,21):
            model["members"]["0"]["n"] = n
            with self.assertRaises(ValueError):
                scale.scales(model,0,at(),1.)
