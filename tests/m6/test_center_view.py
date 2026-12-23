"""Synthetic witnesses and aligned scores. No market input or publication."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from desktop import center_view as ui, refresh_release
from trading_system.core import canonical, decode, digest


def _example(n=60):
    g = ui.study._blank()
    g["n"] = 2
    for key,s in g["side"].items():
        s.update(log_sum=-3.,abs_sum=2.,square_sum=2.,hits=int(key!="zero"),votes=2*int(key!="zero"),
                 h80=1,h90=2)
    for k in ui.study.BANDS:
        g["paired"][k].update(n=2,old=1,new=1)
        g["bands"][k].update(n=2,h80=1,h90=2)
    active = n>=60
    row = dict(day="day",reason="INTERRUPTED",full=False,active=active,n=n,issued=5 if active else 0,
               version="a"*64 if active else None,params="PRIVATE",**ui.replay.LIMITS)
    row["grids"] = {k:deepcopy(g) if active else ui.study._blank() for k in ("all","six")}
    base = dict(day="day",issued=5,reason="INTERRUPTED")
    for k in ("all","six"):
        base[k] = dict(n=2,log=-3.,matched=-3.,absolute=2.,square=2.,hits=1,votes=2,g80=1,g90=2)
    return row,base


class CenterView(TestCase):
    def test_minimal_paired_arrays_and_gaps(self):
        r,b = _example()
        b["all"]["log"] += 1e-14
        result = ui._project(r,b)
        self.assertEqual(result["version"],"a"*12)
        self.assertNotIn("PRIVATE",str(result))
        self.assertEqual(result["all"],[2,2.,[-3.,2.,1,2],[-3.,2.,1,2],
                                      [-3.,2.,1,2,2,1,1,2,1,2],[-3.,2.,1,2,2,1,1,2,1,2]])
        self.assertEqual(result["six"],result["all"])
        for field in ("log","matched","absolute","square","hits","votes","g80","g90","n"):
            with self.assertRaises(ValueError):
                ui._project(r,dict(b,six=dict(b["six"],**{field:4})))
        for change in (dict(active=1),dict(full=True),dict(day_credit=False),dict(issued=4),dict(day="d")):
            with self.assertRaises(ValueError):
                ui._project(dict(r,**change),b)
        for group,k,field,v in (("side","clock","log_sum",float("inf")),("side","center","votes",True),
                                  ("paired","clock","old",2),("bands","center","h90",0)):
            bad = deepcopy(r)
            bad["grids"]["all"][group][k][field] = v
            with self.assertRaises(ValueError):
                ui._project(bad,b)

    def test_no_warmup_issues_or_invented_full_days(self):
        r,b = _example(59)
        self.assertEqual(ui._project(r,b),dict(day="day",n=59,version=None,all=None,six=None))
        for change in (dict(issued=5),dict(version="x"*64),dict(full=True),dict(active=True)):
            with self.assertRaises(ValueError):
                ui._project(dict(r,**change),b)
        r.update(full=True,reason=None)
        b.update(reason=None,issued=len(ui.study.STEPS))
        self.assertIsNone(ui._project(r,b)["all"])
        with self.assertRaises(ValueError):
            ui._project(r,dict(b,issued=0))
        r["grids"]["all"]["side"]["old"]["hits"] = 1
        with self.assertRaises(ValueError):
            ui._project(r,b)

    def test_bound_clock_and_external_proof(self):
        pin,clock = "a"*64,"b"*64
        origin = dict(plan=pin,summary=pin,price=pin,review=pin,head=pin)
        manifest = dict(bands_plan_sha256=pin,bands_sha256=pin,bands_receipt_sha256=pin,bands_price_sha256=pin)
        refs = ("source",pin,"protocol",pin,"review",pin)
        after = "2020-01-01T00:00:00Z"
        days = ["d1","d2","d3"]
        args = (refs,manifest,after,days)
        common = dict(schema="HIST-24",**ui.replay.LIMITS)
        plan = dict(common,registered_at="2020-01-02T00:00:00Z",clock=clock,origin=origin,method=ui.study.METHOD)
        first = dict(pin=pin,clock=clock,parent=origin,rule=ui.study.identity(),**ui.replay.LIMITS)
        doc = dict(common,pin=pin,head=pin,state=pin,origin=digest(canonical(first)),promotions=0,eliminations=0)
        proof = dict(common,plan=pin,summary=pin,head=pin,state=pin,days=3,verified=True,clock=clock,
                     last="d3",through="d1",files=12+ui.study.METHOD["months"],checked="2020-01-03T00:00:00Z",
                     checks=dict(checks=24,preseal=3,denied=0,postprefix_reads=0,raw_tape_reads=0))
        with patch.object(ui.replay_candidate,"read_locked",return_value=plan), \
             patch.object(ui.replay,"read_results",return_value=(doc,[dict(day=d) for d in days])), \
             patch.object(ui,"private_read",side_effect=lambda *_:canonical(proof)):
            self.assertEqual(ui._read(*args)[0],"2020-01-02T19:00:00.000000-05:00")
            for source in (proof,doc,plan):
                for k in ui.replay.LIMITS:
                    with patch.dict(source,{k:False if k=="day_credit" else 0}),self.assertRaises(ValueError):
                        ui._read(*args)
            for source,change in ((plan,dict(registered_at=after)),(origin,dict(price=clock)),
                    (doc,dict(origin=pin)),(proof,dict(verified=1)),(proof,dict(clock=pin)),
                    (proof,dict(through="d2")),(proof,dict(files=0)),(proof["checks"],dict(raw_tape_reads=False)),
                    (proof["checks"],dict(checks=18))):
                with patch.dict(source,change),self.assertRaises(ValueError):
                    ui._read(*args)

    def test_projection_preserves_parent_and_exclusivity(self):
        r,b = _example()
        value = dict(schema="HIST-03",day_credit=0,eligible=False,risk=[],pool=[1],pool_at="a",
                     bands=[b],bands_at="b",policy=[dict(day="day")],policy_at="after")
        page = b'<template id="replay-data">'+canonical(value)+b'</template>'
        base = dict(schema=value["schema"],day_credit=0,projection_sha256=digest(canonical(value)))
        refs = ("PRIVATE","a"*64,"PRIVATE","b"*64,"PRIVATE","c"*64)
        with patch.object(ui.risk_reports,"_calendar",return_value=(["day"],[])), \
             patch.object(ui,"_read",return_value=("now",[r])) as read:
            raw = ui.overlay(page,base,refs)
            read.assert_called_once_with(refs,base,"after",["day"])
        result = decode(raw)
        self.assertEqual(result.pop("center_at"),"now")
        self.assertEqual(result.pop("center"),[ui._project(r,b)])
        self.assertEqual(result,value)
        link = ui.lineage(base,(refs,digest(raw)))
        self.assertEqual(link["policy_projection"],base["projection_sha256"])
        self.assertEqual(link["center_receipt_sha256"],"c"*64)
        self.assertNotIn("PRIVATE",str(link))
        for change in (dict(center=(refs,digest(raw)),policy=(refs*2,digest(raw))),
                       dict(center=(refs[:-1],digest(raw))),dict(center=(refs,"x"))):
            with self.assertRaisesRegex(ValueError,"CENTER_INPUTS"):
                refresh_release.create_release(None,None,None,template=("t",),**change)
