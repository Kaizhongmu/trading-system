"""Historical-only fixtures for alignment, nested windows and leakage. Never issue live receipts."""
from collections import deque
from copy import deepcopy
from datetime import date,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system import depth_archive, flow_archive as arc, flow_factor as f
from trading_system import flow_replay, flow_reports, intraday_tuning, late_factor, late_replay, live_policy
from trading_system import run_policy, seasonality, late_state
from trading_system.core import ET, canonical, digest, instant


def plan():
    days = arc.dates()
    cfg = run_policy.overlay()
    return dict(schema="HIST-19",method=f.METHOD,base=depth_archive.POLICY,
                basis=intraday_tuning.TUNE_POLICY,rule=live_policy.live_settings()["R02"],
                settings={k:cfg[k] for k in ("S22","T09","T14")},
                calendar=dict(all=days,closed=arc.CLOSED,short=arc.SHORT),clock_refs=arc.REFS,
                registered_at="2021-01-01T12:00:00-05:00",dates=digest(canonical(days)),
                download_only=sorted(set(days)-set(arc.SHORT)),manifest_gaps=[],
                eligible=False,production=False,independent=False,has_read_prices=False,orders=False,
                sources=arc.early_archive.SOURCE,commit="a"*40,source_sha="b"*40,
                approved_articles=0,day_credit=0)


def rows(n=60,num=0.015,xx=.25):
    return [dict(day=(date(2017,1,1)+timedelta(days=i)).isoformat(),pair=[xx,num]) for i in range(n)]


def frame():
    pts = [dict(step=k,route="WITHOUT_ONLY",
                sides={"joint":[1.,2.],"matched":[0.,2.],"zero":[0.,4.]}) for k in f.SLOTS]
    x = {str(k):.5 for k in f.SLOTS}
    actual = {str(k):{"without":dict(actual_bps=3.),"zero":dict(actual_bps=3.)} for k in f.SLOTS}
    return pts,x,actual


