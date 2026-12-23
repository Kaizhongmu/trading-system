"""Deterministic research regression checks. No production data or performance claims."""
from collections import deque
from copy import deepcopy
from datetime import date, timedelta
from math import log1p
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import TestCase

from trading_system import late_archive as arc, late_factor as f, late_replay as lr
from trading_system import early_archive
from trading_system.core import instant
from trading_system.run_policy import overlay


def settings():
    p = overlay()
    return {k:p[k] for k in ("S22","T09","T14")}


def day():
    plan = dict(registered_at="2025-01-01T12:00:00-05:00",
                calendar=dict(all=arc.dates(),closed=arc.CLOSED,short=arc.SHORT),
                clock_refs=[early_archive.REFS[1]])
    return arc.middle(plan)


def past(n=60,r=.1):
    return [dict(day=(date(2021,1,1)+timedelta(days=i)).isoformat(),pair=[2.,r]) for i in range(n)]


def input_points():
    return [dict(step=k,route="WITHOUT_ONLY",sides=dict(joint=[.5,2.],zero=[0.,3.],matched=[0.,2.]))
            for k in f.SLOTS]


def outcomes(session,k=13):
    def value(i):
        return dict(actual_bps=2. if i%2 else -1.)
    values = {str(t):{name:value(i) for name in ("zero","without")} for i,t in enumerate(f.SLOTS[:k])}
    return dict(day=session["session_date"],scores={},base=values,missing=list(f.SLOTS[k:]),clean=k==13)


def bands():
    return {k:{} for k in f.BANDS}


class Calendar(TestCase):
    def test_intervening_year(self):
        rows = day()
        self.assertEqual((len(rows),rows[0]["previous_session"],rows[-1]["next_session"]),
                         (251,"2021-12-31","2023-01-03"))
        self.assertEqual([r["session_date"] for r in rows if r["session_type"]!="regular"],arc.SHORT)
        self.assertEqual(rows[0]["session_date"],"2022-01-03")
        self.assertNotIn("2022-06-20",arc.dates())
        self.assertEqual(len(arc.CLOSED),9)
        self.assertEqual(len(f.SLOTS),13)
        self.assertEqual(f.INDEPENDENT_STARTS,(4320,4392,4464,4536,4608))
        self.assertEqual(len(set(arc.transfer_study.dates()+arc.dates()+early_archive.dates())),1258)

    def test_empty_export_is_not_an_acquisition(self):
        rows = day()
        planned = [r["session_date"] for r in rows if r["session_type"]=="regular"
                   and r["session_date"] not in ("2022-06-15","2022-07-08")]
        with TemporaryDirectory() as td:
            folder = Path(td).resolve(strict=True)
            pins = {d+".parquet"+s:"a"*64 for d in planned for s in ("",".json")}
            for data in ({},pins):
                with self.assertRaisesRegex(ValueError,"LATE_ARCHIVES"):
                    arc.verify_inventory(folder,data,rows,planned)
            with self.assertRaisesRegex(ValueError,"LATE_INVENTORY"):
                arc.verify_inventory(folder,pins,rows,planned[:-1])

    def test_adjacent_and_complete(self):
        s = day()[0]
        p = dict(day=s["previous_session"],end=4680,mid=100.,regular=True,complete=True)
        o = dict(day=s["session_date"],end=360,mid=101.)
        self.assertAlmostEqual(f.feature(s,p,o),10000*log1p(.01))
        self.assertIsNone(f.feature(s,None,o))
        self.assertIsNone(f.feature(s,p,None))
        self.assertIsNone(f.feature(dict(s,session_type="early_close"),p,o))
        for patch in (dict(day="2010-01-01"),dict(regular=False),dict(complete=False),dict(end=4679)):
            with self.assertRaises(ValueError):
                f.feature(s,dict(p,**patch),o)
        for patch in (dict(end=359),dict(end=361),dict(mid=0.)):
            with self.assertRaises(ValueError):
                f.feature(s,p,dict(o,**patch))
        self.assertIsNone(lr._close_input("d",dict(complete=False),True))
        with self.assertRaisesRegex(ValueError,"LATE_END"):
            lr._close_input("d",dict(complete=True,mid=[10]),True)


