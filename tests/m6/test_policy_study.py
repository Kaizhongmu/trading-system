"""Synthetic daily replay only. No tape, private data or publication."""
from copy import deepcopy
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from desktop import policy_study as ui, refresh_release
from trading_system.core import canonical, decode, digest


def _rows():
    bands,rows,intervals = [],[],[]
    for i in range(66):
        day = str(i)
        status = "scheduled" if i<=62 else "quarantine" if i==63 else "ordinary"
        complete = i<62
        reason = None if complete else "GAP"
        issued = 3 if complete else int(i==62)
        history = min(62,max(0,i-1))
        common = dict(day=day,cap=str(i-2) if i>=2 else None,status=status,matured=2<=i<=63,
                      version="a"*64,**ui.policy_replay.LIMITS)
        points,pairs = [],[]
        for j in range(issued):
            tick = dict(step=3192+24*j,lead=4-2*j)
            base = dict(hits={"80":False,"90":True},span={"80":2.,"90":4.})
            points.append(dict(tick,log=dict(control=-3.+j,fixed=-2.,adaptive=-1.),
                               sides=dict(adaptive=base),y="PRIVATE"))
            if history>=40:
                raw = {"80":dict(width=2.,hit=False,score=5.),"90":dict(width=4.,hit=True,score=4.)}
                alt = {"80":dict(width=3.,hit=True,score=3.),"90":dict(width=5.,hit=True,score=5.)}
                pairs.append(dict(tick,metrics=dict(reference=raw,control=alt,adaptive="PRIVATE")))
        bands.append(dict(day=day,all=dict(n=117+issued),issued=177 if complete else 117+issued,reason=reason))
        rows.append(dict(common,receipt=day,through=str(history-1) if history else None,n=min(history,60),
                         complete=complete,reason=reason,active=history>=15,scale=1.5,issued=issued,grades=points))
        intervals.append(dict(common,n=history,active=history>=40,grades=pairs,independent=False,
                              through=rows[-1]["through"],parent=day,scored=len(points),full=complete))
    return bands,rows,intervals