class FlowCalendar(TestCase):
    def test_verify_mode_does_not_replace_missing_ledger(self):
        with TemporaryDirectory() as temp:
            path = Path(temp).resolve(strict=True)
            with self.assertRaisesRegex(ValueError,"REPLAY_MISSING_OR_EXTRA"):
                late_state.Prices(path,"pin",verify=True)
            self.assertEqual(list(path.iterdir()),[])
            with self.assertRaisesRegex(ValueError,"FLOW_LOGS"):
                flow_replay.run(output=path,verify=True)
            with self.assertRaisesRegex(ValueError,"FLOW_LOGS"):
                flow_replay.restore(output=path,summary_pin="digest")

    def test_agreement(self):
        p = plan()
        grid = arc.validate(p,f.METHOD)
        self.assertEqual(len(grid),754)
        self.assertEqual(len(p["download_only"]),746)
        self.assertNotIn("2018-12-05",arc.dates())
        self.assertEqual(grid[-1]["next_session"],"2020-01-02")
        self.assertEqual([len(f.GRIDS[k]) for k in ("all","six")],[177,59])
        for k,v in (("clock_refs",[]),("download_only",p["download_only"][1:]),
                    ("method",dict(f.METHOD,minimum=1)),("day_credit",1),
                    ("has_read_prices",True),("orders",True),("orders",0),("day_credit",False),
                    ("approved_articles",True),("source_sha","")):
            with self.subTest(k=k),self.assertRaisesRegex(ValueError,"FLOW_"):
                arc.validate(dict(p,**{k:v}),f.METHOD)

    def test_nested_safety_types(self):
        p = plan()
        for group,field,bad in (
                ("basis","orders",0),("basis","production",0),("basis","official",0),
                ("basis","day_credit",False),("method","orders",0),("method","production",0),
                ("method","day_credit",False),("rule","harmonics",True),("base","ridge",False)):
            with self.subTest(group=group,field=field),self.assertRaisesRegex(ValueError,"FLOW_PLAN"):
                arc.validate(dict(p,**{group:dict(p[group],**{field:bad})}),f.METHOD)
        altered = deepcopy(p)
        altered["settings"]["T09"]["iv_off_width"] = True
        with self.assertRaisesRegex(ValueError,"FLOW_PLAN"):
            arc.validate(altered,f.METHOD)

    def test_exact_history_and_holes(self):
        p = plan()
        grid = arc.calendar(p)
        w = f.Window(p["rule"])
        tape = dict(flow={384:True,408:False},complete=True)
        for i in range(20):
            w.finish(grid[i],dict(flow={384:(i%2==1),408:True},complete=True))
        self.assertFalse(w.features(grid[20],tape))
        future = deepcopy(w)
        w.finish(grid[20],tape)
        future.finish(grid[20],dict(tape,complete=False))
        expected = seasonality.centered_flag(True,[i%2==1 for i in range(20)],p["rule"])
        self.assertEqual(w.features(grid[21],tape)["384"],expected)
        self.assertAlmostEqual(w.features(grid[21],tape)["408"],-1.)
        self.assertEqual(w.features(grid[21],tape),future.features(grid[21],tape))
        self.assertEqual(future.features(grid[22],tape),{})
        before = list(w.rows)
        w.finish(dict(grid[21],session_type="early_close"),{})
        self.assertEqual(before,list(w.rows))
        with self.assertRaisesRegex(ValueError,"FLOW_REPEAT"):
            w.finish(grid[20],tape)

    def test_versions_and_shrinkage(self):
        self.assertIsNone(f.fit(rows(59))["slope"])
        self.assertAlmostEqual(f.fit(rows())["slope"],.04)
        self.assertEqual(f.fit(rows(num=-1.))["slope"],0)
        self.assertEqual(f.fit(rows(num=1.))["slope"],.20)
        self.assertFalse(f.fit(rows(xx=0.,num=0.))["active"])
        a = rows(61)
        a[30]["pair"] = None
        result = f.fit(a)
        self.assertEqual(result["n"],60)
        self.assertEqual(result["slope"],f.fit(rows())["slope"])
        self.assertNotEqual(result["version"],f.fit(rows())["version"])
        with self.assertRaisesRegex(ValueError,"FLOW_PAIR"):
            f.fit(rows(xx=-.25))
        with self.assertRaisesRegex(ValueError,"LATE_ORDER"):
            f.fit(rows(253))

    def test_verified_terminal_requires_complete_history(self):
        p = plan()
        days = arc.dates()
        sample = [dict(day=d,pair=[.25,.01]) for d in days[-254:-2]]
        stubs = {d:{} for d in days[-2:]}
        model = dict(version=digest(canonical({})),models={},through=days[-3])
        h = [dict(day=d,flags={"384":True}) for d in p["download_only"][-21:]]
        state = dict(pin="p",head="h",as_of=days[-1],through=days[-3],requires_verified_history=True,
                     history=sample,flow_history=h,fitted=f.fit(sample),queue=stubs,risk_queue=stubs,
                     joint_queue=stubs,base=dict(models=model,pending=stubs,eligible=False,
                                                 orders=False,day_credit=0,requires_verified_history=True),
                     eligible=False,production=False,orders=False,day_credit=0)
        r = dict(pin="p",schema="HIST-19",head="h",day_credit=0,eligible=False,orders=False,
                 independent=False,production_changed=False)
        self.assertEqual(flow_replay.validated(state,r,p),state)
        for change in (dict(flow_history=h[1:]),dict(through=days[-2]),dict(history=sample[1:]),
                       dict(queue={}),dict(production=True),dict(day_credit=False)):
            with self.assertRaises(ValueError):
                flow_replay.validated(dict(state,**change),r,p)
        with self.assertRaises(ValueError):
            flow_replay.validated(state,dict(r,day_credit=False),p)


