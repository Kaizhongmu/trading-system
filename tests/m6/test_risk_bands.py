"""Arithmetic and chronology probes, never broker or evaluation evidence."""
from collections import deque
from datetime import date, timedelta
from math import fsum, sqrt
from unittest import TestCase

from trading_system import calibration_archive as archive, depth_archive, intraday_tuning
from trading_system import live_policy, risk_replay as replay, risk_bands as b, risk_reports
from trading_system import run_policy, late_factor
from trading_system.core import canonical, digest, instant


def observations(n=30, x=2.):
    return [dict(day=(date(2001,1,1)+timedelta(days=i)).isoformat(),
                 pair=[[1.,0.,0.],[x,0.,0.]]) for i in range(n)]


def plan():
    days,_ = risk_reports._calendar()
    settings = run_policy.overlay()
    return dict(schema="HIST-20",clock="America/New_York",method=b.METHOD,refs=b.REFS,holdout_access=False,
                registered_at="2020-11-01T12:00:00-05:00",settings={k:settings[k] for k in ("S22","T09","T14")},
                basis=intraday_tuning.TUNE_POLICY,rule=live_policy.live_settings()["R02"],
                base=depth_archive.POLICY,orders=False,production=False,independent=False,
                eligible=False,day_credit=0,approved_articles=0,dates=digest(canonical(days)),count=len(days))


def series():
    day = "2001-03-15"
    points = [dict(step=k,route="WITHOUT_ONLY",sides=dict(joint=[.25,w],current=[.5,1.],
                    zero=[0.,2.],matched=[0.,w])) for k,w in zip(b.SLOTS,[.7,1.,1.3]*59)]
    actual = {str(k):{"without":{"actual_bps":.75},"zero":{"actual_bps":.75}} for k in b.SLOTS}
    labels = dict(day=day,scores={},base=actual,missing=[],clean=True)
    clock = dict(open_at=day+"T09:30:00-05:00",close_at=day+"T16:00:00-05:00",
                 session_type="regular",previous_session="2001-03-14")
    return points,labels,clock


def frozen(pts,clock,model=None):
    if model is None:
        model = b.fit(observations())
    return b.freeze(clock,pts,model,None,{k:{} for k in b.BANDS},plan()["settings"])