class Rolling(TestCase):
    def test_shrinkage_and_dates_including_gaps(self):
        self.assertIsNone(f.fit(past(59))["slope"])
        self.assertAlmostEqual(f.fit(past())["slope"],.05*2/3)
        self.assertEqual(f.fit(past(r=4.))["slope"],.2)
        self.assertEqual(f.fit(past(r=-2.))["slope"],0.)
        rows = past(60)
        for r in rows:
            r["pair"][0]=0.
        self.assertFalse(f.fit(rows)["active"])
        rows = past(60)
        rows[-1]["pair"] = None
        self.assertFalse(f.fit(rows)["active"])
        for bad in (past(253),past()+past(),past()[::-1],past(r=float("nan"))):
            with self.assertRaises(ValueError):
                f.fit(bad)

    def test_embargo_and_missing_day_age(self):
        sessions = day()
        h,waiting = deque(maxlen=252),{}
        streams = bands()
        cfg = settings()
        for i,s in enumerate(sessions[:63]):
            _,m = lr._roll(i,sessions,waiting,h,streams,cfg)
            if i<61:
                self.assertIsNone(m["slope"])
            if i==61:
                self.assertAlmostEqual(m["slope"],.05*2/3)
                self.assertEqual(m["through"],sessions[59]["session_date"])
            d = s["session_date"]
            waiting[d] = dict(day=d,pair=[2.,.1] if i<60 else None,labels={})
        self.assertEqual(m["n"],60)
        self.assertEqual(len(h),61)
        with self.assertRaisesRegex(ValueError,"LATE_DELAY"):
            f.advance(64,sessions,h,waiting,streams,cfg)


class Paired(TestCase):
    def test_overlap_sensitivity_and_controls(self):
        s = day()[0]
        a = input_points()
        held = f.freeze(s,a,f.fit(past()),3.,bands(),settings())
        self.assertEqual(instant(held[0]["start"])-instant(s["open_at"]),timedelta(hours=6))
        self.assertEqual(instant(held[-1]["end"]),instant(s["close_at"]))
        self.assertAlmostEqual(held[0]["sides"]["with"][0],.6)
        self.assertEqual(held[0]["sides"]["without"],[.5,2.])
        self.assertEqual(held[0]["sides"]["matched"],[0.,2.])
        self.assertEqual(held[0]["sides"]["zero"],[0.,3.])
        for i in range(13):
            self.assertEqual(held[:i],f.freeze(s,a[:i],f.fit(past()),3.,bands(),settings()))
        self.assertEqual(f.freeze(s,a,f.fit(past(59)),3.,bands(),settings()),[])
        self.assertEqual(f.freeze(s,a,f.fit(past()),None,bands(),settings()),[])
        for bad in (a[::-1],a[1:],a+a[-1:],a[:4]+a[5:]):
            with self.assertRaises(ValueError):
                f.freeze(s,bad,f.fit(past()),3.,bands(),settings())
        with self.assertRaises(ValueError):
            f.freeze(s,a,dict(f.fit(past()),through=s["previous_session"]),3.,bands(),settings())

    def test_future_label_does_not_change_forecast(self):
        s = day()[0]
        a = input_points()
        cfg = settings()
        held = f.freeze(s,a,f.fit(past()),3.,bands(),cfg)
        before = deepcopy(held)
        for n in (0,10,13):
            actual,absent,d = f.settle(s["session_date"],held,a,3.,outcomes(s,n))
            self.assertEqual(n,len(actual))
            self.assertEqual(13-n,len(absent))
            self.assertEqual(bool(d["pair"]),n==13)
            self.assertEqual(len(d["labels"]),13 if n==13 else 0)
        self.assertEqual(held,before)
        self.assertAlmostEqual(d["pair"][1],(6*1.5-7*1.5)/13)
        self.assertEqual(f.total(actual)["sides"]["with"]["votes"],13)
        self.assertEqual(f.total(actual)["sides"]["zero"]["votes"],0)
        self.assertEqual(f.total(actual)["sides"]["with"]["hits"],6)
        warmup = f.settle(s["session_date"],[],a,3.,outcomes(s))[2]
        self.assertEqual(warmup["pair"],d["pair"])
        self.assertEqual(warmup["labels"],{})
        self.assertIsNone(f.settle(s["session_date"],[],a,None,outcomes(s))[2]["pair"])
        for defect in (dict(clean=True),dict(day="wrong"),dict(missing=[4320])):
            with self.assertRaises(ValueError):
                f.settle(s["session_date"],held,a,3.,dict(outcomes(s,11),**defect))

    def test_same_dates_no_false_promotion(self):
        s = day()[0]
        a = input_points()
        scored = []
        for i in range(4):
            held = f.freeze(s,a,f.fit(past()),i*2.,bands(),settings())
            actual = f.settle(s["session_date"],held,a,3.,outcomes(s))[0]
            scored.append(dict(day=f"2022-01-0{3+i}",all=f.total(actual),six=f.total(actual[::3])))
        report = f.tests(scored)
        self.assertEqual(report["family"]["registered"],30)
        self.assertEqual(report["reports"][report["primary"]]["paired_sessions"],4)
        self.assertFalse(report["reports"][report["primary"]]["screen"])
        self.assertFalse(report["promotion"])
        self.assertEqual(f.summary(scored,"six")["scored"],20)
        self.assertEqual(f.summary(scored)["scored"],52)
        self.assertIsNone(f.summary([])["sides"]["with"]["mae"])
        self.assertIsNone(f.summary(scored)["sides"]["with"]["aci90"])
        self.assertIsNone(f.summary(scored)["sides"]["zero"]["hit"])
        self.assertIsNone(f.tests([])["reports"]["2022_all_without"]["q"])