class FlowForecast(TestCase):
    def setUp(self):
        p = plan()
        self.market = arc.calendar(p)
        self.session = self.market[-1]
        self.cfg = p["settings"]
        self.streams = {k:{} for k in f.BANDS}
        self.model = f.fit(rows())
        self.pts,self.x,actual = frame()
        self.labels = dict(day=self.session["session_date"],scores={},base=actual,missing=[],clean=True)

    def freeze(self):
        return f.freeze(self.session,self.pts,self.model,self.x,self.streams,self.cfg)

    def score(self,held):
        return f.settle(self.session["session_date"],held,self.pts,self.x,self.labels)

    def test_prices_before_labels(self):
        held = self.freeze()
        self.assertEqual(len(held),177)
        self.assertEqual(instant(held[0]["start"]).astimezone(ET).strftime("%H:%M"),"10:02")
        self.assertEqual(instant(held[-1]["end"]).astimezone(ET).strftime("%H:%M"),"16:00")
        self.assertAlmostEqual(held[0]["sides"]["with"][0],1.04)
        self.assertEqual(held[0]["sides"]["without"],[1.,2.])
        self.assertEqual(held[0]["sides"]["matched"],[0.,2.])
        self.assertEqual(held[0]["sides"]["zero"],[0.,4.])
        graded,missing,item = self.score(held)
        self.assertEqual((len(graded),missing,item["pair"],len(item["labels"])),(177,[],[.25,.5],177))
        self.x["4608"] = -.75
        self.labels["base"]["4608"]["without"]["actual_bps"] = 42.
        self.assertEqual(self.freeze()[:-1],held[:-1])
        with self.assertRaisesRegex(ValueError,"FLOW_ACTUAL"):
            self.score(held)

    def test_signal_and_label_gap(self):
        del self.x["408"]
        held = self.freeze()
        self.assertEqual([q["step"] for q in held[:2]],[384,432])
        graded,missing,item = self.score(held)
        self.assertEqual((len(graded),missing,item["pair"],item["labels"]),(176,[],None,{}))
        self.labels.update(clean=False,missing=[4608])
        self.labels["base"].pop("4608")
        graded,missing,item = self.score(held)
        self.assertEqual((len(graded),missing,item["pair"],item["labels"]),(175,[4608],None,{}))
        self.assertEqual(len(held),176)
        self.assertEqual(sum(r["step"] in f.GRIDS["six"] for r in graded),59)

    def test_warmup_training_but_no_calibration(self):
        self.model = f.fit(rows(59))
        self.assertEqual(self.freeze(),[])
        graded,missing,item = self.score([])
        self.assertEqual((graded,missing,item["pair"],item["labels"]),([],[],[.25,.5],{}))
        self.model = dict(f.fit(rows()),through=self.session["previous_session"])
        with self.assertRaisesRegex(ValueError,"FLOW_MODEL"):
            self.freeze()

    def test_lag_and_registration(self):
        close = {}
        history = deque(maxlen=252)
        for n,s in enumerate(self.market[:63]):
            count,model = late_replay._roll(n,self.market,close,history,self.streams,self.cfg,f)
            self.assertEqual(count,0)
            self.assertEqual(model["n"],max(0,n-1))
            if n>=2:
                self.assertEqual(history[-1]["day"],self.market[n-2]["session_date"])
            d = s["session_date"]
            close[d] = dict(day=d,labels={},pair=[.25,.01])
        self.assertTrue(model["active"])
        empty = late_factor.total([])
        stats = f.tests([dict(day="2018-02-01",all=empty,six=empty)])
        self.assertEqual(stats["family"]["registered"],18)
        self.assertEqual(stats["primary"],"2019_all_without")
        self.assertFalse(stats["promotion"])
        self.assertIn("0 项可检验",flow_reports.family_note(stats["family"]))
        sample = deepcopy(stats["family"])
        name = next(iter(sample["unavailable"]))
        del sample["unavailable"][name]
        sample.update(test_count=1,q_adjusted={name:1.})
        self.assertIn("1 项可检验",flow_reports.family_note(sample))
        with self.assertRaisesRegex(ValueError,"FLOW_FAMILY"):
            flow_reports.family_note(dict(sample,test_count=18))
