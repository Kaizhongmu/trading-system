"""HIST-21 arithmetic, chronology and integrity. No market tape or issuer fixtures."""
from copy import deepcopy
from math import exp
from unittest import TestCase

from trading_system import daily_pool as p, daily_pool_replay as w, daily_tuning as h
from trading_system import run_policy
from trading_system.core import canonical, digest


def row(i,score=0.,z=0.):
    return dict(day=str(i).zfill(4),z=z,
                gains=dict(matched=0.,matched_beta=0.,joint=score,drift=0.))


def panels():
    params = {d:h.adjustment([],list("abcd"),d) for d in (40,60,120)}
    return {s:dict(sides=h.combinations(dict(model=dict(mean_bps=2.,sigma_bps=4.),
                   zero=dict(mean_bps=0.,sigma_bps=4.),market_beta=dict(mean_bps=-1.,sigma_bps=4.)),
                   params,s),bands=dict(base=None,joint=None),native=None) for s in "abcd"}


class DailyPool(TestCase):
    def setUp(self):
        self.opts = run_policy.overlay()
        self.streams = dict(mix={})
        self.held = dict(day="d",until=None,forecasts=panels())
        self.labels = {s:dict(actual_bps=i*5.,hits=None) for i,s in enumerate("abcd")}
        self.daily = h.settle(self.held,self.labels,self._marks())[0]

    def _marks(self):
        return {s:{b:h.midquote_fit._side(self.labels[s]["actual_bps"],r["sides"][a])
                   for a,b in (("base","model"),("beta","market_beta"),("zero","zero"))}
                for s,r in self.held["forecasts"].items()}

    def issue(self):
        return p.freeze("d",None,self.held,[],self.streams,self.opts)

    def test_softmax_decay_and_trailing_horizon(self):
        rows = [row(i) for i in range(121)]
        rows[0]["gains"]["joint"] = 9.
        rows[60]["gains"]["joint"] = 2.
        rows[-1].update(gains=None,z=None)
        pref = p.fit(rows)
        self.assertEqual(pref["n"],119)
        self.assertAlmostEqual(pref["weights"]["joint"],.999*exp(1)/(exp(1)+3)+.00025)
        self.assertEqual(pref,p.fit(rows[1:]))
        self.assertEqual(sum(p.fit([row(0,-5000.)])["weights"].values()),1.)
        self.assertGreaterEqual(p.fit([row(0,-5000.)])["weights"]["joint"],.00025)

    def test_minimum_fallback_drift_and_shared_risk(self):
        source = panels()["a"]["sides"]
        rows = [row(i,z=.15) for i in range(30)]
        self.assertEqual(p.combine(source,p.fit(rows[:-1]))["mix"],source["joint"])
        params = p.fit(rows)
        r = p.combine(source,params)
        self.assertAlmostEqual(params["drift"],.05)
        self.assertAlmostEqual(r["mix"][0],(2-1+.05*4)/4)
        self.assertEqual(r["mix"],r["fixed"])
        self.assertEqual(r["mix"][1],source["joint"][1])
        self.assertEqual(p.fit([row(i,z=-2.5) for i in range(5)])["drift"],-.1)
        source["matched"][1] = 1.
        with self.assertRaisesRegex(ValueError,"POOL_SCALES"):
            p.combine(source,params)

    def test_reject_bad_score_and_clock(self):
        for r in ([row(1),row(0)],[row(1),row(1)],[row(1,True)],[row(1,z=-2.51)],
                  [row(1,z=None)],[row(1,float('nan'))],[dict(row(0),gains=None)]):
            with self.assertRaises(ValueError):
                p.fit(r)
        with self.assertRaisesRegex(ValueError,"POOL_PREFIX"):
            p.freeze("d","d",dict(self.held,until="d"),[dict(row(0),day="d")],self.streams,self.opts)

    def test_coupled_point_change_is_rejected(self):
        for field in ("mix","joint","matched","fixed","drift","beta","base"):
            f = self.issue()
            pin = digest(canonical(f))
            f["forecasts"]["c"]["sides"][field][1] = 8.
            with self.assertRaisesRegex(ValueError,"POOL_CHANGED_AFTER_OPEN"):
                p.settle(f,pin,self.labels,self.daily)
        f = self.issue()
        for k in ("mix","joint","matched","matched_beta","fixed","drift"):
            f["forecasts"]["c"]["sides"][k][1] = 8.
        with self.assertRaisesRegex(ValueError,"POOL_LEDGER"):
            p.settle(f,digest(canonical(f)),self.labels,self.daily)

    def test_pairing_and_clipping_before_average(self):
        f = self.issue()
        sealed = digest(canonical(f))
        r,record = p.settle(f,sealed,self.labels,self.daily)
        self.assertEqual(record["z"],(0+1.25+2.5+2.5)/4)
        self.assertEqual(record["gains"]["matched"],0)
        self.assertEqual(r["side"]["mix"],r["side"]["joint"])
        self.assertIsNone(p.aggregate([dict(n=0,day="b")]))
        for other in (dict(self.labels,a=dict(actual_bps=True)),dict(self.labels,extra={})):
            with self.assertRaises(ValueError):
                p.settle(f,sealed,other,self.daily)
        for s in "abcd":
            self.assertEqual(self.streams["mix"][s]["errors"],[])
        p.release("d",record,self.streams,self.opts)
        self.assertEqual(self.streams["mix"]["c"]["errors"],[2.])
        with self.assertRaisesRegex(ValueError,"POOL_MATURITY"):
            p.release("e",record,self.streams,self.opts)

    def test_lag_embargo_and_cross_year(self):
        saved = {}
        def save(name,value):
            saved[name] = deepcopy(value)
            return digest(canonical(value))
        days = ["2025-12-30","2025-12-31","2026-01-02"]
        observer = w._Study({},self.opts,days,save,"origin",None)
        with self.assertRaisesRegex(ValueError,"POOL_SEQUENCE"):
            observer.issue(days[1],None,"ticket",self.held)
        for i,day in enumerate(days):
            cap = days[0] if i==2 else None
            observer.issue(day,cap,"ticket",dict(self.held,day=day,until=cap))
            self.assertEqual(saved[day+".issue.json"]["forecast"]["params"]["n"],int(i==2))
            self.assertNotIn(day+".close.json",saved)
            observer.close(day,"r",self.labels,dict(self.daily,day=day))
            with self.assertRaisesRegex(ValueError,"POOL_CLOSE"):
                observer.close(day,"r",self.labels,self.daily)
        self.assertEqual(sorted(observer.pending),days[1:])
        self.assertEqual(len(observer.streams["mix"]["c"]["errors"]),1)
        self.assertEqual(saved["2025-12.month.json"]["metrics"]["graded"],2)
        report = p.family(observer.rows)
        self.assertEqual(report["family"]["registered"],16)
        self.assertEqual(report["family"]["test_count"],0)
        self.assertEqual(report["screens"],{})

    def test_guard_and_calendar(self):
        self.assertEqual(len(w._dates()),414)
        with self.assertRaisesRegex(ValueError,"DAILY_READ_ONLY"):
            h._walk(verify=False,study=True,**{k:None for k in
                    ("protocol","pin","records","control","raw","calendar","output")})
        with self.assertRaisesRegex(ValueError,"POOL_EVIDENCE"):
            w._check_equal({"day_credit":False},{"day_credit":0})
