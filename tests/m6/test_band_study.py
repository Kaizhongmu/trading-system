"""Isolated presentation checks. No live inputs, registration or holdout."""
from collections import deque
from copy import deepcopy
from html import escape
from unittest import TestCase

from desktop import band_study, paired_projection, refresh_release
from trading_system import intraday_tuning, late_factor, risk_bands
from trading_system.core import canonical, digest


def example(active=True):
    day = "2001-03-15"
    history = [dict(day=f"2001-01-{k:02d}",pair=[[.5,.25,.25],[1.,.5,.5]])
               for k in range(1,31 if active else 30)]
    model = risk_bands.fit(history)
    session = dict(session_type="regular",previous_session="2001-03-14",open_at=day+"T09:30:00-05:00",
                   close_at=day+"T16:00:00-05:00")
    original = [dict(step=k,route="WITHOUT_ONLY",sides=dict(joint=[.2,1.],current=[.4,1.],
                     zero=[0.,1.3],matched=[0.,1.])) for k in risk_bands.SLOTS]
    points = [{"without":dict(actual_bps=.6),"zero":dict(actual_bps=.6)} for _ in original]
    labels = dict(day=day,base=dict(zip(map(str,risk_bands.SLOTS),points)),scores={},missing=[],clean=True)
    held = risk_bands.freeze(session,original,model,None,{a:{} for a in risk_bands.BANDS},
                             {"S22":{"window_sessions":120}})
    marks,gaps,updates = risk_bands.settle(day,held,original,None,labels,model=model)
    issue = dict(model=model,forecasts=held,x=None,version="a"*64)
    out = dict(actual=marks,missing=gaps,feedback=updates)
    slots = [[k,forecast["start"],forecast["end"],[.2,1.],[.4,1.],[0.,1.3],None]
             for k,forecast in zip(risk_bands.SLOTS,held or [{}]*177)] if active else [
                 [k,None,None,[.2,1.],[.4,1.],[0.,1.3],None] for k in risk_bands.SLOTS]
    opened = dict(rows=slots)
    closing = dict(actual_bps=[.6]*177,missing=[])
    row = dict(day=day,regular=True,market_gap=None,groups=[0,len(held),0],issued=len(held),missing=0,
               all=late_factor.total(marks),six=late_factor.total(marks[::3]),slope=None,version=model["version"],
               exposure=model["exposure"],multipliers=model["multipliers"],train_days=model["n"],refit=active,
               change=False,reason=None if active else "SCALE_WARMUP",base_refit=True,base_issued=177,
               cutoff=history[-1]["day"])
    return row,issue,out,opened,closing,history


class BandDisplay(TestCase):
    def test_price_support_for_warmup_and_issued(self):
        for active in (True,False):
            valid = example(active)[:5]
            paired_projection._bands(*valid)
            for edit in (lambda r,i,u,p,q:p["rows"][0].__setitem__(4,[.4,2.]),
                         lambda r,i,u,p,q:q["actual_bps"].__setitem__(0,.9),
                         lambda r,i,u,p,q:u["feedback"].update(pair=None),
                         lambda r,i,u,p,q:r.update(groups=[0.,0.,0.])):
                case = deepcopy(valid)
                edit(*case)
                with self.assertRaises(ValueError):
                    paired_projection._bands(*case)

    def test_causal_model_and_payload(self):
        for active in (True,False):
            r,issue,out,_,_,history = example(active)
            dates = [v["day"] for v in history]+["2001-03-14",r["day"]]
            prior = dict(n=177,side={k:intraday_tuning._totals() for k in intraday_tuning.NAMES},
                         bands=dict(joint=intraday_tuning._coverage()))
            def step(row):
                return band_study._step(len(dates)-1,row,issue,out["feedback"],prior,dates,set(),
                         deque(history[:-1]),{dates[-3]:history[-1]["pair"]},None)
            model,record = step(r)
            self.assertEqual(model,issue["model"])
            self.assertEqual(record["groups"],[0,len(out["actual"]),0])
            self.assertNotIn("forecasts",record)
            self.assertNotIn("exposure",record)
            self.assertNotIn("pair",record)
            for override in (dict(train_days=1),dict(change=True),dict(slope=0),dict(refit=int(active)),
                             dict(multipliers=[1.]*3),dict(regular=1)):
                with self.assertRaises(ValueError):
                    step(dict(r,**override))

    def test_unique_parent_and_receipts(self):
        base = dict(schema="HIST-03",eligible=False,day_credit=0,late=[],flow=[],late_at="",flow_at="",risk=[])
        def read(doc):
            raw = canonical(doc)
            page = ('<template id="replay-data">'+escape(raw.decode())+'</template>').encode()
            return band_study._parent(page,dict(schema="HIST-03",projection_sha256=digest(raw),day_credit=0))
        self.assertEqual(read(base),base)
        for k in ("late","flow_at"):
            with self.assertRaises(ValueError):
                read({a:v for a,v in base.items() if a!=k})
        for extra in (dict(day_credit=False),dict(bands=[]),dict(bands_at=None)):
            with self.assertRaises(ValueError):
                read(dict(base,**extra))
        parent = dict(day_credit=0,projection_sha256="p")
        refs = (("source","result","plan","locked","note","witness"),("price","book"),"f"*64)
        value = band_study.lineage(parent,refs)
        self.assertEqual(value["paired_projection"],"p")
        self.assertEqual(value["bands_price_sha256"],"book")
        self.assertEqual(value["bands_receipt_sha256"],"witness")
        self.assertNotIn("source",str(value))
        for extra in (dict(bands=refs[:2]),dict(bands=[*refs]),dict(bands=refs,replay=(1,)*5)):
            with self.assertRaisesRegex(ValueError,"BAND_INPUTS"):
                refresh_release.create_release(None,None,None,template=("dummy",),**extra)
