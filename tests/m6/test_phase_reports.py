"""HIST-27 reporting and handoff faults, using isolated in-memory messages."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system import phase_reports as pub,phase_metrics as metric,phase_replay as replay
from trading_system import phase_scale as step
from trading_system.core import canonical,digest
from trading_system.shadow_exchange import private_dir,store_new


class PhaseReceipts(TestCase):
    def test_unchanged_terminal_flags_and_both_pending_days(self):
        blanks = {"errors":[.1]*120,"clipped":{"80":0,"90":0},"rates":{"80":"1/5","90":"1/10"}}
        bank = {str(s):blanks for s in step.STEPS}
        rows = [{"day":f"2025-01-0{d}","version":None,"price":"p","receipt":"h","parent":"a"}
                for d in (6,7,8)]
        queue = {}
        for one in rows[1:]:
            day = one["day"]
            queue[day] = dict(day=day,cells=None,sigma=None,feedback={})
            one["feedback"] = digest(canonical(queue[day]))
        state = dict(queue=queue,streams={"primary":bank},history=[],active=step.fit([]),head="h",
                     as_of=rows[-1]["day"],cap=rows[0]["day"],price="p",parent="a",
                     requires_verified_history=True,**replay.LIMITS)
        replay._terminal(state,rows)
        for change in (lambda s:s.update(day_credit=False),lambda s:s.update(orders=0),
                       lambda s:s.update(cap=rows[1]["day"]),lambda s:s.update(parent="other"),
                       lambda s:s["queue"][rows[1]["day"]].update(cells=[]),
                       lambda s:s["queue"][rows[2]["day"]].update(cells=[]),
                       lambda s:s["active"].update(through="bad"),
                       lambda s:s["streams"]["primary"].pop("384")):
            item = deepcopy(state)
            change(item)
            with self.assertRaises(ValueError):
                replay._terminal(item,rows)

    def test_inventory_binds_even_a_cold_prefix(self):
        with TemporaryDirectory() as t:
            folder = private_dir(Path(t).resolve()/"archive",create=True)
            store_new(folder/"day.model.json",canonical(dict(n=0)))
            initial = pub.inventory(folder)
            store_new(folder/"extra.json",b"{}")
            self.assertNotEqual(pub.inventory(folder),initial)

    def test_replay_witness_may_not_be_resigned_with_a_future_clock_or_no_replay(self):
        f = "b"*64
        doc = dict(registered_at="2025-01-03T00:00:00Z")
        files = {str(i):f for i in range(3*step.METHOD["days"]+step.METHOD["months"]+3)}
        proof = dict(schema="HIST-27/checked",checked="2025-01-04T00:00:00Z",plan=f,summary=f,
                     state=f,clock=f,origin={},files=len(files),inventory=pub._pin(files),verified=True,
                     days=2426,last="2026-08-27",ordered=2426,events=19408,start=f,run=f,modules=f,
                     **replay.LIMITS)
        def verify(row):
            with patch.object(pub,"timestamp",return_value="2026-12-23T11:00:00Z"):
                pub._verify_proof(row,f,f,f,f,{},doc,files)
        verify(proof)
        for delta in (dict(verified=1),dict(day_credit=False),dict(eligible=0),
                      dict(checked="2026-12-23T11:00:01Z"),dict(checked="2025-01-02T00:00:00Z"),
                      dict(events=19407),dict(inventory="a"*64)):
            with self.assertRaises(ValueError):
                verify(dict(proof,**delta))

    def test_empty_grid_render_preserves_no_data(self):
        row = dict(day="2025-01-03",cap=None,grids=metric.grade([],{}),active=False,full=False,n=0,
                   alarms=dict(base=False,zero=False),changed=False,version=None)
        html = pub._period([row],metric.summary([row]))
        self.assertIn("无可核配对",html)
        self.assertNotIn("NaN",html)
        self.assertNotIn("None",html)

    def test_shadow_alert_never_awards_a_day(self):
        ledger = dict(base=[],zero=[])
        for i in range(10):
            score = -.03 if i%2 else -.04
            grid = dict(n=30,side={k:dict(log_score=s) for k,s in
                                    (("primary",score),("base",0.),("zero",-.08))})
            alarms = step.monitor(f"2025-01-{10+i}",ledger,grid)
        self.assertEqual(alarms,dict(base=True,zero=False))
        self.assertFalse(any(step.monitor("2025-01-21",ledger,dict(n=0)).values()))
        self.assertEqual(len(ledger["base"]),10)
