"""Unit invariants only. No simulation evidence is produced by these fixtures."""
from copy import deepcopy
from datetime import date, timedelta
from unittest import TestCase

from trading_system import policy_intervals as m, trading_clock
from trading_system.core import canonical, digest
from trading_system.shadow_exchange import timestamp


class ConditionalBands(TestCase):
    def setUp(self):
        self.market = [s for s in trading_clock.calendar_rows(date(2025,1,2),date(2025,1,16),
                       available_at=timestamp()) if s["session_type"]=="regular"]
        self.session = session = self.market[2]
        self.day = day = session["session_date"]
        self.settings = dict(S22=dict(window_sessions=40),T09=dict(iv_off_width=1.1),T14=dict(aci_gamma=.005))
        self.grid = m.window.statement(session)
        self.history = [(date(2024,1,1)+timedelta(days=n)).isoformat() for n in range(40)]
        self.streams = {name:{} for name in m.METHOD["arms"]}
        self.forecast = dict(status="scheduled",day=day,model=dict(scale=2.),points=[])
        self.label = dict(status="scheduled",day=day,complete=True,issued=3,grades=[],missing=[])
        for step,tick in self.grid.items():
            for name in self.streams:
                bank = m.depth_pair._stream(self.streams,name,step)
                bank["errors"] = [1. if name=="control" else .5]*40
            end = (m.instant(tick["slot_end"])+m.slots.HORIZON).isoformat()
            ref = {"80":[-1.,1.],"90":[-2.,2.]}
            self.forecast["points"].append(dict(tick,end=end,bands=dict(adaptive=ref),
                                                sides=dict(control=[0.,2.],adaptive=[0.,4.])))
            grade = dict(hits={"80":False,"90":True},span={"80":2.,"90":4.})
            self.label["grades"].append(dict(step=step,lead=tick["lead"],y=2.,err=2.,sides=dict(adaptive=grade)))

    def issue(self):
        return m.freeze(self.session,self.market[0]["session_date"],self.forecast,
                        self.history,self.streams,self.settings)

    def settle(self,record):
        return m.close(record,digest(canonical(record)),self.label)

    def test_quantile_and_tails(self):
        a = m.metrics(-3,{"80":[-1,1],"90":[-2,2]})
        self.assertEqual((a["80"]["score"],a["90"]["score"],a["90"]["tail"]),(22,24,"below"))
        self.assertEqual(m.metrics(3,{"80":[-1,1],"90":[-2,2]})["90"]["tail"],"above")
        with self.assertRaises(ValueError):
            m.metrics(1.,{"80":[-1.,1.],"90":[0.,2.]})

    def test_warmup_does_not_score_and_never_uses_future(self):
        self.history.pop()
        for bank in self.streams.values():
            for s in bank.values():
                s["errors"].pop()
        issue = self.issue()
        self.assertFalse(issue["active"])
        grades,feedback = self.settle(issue)
        self.assertEqual(grades,[])
        self.assertIsNone(next(iter(feedback["steps"].values()))["control"]["hits"])
        self.history.append(self.session["previous_session"])
        with self.assertRaises(ValueError):
            self.issue()

    def test_observed_incomplete_scores_only(self):
        self.label["complete"] = False
        self.label["missing"] = [self.label["grades"].pop()["step"]]
        grades,feedback = self.settle(self.issue())
        self.assertEqual(len(grades),2)
        self.assertIsNone(feedback)
        self.assertEqual(grades[0]["metrics"]["reference"]["90"]["score"],4.)
        self.assertEqual(grades[0]["metrics"]["control"]["90"]["score"],4.4)
        self.assertEqual(grades[0]["metrics"]["adaptive"]["90"]["score"],4.4)

    def test_no_ordinary_or_quarantine_feedback(self):
        for kind in ("quarantine","ordinary"):
            self.label["status"] = self.forecast["status"] = kind
            self.assertEqual(self.settle(self.issue()),([],None))

    def test_seal_parent_and_time(self):
        issued = self.issue()
        seal = digest(canonical(issued))
        issued["points"][0]["mu"] += 1
        with self.assertRaises(ValueError):
            m.close(issued,seal,self.label)
        self.label["grades"][0]["sides"]["adaptive"]["hits"]["90"] = False
        with self.assertRaises(ValueError):
            self.settle(self.issue())
        self.forecast["points"][0]["end"] = self.forecast["points"][0]["slot_end"]
        with self.assertRaises(ValueError):
            self.issue()

    def test_two_day_queue_and_feedback_isolation(self):
        _,feedback = self.settle(self.issue())
        queue = {self.day:feedback,self.market[3]["session_date"]:None}
        before = deepcopy(self.streams)
        with self.assertRaises(ValueError):
            m.release(3,self.market,queue,self.history,self.streams,self.settings)
        self.assertEqual(before,self.streams)
        self.assertTrue(m.release(4,self.market,queue,self.history,self.streams,self.settings))
        self.assertEqual(len(self.history),41)
        self.assertEqual(self.history[-1],self.day)
        self.assertTrue(all(len(s["errors"])==40 and s["rates"][90]>m.replay_session._rates()[90]
                            for b in self.streams.values() for s in b.values()))
        self.assertEqual(m.late_state._decode(m.depth_pair.serial(self.streams)),self.streams)

    def test_one_day_three_pairs_never_three_days(self):
        grades,_ = self.settle(self.issue())
        rows = [dict(day="2025-01-06",status="scheduled",grades=grades)]
        self.assertEqual(m.inference(rows)["reports"]["control_90"]["paired_sessions"],1)
        self.assertEqual(m.inference(rows)["family"]["registered"],4)

    def test_monthly_report_never_counts_pre_window(self):
        from trading_system import policy_interval_reports as display
        grades,_ = self.settle(self.issue())
        def record(day,usable):
            return dict(day=day,status="scheduled",grades=grades if usable else [],n=40 if usable else 39,
                        active=usable,full=True,scored=3,changed=usable,matured=usable,through=None,version="0"*64)
        rows = [record("2025-01-03",False),record("2025-02-07",True)]
        s = m.summary(rows)
        doc = dict(schema="HIST-23",primary="control_90",tests=m.inference(rows),results=s,months={
                   "2025-01":"a","2025-02":"b"},eliminations=0,promotions=0,**m.LIMITS)
        self.assertEqual((s["scheduled"],s["warmup"],s["paired"],s["n"]),(2,1,1,3))
        pages = display._pages(doc,rows)
        self.assertEqual(len(pages),3)
        self.assertIn("本期无可用配对",pages["2025-01.html"].decode())
        self.assertIn("不足 60",pages["index.html"].decode())
        self.assertNotIn("<script",pages["index.html"].decode())
        for key in m.LIMITS:
            with self.assertRaises(ValueError):
                display._pages(dict(doc,**{key:False if key=="day_credit" else 0}),rows)

    def test_terminal_resealed_window_and_queue(self):
        from trading_system import policy_replay
        _,feedback = self.settle(self.issue())
        def state(n=120):
            streams = {k:{} for k in m.window.TRACK}
            for k in streams:
                for step in self.grid:
                    m.depth_pair._stream(streams,k,step)["errors"] = [1.]*n
            return dict(streams=m.depth_pair.serial(streams),queue={"b":feedback,"c":None},requires_verified_history=True,
                        as_of="c",cap="a",history=[],active=m.window.fit([]),**policy_replay.LIMITS)
        rows = [dict(day=d,status="ordinary",feedback=digest(canonical(feedback if d=="b" else None)))
                for d in ("a","b","c")]
        policy_replay._validate_terminal(state(),rows)
        for r in (state(119),dict(state(),requires_verified_history=False),dict(state(),production=0),
                  dict(state(),queue={"b":None,"c":None}),dict(state(),history=[dict(day="a",energy=2.)])):
            with self.assertRaises(ValueError):
                policy_replay._validate_terminal(r,rows)
        keys = {k:set(map(str,self.grid)) for k in m.METHOD["arms"]}
        record = dict(state(),streams=m.depth_pair.serial(self.streams),**{"independent":False})
        m.replay_terminal.terminal(record,m.LIMITS,rows,2,keys,m.METHOD["window"])
        with self.assertRaises(ValueError):
            m.replay_terminal.terminal(dict(record,day_credit=False),m.LIMITS,rows,2,keys,m.METHOD["window"])
