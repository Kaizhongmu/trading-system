"""Deterministic replay recovery tests. Temporary in-process checks, no market samples."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system import depth_pair, early_archive, late_factor as factor, late_state
from trading_system import late_reports as reports, late_replay
from trading_system.core import canonical, decode, digest
from trading_system.shadow_exchange import private_read


def flat():
    days = early_archive.dates()
    history = [dict(day=d,pair=[1.,0.]) for d in days[-254:-2]]
    model = dict(through=days[-4],models={},version=digest(canonical({})))
    z = {d:{} for d in days[-2:]}
    report = dict(schema="HIST-18",pin="p",eligible=False,production_changed=False,
                  independent=False,orders=False,head="h",day_credit=0)
    state = dict(pin="p",head="h",day_credit=0,eligible=False,production=False,orders=False,
                 as_of=days[-1],through=days[-3],requires_verified_history=True,
                 history=history,fitted=factor.fit(history),
                 base=dict(eligible=False,orders=False,requires_verified_history=True,
                           day_credit=0,models=model,pending=z),
                 queue=z,risk_queue=z,joint_queue=z)
    return state,report,dict(method=factor.METHOD)


class State(TestCase):
    def test_retain_queues_and_eligibility(self):
        s,r,p = flat()
        self.assertEqual(late_state.validated(s,r,p),s)
        for v in (False,0.,1,None,"0"):
            self.assertFalse(late_state.no_credit(dict(day_credit=v)))
            with self.assertRaisesRegex(ValueError,"LATE_SCOPE"):
                late_state.validated(s,dict(r,day_credit=v),p)
        for bad in (dict(orders=0),dict(orders=True),dict(day_credit=False),dict(day_credit=1),
                    dict(eligible=0),dict(requires_verified_history=1),dict(requires_verified_history=False)):
            with self.assertRaises(ValueError):
                late_state.validated(dict(s,base=dict(s["base"],**bad)),r,p)
        for key,value in (("orders",True),("requires_verified_history",False),("day_credit",1),
                          ("through",s["as_of"]),("queue",{}),("head","none"),("fitted",None)):
            with self.assertRaises(ValueError):
                late_state.validated(dict(s,**{key:value}),r,p)
        same = deepcopy(s)
        same["history"][0]["pair"][1] = -1
        with self.assertRaises(ValueError):
            late_state.validated(same,r,p)

    def test_fraction_restore(self):
        raw = depth_pair.new_errors()
        v = depth_pair._stream(raw,"model","384")
        v["errors"] = [0.,.1,2.]
        data = depth_pair.serial(raw)
        self.assertEqual(raw,late_state._decode(data))
        for key,value in (("rates",{"80":"1/2"}),("errors",[-1.]),("errors",[0]*121),
                          ("clipped",{"80":-1,"90":0})):
            other = deepcopy(data)
            other["model"]["384"][key] = value
            with self.assertRaises(ValueError):
                late_state._decode(other)

    def test_auxiliary_book_holds_missing_and_conflicting_labels(self):
        d = "2001-01-02"
        first = dict(step=384,slot_end=d+"T10:02:00-05:00",horizon_end=d+"T10:08:00-05:00")
        forecast = dict(step=384,sides=dict(joint=[.1,2.],zero=[0.,3.],current=[.2,2.]),
                        bands=dict(joint=None))
        labels = dict(base={},scores={},missing=[384],day=d)
        with TemporaryDirectory() as tmp:
            p = Path(tmp).resolve(strict=True)
            evidence = late_state.Prices(p,"pin")
            with self.assertRaises(ValueError):
                evidence.issue(d,"issued","version",[first],[])
            evidence.issue(d,"issued","version",[first],[forecast])
            with self.assertRaises(ValueError):
                evidence.issue(d,"issued","version",[first],[forecast])
            with self.assertRaises(ValueError):
                evidence.close(d,"receipt",dict(labels,missing=[]),dict(n=0))
            evidence.close(d,"receipt",labels,dict(n=0))
            evidence.finish(dict(pin="pin",all=dict(sessions=1,base_issued=1,base_n=0)))
            close = decode(private_read(p/(d+".close.json")))
            self.assertEqual(close["actual_bps"],[None])
            self.assertNotIn("actual_bps",decode(private_read(p/(d+".issue.json"),close["issue"])))

    def test_empty_month_remains_renderable(self):
        empty = factor.total([])
        row = dict(day="2001-01-02",all=empty,six=empty,slope=None,version=None,
                   cutoff=None,train_days=0,base_refit=False,base_issued=0,base_n=0,cycles=0,
                   checkpoints=1,alert=False,regular=True,issued=0,missing=0,refit=False,
                   change=False,matured_pair=False,applied=0,reason="BASE_WARMUP",market_gap=None)
        s = late_replay._aggregate([row])
        self.assertIn("底模预热",reports._details([row]))
        self.assertIn("—",reports.stats(s))
        self.assertNotIn("None",reports.charts([row]))
        self.assertEqual(s["all"]["scored"],0)
        self.assertIsNone(s["all"]["sides"]["with"]["log"])
