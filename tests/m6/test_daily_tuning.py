"""HIST-17 arithmetic guardrails. No issuer or source fixtures."""
from copy import deepcopy
from datetime import date, timedelta
from unittest import TestCase

from trading_system import daily_tuning as trial, midquote_fit, run_policy
from trading_system.core import canonical


NAMES = ("w","x","y","z")


def day(i):
    return (date(2001,1,1)+timedelta(days=i)).isoformat()


def history(n,actual=1.):
    return [dict(day=day(i),values={k:dict(prediction=1.,actual=actual) for k in NAMES}) for i in range(n)]


def controls(mu):
    return dict(model=dict(mean_bps=mu,sigma_bps=2.,intervals=None),
                zero=dict(mean_bps=0.,sigma_bps=2.),market_beta=dict(mean_bps=-1.,sigma_bps=2.))


class DailyTuning(TestCase):
    def test_minimum_and_weights(self):
        h = history(30)
        self.assertFalse(trial.adjustment(h[:-1],NAMES,60)["active"])
        a = trial.adjustment(h,NAMES,60)
        self.assertTrue(a["active"])
        self.assertEqual(a["slope"],.625)
        self.assertEqual(set(a["weights"].values()),{1.})
        # 30 usable days, one prior weight of the same size.
        a = trial.adjustment(history(30,-8.),NAMES,60)
        self.assertEqual(a["slope"],.125)
        self.assertEqual(set(a["weights"].values()),{1.5})
        a = trial.adjustment(history(60,0.),NAMES,60)
        self.assertAlmostEqual(a["slope"],1/12)
        self.assertEqual(set(a["weights"].values()),{.7})
        a = history(30)
        for r in a:
            for v in r["values"].values():
                v["prediction"] = 0.
            r["values"]["x"]["actual"] = 2.
        f = trial.adjustment(a,NAMES,60)
        self.assertEqual(f["slope"],.25)
        self.assertAlmostEqual(f["weights"]["x"]**2,.5+.5*(.5*4+.5*1.75))
        self.assertAlmostEqual(f["weights"]["y"]**2,.5+.5*(.5+.5*1.75))

    def test_window_clip_and_rows(self):
        h = history(65)
        base = trial.adjustment(h,NAMES,60)
        h[4]["values"]["y"]["actual"] = -100.
        self.assertEqual(base,trial.adjustment(h,NAMES,60))
        self.assertNotEqual(base["weights"],trial.adjustment(h,NAMES,120)["weights"])
        h[-1]["values"] = {}
        self.assertEqual(trial.adjustment(h,NAMES,60)["n"],59)
        with self.assertRaisesRegex(ValueError,"DAILY_WIDTH"):
            trial.adjustment(h,NAMES,62)
        for broken in (h[::-1],h+h[-1:]):
            with self.assertRaisesRegex(ValueError,"DAILY_FIT_GRID"):
                trial.adjustment(broken,NAMES,60)
        h[-2]["values"]["z"]["actual"] = float("nan")
        with self.assertRaisesRegex(ValueError,"DAILY_NUMBER"):
            trial.adjustment(h,NAMES,60)
        del h[-2]["values"]["z"]
        with self.assertRaisesRegex(ValueError,"DAILY_FIT_GRID"):
            trial.adjustment(h,NAMES,60)

    def test_same_scale_and_raw_separation(self):
        fits = {n:trial.adjustment(history(60,-.5),NAMES,n) for n in (40,60,120)}
        a = trial.combinations(controls(-2.),fits,"y")
        self.assertEqual(a["joint"],[a["mean"][0],a["scale"][1]])
        self.assertEqual(a["matched"],[0.,a["joint"][1]])
        self.assertEqual(a["matched_beta"],[-1.,a["joint"][1]])
        self.assertEqual(a["fixed"],[-.5,a["joint"][1]])
        self.assertEqual(a["base"],[-2.,2.])
        self.assertLess(a["joint"][0],0)
        for key,x in (("mean_bps",1.),("mean_bps",False),("sigma_bps",0.)):
            f = controls(1.)
            f["zero"][key] = x
            with self.assertRaisesRegex(ValueError,"DAILY_CONTROLS"):
                trial.combinations(f,fits,"y")

    def test_causal_release_and_old_labels(self):
        streams = {k:{} for k in trial.TRACKED}
        settings = run_policy.overlay()
        for values in ({},None):
            self.assertFalse(trial.freeze(day(0),values,[],streams,settings)["trained"])
        f = {k:controls(i-2.) for i,k in enumerate(NAMES)}
        with self.assertRaisesRegex(ValueError,"DAILY_NAMES"):
            trial.freeze(day(58),f,history(60),streams,settings)
        held = trial.freeze(day(61),f,history(60),streams,settings)
        raw = canonical(held)
        labels = {k:dict(actual_bps=1.,hits=None) for k in NAMES}
        marks = {k:{s:midquote_fit._side(1.,[v["mean_bps"],v["sigma_bps"]]) for s,v in est.items()}
                 for k,est in f.items()}
        stats,row = trial.settle(held,labels,marks)
        self.assertEqual(stats["n"],4)
        self.assertEqual(stats["side"]["zero"]["votes"],0)
        self.assertEqual((stats["side"]["joint"]["hits"],stats["side"]["joint"]["votes"]),(1,3))
        self.assertEqual(streams["base"]["w"]["errors"],[])
        with self.assertRaisesRegex(ValueError,"DAILY_LAG"):
            trial.release(day(62),row,streams,settings)
        trial.release(day(61),row,streams,settings)
        self.assertEqual(streams["base"]["w"]["errors"],[1.5])
        self.assertEqual(canonical(held),raw)
        with self.assertRaisesRegex(ValueError,"DAILY_MATCH"):
            trial.settle(held,labels,{})
        altered = deepcopy(marks)
        altered["x"]["zero"]["error_bps"] += 1.
        with self.assertRaisesRegex(ValueError,"DAILY_PAIR"):
            trial.settle(held,labels,altered)
        labels["y"]["hits"] = {}
        with self.assertRaisesRegex(ValueError,"DAILY_NATIVE"):
            trial.settle(held,labels,marks)
        with self.assertRaisesRegex(ValueError,"DAILY_DUPLICATES"):
            trial.summary([stats,stats])
        self.assertIsNone(trial.summary([dict(day=day(10),n=0)]))