class PolicyStudy(TestCase):
    def setUp(self):
        method = patch.dict(ui.policy_windows.METHOD,events=63,exception="63")
        method.start()
        self.addCleanup(method.stop)

    def test_paired_cells_and_delayed_history(self):
        rows = ui._project(*_rows())
        self.assertNotIn("PRIVATE",str(rows))
        self.assertEqual(rows[2]["history"],1)
        self.assertEqual(rows[2]["control"],-2.)
        self.assertIsNone(rows[40]["interval"])
        result = rows[41]["interval"]
        self.assertEqual(result["n"],3)
        self.assertEqual(result["baseline"],dict(h80=0,h90=3,w80=2.,w90=4.,s80=5.,s90=4.))
        self.assertEqual(result["candidate"]["h80"],3)
        self.assertEqual(rows[62]["interval"]["n"],1)
        self.assertIsNone(rows[63]["control"])
        self.assertEqual((rows[-1]["n"],rows[-1]["history"]),(60,62))

    def test_reject_leakage_and_mismatched_evidence(self):
        for ix,i,change in ((2,4,dict(parent="x")),(0,61,dict(all=dict(n=119))),(1,40,dict(cap="39")),(2,40,dict(n=40)),(2,2,dict(matured=1)),
                (1,60,dict(day_credit=False)),(2,60,dict(independent=True)),(1,62,dict(complete=True)),
                (1,3,dict(scale=True)),(2,41,dict(grades=[])),(0,62,dict(issued=120)),
                (1,63,dict(status="ordinary")),(2,64,dict(matured=True))):
            source = _rows()
            source[ix][i].update(change)
            with self.assertRaises(ValueError):
                ui._project(*source)
        _,r,v = _rows()
        for field,value in (("hit",1),("width",2.),("score",float("inf")),("score",6.)):
            g = deepcopy(v[41]["grades"])
            g[0]["metrics"]["reference"]["90"][field] = value
            with self.assertRaises(ValueError):
                ui._interval(r[41]["grades"],g)
        with self.assertRaises(ValueError):
            ui._interval(r[41]["grades"],v[41]["grades"][::-1])

    def test_independent_proof_scope_and_clock(self):
        pin,clock = "a"*64,"b"*64
        days = ["x","y","z"]
        plan = dict(schema="HIST-22",method=ui.policy_windows.METHOD,origin=dict(plan=pin),
                    registered_at="2020-01-02T00:00:00Z",**ui.policy_replay.LIMITS)
        doc = dict(schema="HIST-22",pin=pin,promotions=0,eliminations=0,state=pin,head=pin,origin=pin,months={"m":pin},
                   **ui.policy_intervals.LIMITS)
        receipt = dict(schema="HIST-22",head=pin,state=pin,plan=pin,summary=pin,verified=True,days=3,
                       checks=dict(preseal=3,denied=0,postprefix_reads=0,raw_tape_reads=0,checks=24),
                       last="z",through="x",checked="2020-01-03T00:00:00Z",files=13,clock=clock,
                       **ui.policy_intervals.LIMITS)
        first = dict(pin=pin,clock_pin=clock,**ui.policy_replay.LIMITS)
        args = ((Path("d"),pin,"spec",pin,"proof",pin),ui.policy_replay,ui.policy_windows.METHOD,
                plan["origin"],"2020-01-01T00:00:00Z",days)
        with patch.object(ui.replay_candidate,"read_locked",return_value=plan), \
             patch.object(ui.policy_replay,"read_results",return_value=(doc,[dict(day=d) for d in days])), \
             patch.object(ui,"private_read") as read:
            read.side_effect = [canonical(receipt),canonical(first)]
            self.assertEqual(ui._read(*args)[0],receipt)
            for change in (dict(day_credit=False),dict(independent=0),dict(summary=clock),dict(state=clock),
                           dict(checks=dict(receipt["checks"],raw_tape_reads=False)),dict(files=12),dict(checked=args[-2]),dict(clock=pin),dict(verified=1),dict(through="y")):
                read.side_effect = [canonical(dict(receipt,**change)),canonical(first)]
                with self.assertRaises(ValueError):
                    ui._read(*args)

        method = ui.policy_intervals.METHOD
        plan.update(schema="HIST-23",method=method,independent=False)
        doc.update(schema="HIST-23")
        receipt.update(schema="HIST-23")
        first.update(independent=False)
        args = (args[0],ui.policy_intervals,method,*args[3:])
        with patch.object(ui.replay_candidate,"read_locked",return_value=plan), \
             patch.object(ui.policy_intervals,"read_results",return_value=(doc,[dict(day=d) for d in days])), \
             patch.object(ui,"private_read") as read:
            read.side_effect = [canonical(receipt),canonical(first)]
            with self.assertRaises(ValueError):
                ui._read(*args)
            receipt["checks"]["checks"] = 18
            read.side_effect = [canonical(receipt),canonical(first)]
            self.assertEqual(ui._read(*args)[0],receipt)
            for source in (receipt,doc,plan,first):
                for key in ui.policy_intervals.LIMITS:
                    with patch.dict(source,{key:False if key=="day_credit" else 0}):
                        read.side_effect = [canonical(receipt),canonical(first)]
                        with self.assertRaises(ValueError):
                            ui._read(*args)

    def test_snapshot_unchanged_and_lineage(self):
        bands,rows,events = _rows()
        days = [b["day"] for b in bands]
        value = dict(schema="HIST-03",day_credit=0,eligible=False,risk=[],pool=[1],pool_at="p",
                     bands=bands,bands_at="b")
        page = b'<template id="replay-data">'+canonical(value)+b'</template>'
        h = "f"*64
        base = dict(schema=value["schema"],day_credit=0,projection_sha256=digest(canonical(value)),
                    bands_plan_sha256=h,bands_receipt_sha256=h,bands_sha256=h,bands_price_sha256=h)
        refs = ("private",h,"private",h,"private",h)*2
        proof = dict(plan=h,summary=h,head=h,state=h,clock=h,checked="2020-01-03T00:00:00Z",
                     checks=dict(preseal=66,denied=0,postprefix_reads=0,raw_tape_reads=0,checks=528))
        with patch.object(ui.risk_reports,"_calendar",return_value=(days,[])), \
             patch.object(ui,"_read",side_effect=[(proof,rows),(proof,events)]):
            raw = ui.overlay(page,base,refs)
        result = decode(raw)
        self.assertEqual(result.pop("policy_at"),"2020-01-02T19:00:00.000000-05:00")
        self.assertEqual(len(result.pop("policy")),66)
        self.assertEqual(result,value)
        link = ui.lineage(base,(refs,digest(raw)))
        self.assertEqual(link["pool_projection"],base["projection_sha256"])
        self.assertNotIn("private",str(link))
        for args in (dict(policy=(refs,h),pool=(refs[:6],h)),dict(policy=(refs[:-1],h)),dict(policy=(refs,""))):
            with self.assertRaisesRegex(ValueError,"POLICY_INPUTS"):
                refresh_release.create_release(None,None,None,template=("t",),**args)
