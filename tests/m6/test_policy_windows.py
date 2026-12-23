"""Research calendar checks. Fictional unit arithmetic only, never used in the archive."""
from copy import deepcopy
from unittest import TestCase

from trading_system import policy_windows as m, run_policy, trading_clock
from trading_system import midquote_fit
from trading_system.core import canonical, digest
from trading_system.shadow_exchange import timestamp


def history(n,x=1.):
    return [dict(day=str(i).zfill(4),energy=x) for i in range(n)]


def make_session():
    from datetime import date
    return next(x for x in trading_clock.calendar_rows(date(2025,1,1),date(2025,1,8),
                available_at=timestamp()) if x["session_type"]=="regular")


def parent(session):
    grid = m.statement(session)
    pts = [dict(step=k,start=x["slot_end"],
                end=(m.instant(x["slot_end"])+m.slots.HORIZON).isoformat(),
                sides={"with":[.5,2.],"matched":[0.,2.]},bands={"with":None}) for k,x in grid.items()]
    label = dict(y=20.,scores={"with":dict(midquote_fit._side(20.,[.5,2.]),aci=None)})
    return pts,{k:deepcopy(label) for k in grid}


class WindowRisk(TestCase):
    def setUp(self):
        self.session = make_session()
        self.settings = run_policy.overlay()
        self.streams = {k:{} for k in m.TRACK}
        self.issued,self.labels = parent(self.session)

    def forecast(self,status="scheduled",n=0):
        return m.freeze(self.session,status,self.issued,history(n),self.streams,self.settings)

    def settle(self,f,full=True):
        return m.close(f,digest(canonical(f)),self.issued,self.labels,full)

    def test_clock_advance_and_two_minute_boundaries(self):
        r = self.forecast()
        points = r["points"]
        self.assertEqual([x["lead"] for x in points],[4,2,0])
        self.assertEqual([x["slot_end"][11:16] for x in points],["13:56","13:58","14:00"])
        self.assertEqual(len(m.statement(dict(self.session,session_type="early_close"))),0)
        self.assertEqual(points[0]["sides"]["fixed"],[.5,3.])
        self.assertEqual(points[1]["sides"]["adaptive"],[.5,3.])
        self.assertEqual(points[2]["sides"]["matched"],[0.,3.])
        self.assertEqual(points[0]["sides"]["zero"],[0.,2.])
        self.assertEqual(self.settle(r)[1]["energy"],25.)
        for wrong in (self.issued[::-1],self.issued[1:],self.issued+self.issued):
            with self.assertRaises(ValueError):
                m.freeze(self.session,"scheduled",wrong,[],self.streams,self.settings)

    def test_quarantine_never_becomes_a_control_day(self):
        for status in ("ordinary","quarantine"):
            case = self.forecast(status,24)
            levels = case["points"][0]["sides"]
            self.assertEqual(levels["control"],levels["fixed"])
            self.assertEqual(levels["control"],levels["adaptive"])
            phase,record = self.settle(case)
            self.assertIsNone(record["energy"])
            self.assertFalse(record["scheduled"])
            row = dict(phase,status=status,active=True)
            self.assertFalse(m.select(row,"announced"))
            self.assertEqual(len(m.select(row,"ordinary")),3 if status=="ordinary" else 0)

    def test_shrinkage_and_clips(self):
        self.assertEqual(m.fit(history(14,25.))["scale"],1.5)
        self.assertAlmostEqual(m.fit(history(15))["scale"]**2,(15+30*2.25)/45)
        self.assertEqual(m.fit(history(60,25.))["scale"],3.)
        self.assertEqual(m.fit(history(60,0.))["scale"],1.)
        path = history(61,1.)
        path[0]["energy"] = 25.
        self.assertEqual(m.fit(path),m.fit(path[1:]))
        for rows in (list(reversed(path)),history(1,True),history(1,25.01)):
            with self.assertRaises(ValueError):
                m.fit(rows)

    def test_no_feedback_from_partial_or_bad_label(self):
        r = self.forecast()
        self.labels.pop(self.issued[-1]["step"])
        with self.assertRaisesRegex(ValueError,"WINDOW_COMPLETE"):
            self.settle(r)
        book,obs = self.settle(r,False)
        self.assertEqual((len(book["grades"]),len(book["missing"])),(2,1))
        self.assertEqual(obs["feedback"],{})
        self.assertIsNone(obs["energy"])
        self.labels[self.issued[0]["step"]]["y"] += 1.
        with self.assertRaisesRegex(ValueError,"WINDOW_REFERENCE"):
            self.settle(r,False)

    def test_frozen_proof_and_coupled_width_changes(self):
        f = self.forecast()
        seal = digest(canonical(f))
        for side in ("fixed","matched","adaptive","matched_adaptive"):
            f["points"][0]["sides"][side][1] = 8.
        with self.assertRaisesRegex(ValueError,"WINDOW_SEAL"):
            m.close(f,seal,self.issued,self.labels,True)
        with self.assertRaisesRegex(ValueError,"WINDOW_DISTRIBUTION"):
            self.settle(f)
        with self.assertRaisesRegex(ValueError,"WINDOW_QUEUE"):
            m.release(0,[],{"future":None},[],self.streams,self.settings)

    def test_recover_all_nine_streams_before_reporting(self):
        from trading_system import policy_replay as replay
        reader = replay._Recovered()
        first = self.forecast(n=0)
        marks,record = self.settle(first)
        day = first["day"]
        row = dict(day=day,status="scheduled",cap=None,complete=True,matured=False,
                   feedback=digest(canonical(record)),**marks)
        reader.append(first,row)
        self.assertFalse(reader.history)
        def append(index,cap):
            d = day+str(index)
            data = dict(day=d,status="ordinary",model=m.fit(
                [dict(day=day,energy=record["energy"])] if cap else []),points=[])
            empty = dict(day=d,scheduled=False,feedback={},energy=None)
            reader.append(data,dict(day=d,status="ordinary",grades=[],complete=False,cap=cap,
                          matured=bool(cap),feedback=digest(canonical(empty))))
            return empty
        gap = append(1,None)
        self.assertFalse(reader.history)
        last = append(2,day)
        state = dict(history=[dict(day=day,energy=record["energy"])],queue={gap["day"]:gap,last["day"]:last},
                     streams=m.depth_pair.serial(reader.streams))
        reader.match(state)
        for arm in m.TRACK:
            self.assertEqual(len(state["streams"][arm]),3)
            for step in state["streams"][arm]:
                for field in ("errors","rates","clipped"):
                    copy = deepcopy(state)
                    dest = copy["streams"][arm][step][field]
                    if field=="errors":
                        dest[0] += 1.
                    else:
                        dest["90"] = "1/11" if field=="rates" else 2
                    with self.assertRaisesRegex(ValueError,"POLICY_EVIDENCE"):
                        reader.match(copy)
        row["feedback"] = "0"*64
        with self.assertRaisesRegex(ValueError,"POLICY_FEEDBACK_COMMITMENT"):
            replay._Recovered().append(first,row)

    def test_daily_unit_for_tests_and_nonoverlap(self):
        f = self.forecast()
        grades = self.settle(f)[0]["grades"]
        rows = [dict(day=str(10+i),status="scheduled",active=i==2,grades=deepcopy(grades))
                for i in range(3)]
        rows[-1]["grades"][2]["log"]["fixed"] += .01
        stats = m.inference(rows)
        self.assertEqual(stats["family"]["registered"],12)
        self.assertEqual(stats["reports"]["fixed_vs_control"]["paired_sessions"],3)
        self.assertEqual(stats["reports"]["adaptive_active"]["paired_sessions"],1)
        self.assertEqual(m.aggregate(rows,"boundary")["n"],3)
        self.assertEqual(m.aggregate(rows,"advance")["n"],6)
        self.assertFalse(any(stats["statistical_screen"].values()))
        self.assertFalse(m.aggregate(rows,"ordinary"))