class RiskBands(TestCase):
    def test_lagged_shrinkage_full_horizon_and_missing_day(self):
        self.assertIsNone(b.fit(observations(29))["multipliers"])
        points = observations()
        actual = b.fit(points)
        w = fsum(2**(-i/20) for i in range(30))
        g = (w*2+10)/(w+10)
        self.assertAlmostEqual(actual["grand"],g)
        self.assertAlmostEqual(actual["multipliers"][0],sqrt((w*2+5*g)/(w+5)))
        self.assertAlmostEqual(actual["multipliers"][1],sqrt(g))
        self.assertEqual(b.fit(observations(x=500.))["multipliers"],[1.5]*3)
        self.assertEqual(b.fit(observations(x=0.))["multipliers"][0],.75)
        hole = b.fit([*points,dict(day="2001-02-02",pair=None)])
        self.assertEqual(hole["n"],30)
        self.assertNotEqual(actual["version"],hole["version"])
        self.assertAlmostEqual(hole["exposure"][0],w*2**(-1/20))
        self.assertEqual(hole["through"],points[-1]["day"])
        for wrong in (points+points,observations(61),list(reversed(points))):
            with self.assertRaises(ValueError):
                b.fit(wrong)

    def test_exposure_input(self):
        for pair in (([1.,0.,0.],[1.,1.,0.]),([.1,0.,0.],[0.]*3),
                     ([1.,0.,0.],[float("inf"),0.,0.]),([True,0.,0.],[0.]*3)):
            with self.assertRaisesRegex(ValueError,"BAND_MOMENT"):
                b.fit([dict(day="2001-01-02",pair=pair)])

    def test_only_sigma_moves(self):
        pts,labels,clock = series()
        for x,j in ((.799,0),(.8,1),(1.,1),(1.25,1),(1.251,2)):
            self.assertEqual(b.bucket(dict(sides=dict(joint=[.25,x],current=[.5,1.]))),j)
        model = b.fit(observations())
        held = frozen(pts,clock,model)
        self.assertEqual(len(held),177)
        self.assertEqual(instant(held[0]["start"]),instant("2001-03-15T10:02:00-05:00"))
        self.assertEqual(instant(held[-1]["end"]),instant(clock["close_at"]))
        for item,p in zip(held,pts):
            s = item["sides"]
            self.assertEqual(s["without"],p["sides"]["joint"])
            self.assertEqual(s["with"][0],s["without"][0])
            self.assertEqual(s["with"][1],s["without"][1]*model["multipliers"][item["group"]])
            self.assertEqual(s["matched"],[0.,s["with"][1]])
        actual,missing,new = b.settle(labels["day"],held,pts,None,labels,model=b.fit(observations()))
        self.assertFalse(missing)
        self.assertEqual(len(new["labels"]),177)
        self.assertEqual(new["pair"][0],[1/3]*3)
        for j,w in enumerate((.7,1.,1.3)):
            self.assertAlmostEqual(new["pair"][1][j],(.5/w)**2/3)
        total = late_factor.total(actual)["sides"]
        for k in ("hits","votes","absolute","square"):
            self.assertEqual(total["with"][k],total["without"][k])
        self.assertNotEqual(total["with"]["log"],total["without"]["log"])

    def test_prefix_keeps_predictions_but_no_bad_feedback(self):
        pts,labels,clock = series()
        held = frozen(pts,clock)
        self.assertEqual(frozen(pts[:16],clock),held[:16])
        labels.update(clean=False,base={str(k):labels["base"][str(k)] for k in b.SLOTS[:13]},
                      missing=list(b.SLOTS[13:16]))
        actual,gaps,feedback = b.settle(labels["day"],held[:16],pts[:16],None,labels,model=b.fit(observations()))
        self.assertEqual(len(actual),13)
        self.assertEqual(gaps,list(b.SLOTS[13:16]))
        self.assertIsNone(feedback["pair"])
        self.assertFalse(feedback["labels"])
        with self.assertRaises(ValueError):
            frozen(pts,clock,dict(b.fit(observations()),through=clock["previous_session"]))

    def test_no_predictions_during_training_still_learns(self):
        pts,labels,clock = series()
        held = frozen(pts,clock,b.fit(observations(29)))
        self.assertFalse(held)
        actual,missing,feedback = b.settle(labels["day"],held,pts,None,labels,model=b.fit(observations(29)))
        self.assertEqual((actual,missing,feedback["labels"]),([],[],{}))
        self.assertTrue(feedback["pair"])
        self.assertEqual(b.reason(clock,dict(complete=True),True,dict(active=False)),"SCALE_WARMUP")

    def test_reject_tampered_close_before_feedback(self):
        pts,labels,clock = series()
        model = b.fit(observations())
        for bad in (False,0.,1,2):
            held = frozen(pts,clock,model)
            held[0]["group"] = bad
            with self.assertRaisesRegex(ValueError,"BAND_MEAN"):
                b.settle(labels["day"],held,pts,None,labels,model=model)
        held = frozen(pts,clock,model)
        # Changing both scales together defeated comparison of the two forecasts alone.
        for key in ("with","matched"):
            held[0]["sides"][key][1] *= 1.002
        with self.assertRaisesRegex(ValueError,"BAND_MEAN"):
            b.settle(labels["day"],held,pts,None,labels,model=model)
        with self.assertRaisesRegex(ValueError,"BAND_ACTIVATION"):
            b.settle(labels["day"],[],pts,None,labels,model=model)
        with self.assertRaisesRegex(ValueError,"BAND_VERSION"):
            b.settle(labels["day"],held,pts,None,labels,model=dict(model,multipliers=[1.]*3))
        with self.assertRaisesRegex(ValueError,"BAND_LOCK"):
            frozen(pts,clock,dict(model,active=1))

    def test_isolation_and_missing_maturity(self):
        days = ["2001-01-03","2001-01-04","2001-01-05"]
        grid = [dict(session_date=d,session_type="regular",open_at=d+"T09:30:00-05:00",
                     close_at=d+"T16:00:00-05:00") for d in days]
        pending = {d:dict(day=d,pair=None,labels={}) for d in days[:2]}
        history = deque(maxlen=60)
        self.assertEqual(b.advance(2,grid,history,pending,{},{}),0)
        self.assertEqual(history[-1],dict(day=days[0],pair=None))
        self.assertEqual(list(pending),days[1:2])
        with self.assertRaisesRegex(ValueError,"LATE_DELAY"):
            b.advance(2,grid,history,pending,{},{})

    def test_no_blind_test_or_live_credit(self):
        p = plan()
        archive.bind(p,b.METHOD,b.REFS)
        for alt in (dict(holdout_access=True),dict(holdout_access=0),dict(eligible=0),
                    dict(orders=0),dict(day_credit=False),dict(method=dict(b.METHOD,orders=0)),
                    dict(method=dict(b.METHOD,half_life=1)),dict(refs=[])):
            with self.assertRaises(ValueError):
                archive.bind(dict(p,**alt),b.METHOD,b.REFS)
        days,short = risk_reports._calendar()
        self.assertEqual((len(days),len(short)),(2426,20))
        sample = observations(60)
        for r,d in zip(sample,days[-62:-2]):
            r["day"] = d
        queues = {d:{} for d in days[-2:]}
        base = dict(version=digest(canonical({})),models={},through=days[-3])
        state = dict(pin="p",head="h",as_of=days[-1],through=days[-3],requires_verified_history=True,
                     history=sample,fitted=b.fit(sample),queue=queues,risk_queue=queues,
                     joint_queue=queues,base=dict(models=base,pending=queues,eligible=False,
                                                 orders=False,day_credit=0,requires_verified_history=True),
                     eligible=False,production=False,orders=False,day_credit=0)
        r = dict(pin="p",schema="HIST-20",head="h",day_credit=0,eligible=False,orders=False,
                 independent=False,production_changed=False)
        self.assertEqual(replay.validated(state,r,p,days),state)
        for change in (dict(history=sample[1:]),dict(through=days[-2]),dict(queue={}),
                       dict(fitted=dict(state["fitted"],multipliers=[1.]*3)),dict(orders=0)):
            with self.assertRaises(ValueError):
                replay.validated(dict(state,**change),r,p,days)
        with self.assertRaises(ValueError):
            replay.validated(state,r,p,[*days[:-1],b.METHOD["exclude_from"]])

    def test_replay_is_not_live_or_promotion(self):
        empty = late_factor.total([])
        result = b.tests([dict(day="2026-03-04",all=empty,six=empty)])
        self.assertEqual(result["family"]["registered"],60)
        self.assertEqual(result["family"]["test_count"],0)
        self.assertEqual(result["primary"],b.METHOD["primary"])
        self.assertIs(result["promotion"],False)
        with self.assertRaisesRegex(ValueError,"BAND_LOGS"):
            replay.run(output=None,price_logs=None)
