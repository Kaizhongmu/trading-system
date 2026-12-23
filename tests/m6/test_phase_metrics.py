"""Isolated arithmetic and grid boundaries only. Never historical observations."""
from copy import deepcopy
from math import log, pi, sqrt
from statistics import NormalDist
from unittest import TestCase

from trading_system import phase_metrics as pm, risk_bands, training
from trading_system.tuning_reports import hac_pairs


def point(step):
    scales = dict.fromkeys(pm.ARM,2.)
    scales.update(base=1.,fast=1.5,slow=2.5)
    return dict(step=step,mu=1.,sd=scales,cell=8,aci={"80":[0.,2.],"90":[-1.,3.]})


def row(day,values):
    steps = risk_bands.SLOTS[:len(values)]
    return dict(day=day,grids=pm.grade([point(s) for s in steps],dict(zip(steps,values))))


class PhaseMetrics(TestCase):
    def test_gaussian_and_aci_are_separate(self):
        p = point(384)
        g = pm.grade([p],{384:5.})["all"]
        self.assertEqual((g["n"],g["issued"],g["days"]),(1,1,1))
        for k,v in g["side"].items():
            err = 5. if k=="zero" else 4.
            sd = p["sd"][k]
            self.assertAlmostEqual(v["log_score"],-.5*(log(2*pi*sd*sd)+(err/sd)**2))
            self.assertEqual((v["mae"],v["rmse"]),(err,err))
            self.assertEqual((v["hits"],v["votes"]),(0,0) if k=="zero" else (1,1))
            for q,tail,penalty in (("80",.90,10),("90",.95,20)):
                rad = NormalDist().inv_cdf(tail)*sd
                self.assertEqual(v["h"+q],int(err<=rad))
                self.assertAlmostEqual(v["w"+q],2*rad)
                self.assertAlmostEqual(v["score"+q],2*rad+penalty*max(0.,err-rad))
        self.assertIsNone(g["side"]["zero"]["accuracy"])
        self.assertEqual(g["aci"],dict(n=1,h80=0,h90=0,coverage80=0.,coverage90=0.,
                                       w80=2.,w90=4.,score80=32.,score90=44.))

    def test_fixed_clock_after_removing_each_step(self):
        slots = risk_bands.SLOTS
        points = [point(s) for s in slots]
        for skip in slots:
            # Dropping a label cannot shift a surviving slot onto the six-minute grid.
            labels = {s:float(s) for s in slots if s!=skip}
            result = pm.grade(points,labels)
            for k,grid in risk_bands.GRIDS.items():
                expected = [s for s in grid if s!=skip]
                g = result[k]
                self.assertEqual((g["issued"],g["n"],g["missing"]),(len(grid),len(expected),int(skip in grid)))
                self.assertAlmostEqual(g["side"]["zero"]["mae"],sum(expected)/len(expected))
        for i in range(len(points)):
            with self.assertRaises(ValueError):
                pm.grade(points[:i]+points[i+1:],{slots[i]:1.})

    def test_empty_prefix_no_labels_and_zero_votes(self):
        empty = pm.grade([],{})
        self.assertEqual(empty,pm.summary([]))
        g = pm.grade([point(384),point(408)],{})
        self.assertEqual((g["all"]["missing"],g["six"]["missing"]),(2,1))
        self.assertIsNone(g["all"]["side"]["primary"]["log_score"])
        self.assertIsNone(g["six"]["aci"]["coverage90"])
        points = [dict(point(384),aci=None),dict(point(408),mu=0.)]
        all_grid = pm.grade(points,{384:0.,408:3.})["all"]
        self.assertEqual(all_grid["aci"]["n"],1)
        self.assertEqual(all_grid["aci"]["coverage90"],1.)
        self.assertEqual(all_grid["aci"]["coverage80"],0.)
        self.assertIsNone(all_grid["side"]["primary"]["accuracy"])

    def test_equal_day_and_pooled_errors(self):
        a = row("2000-01-03",[2.])
        points = [dict(point(s),aci=None) for s in risk_bands.SLOTS[:3]]
        b = dict(day="2000-01-05",grids=pm.grade(points,{384:-2.,408:-2.,432:0.}))
        result = pm.summary([a,row("2000-01-04",[]),b])["all"]
        self.assertEqual((result["days"],result["n"],result["aci"]["n"]),(2,4,1))
        x,y = (r["grids"]["all"]["side"]["primary"]["log_score"] for r in (a,b))
        v = result["side"]["primary"]
        self.assertAlmostEqual(v["log_score"],(x+y)/2)
        self.assertAlmostEqual(v["slot_log_score"],(x+3*y)/4)
        self.assertEqual((v["mae"],v["hits"],v["votes"],v["accuracy"]),(2.,1,3,1/3))
        self.assertAlmostEqual(v["rmse"],sqrt(5))

    def test_all_registered_tests_with_calendar_gaps(self):
        days = ["2026-01-"+d for d in ("02","05","06","07","08","09","12","13")]
        rows = [row("2025-12-31",[7.])]+[row(day,[] if i==2 else [float(i),1.]) for i,day in enumerate(days)]
        out = pm.inference(rows)
        self.assertEqual(out["primary"],"2026_all_primary_base")
        self.assertEqual(out["family"]["registered"],28)
        self.assertEqual(out["family"],training.family_tests(list(out["tests"]),out["tests"]))
        self.assertEqual(out["tests"]["full_all_fast_base"]["paired_sessions"],8)
        self.assertEqual(out["tests"]["2026_six_slow_base"]["paired_sessions"],7)
        self.assertEqual(out["tests"]["full_all_primary_global"]["reason"],"NO_STANDARD_ERROR")
        self.assertIsNone(out["tests"]["full_all_primary_level"]["q"])
        test = out["tests"][out["primary"]]
        self.assertEqual(list(test["excluded_sessions"]),[days[2]])
        self.assertEqual(test["q"],out["family"]["q_adjusted"][out["primary"]])
        pairs = {}
        for i,r in enumerate(rows[1:]):
            g = r["grids"]["all"]
            if g["n"]:
                pairs[i] = g["side"]["primary"]["log_score"]-g["side"]["base"]["log_score"]
        self.assertAlmostEqual(test["nw5"],hac_pairs(pairs))
        self.assertNotAlmostEqual(test["nw5"],hac_pairs(dict(enumerate(pairs.values()))))
        self.assertEqual(pm.inference([])["family"]["test_count"],0)

    def test_invalid_even_without_label_and_off_six_grid(self):
        bad = point(408)
        for edit in (dict(step=408.),dict(step=384),dict(cell=True),dict(cell=9),dict(mu=float("nan")),
                     dict(sd=dict(bad["sd"],zero=1.)),dict(sd=dict(bad["sd"],slow=0)),
                     dict(sd=dict(bad["sd"],time=True)),dict(sd=dict(bad["sd"],fast=float("inf"))),
                     dict(aci={"80":[0,3],"90":[1,4]}),dict(aci={"80":[0,1],"90":[False,2]})):
            with self.assertRaises(ValueError):
                pm.grade([point(384),dict(bad,**edit)],{384:1.})
        for labels in ({384.:1.},{384:True},{384:float("inf")},{408:1.},{"384":1.}):
            with self.assertRaises(ValueError):
                pm.grade([point(384)],labels)
        r = row("2000-01-03",[1.])
        for fn in (pm.summary,pm.inference):
            with self.assertRaises(ValueError):
                fn([r,r])
            for change in (lambda g:g.pop("side"),lambda g:g["side"]["primary"].update(accuracy=True),
                           lambda g:g.update(missing=1),lambda g:g["side"]["zero"].update(votes=1),
                           lambda g:g["aci"].update(n=2),lambda g:g["side"]["fast"].update(mae=1.)):
                copy = deepcopy(r)
                change(copy["grids"]["all"])
                with self.assertRaises(ValueError):
                    fn([copy])
