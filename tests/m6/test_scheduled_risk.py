"""Mathematical boundary and regression checks. No business data or data access."""
from datetime import date, timedelta
from math import log
from unittest import TestCase

from trading_system import midquote_fit, schedule_notes, schedule_replay, scheduled_risk as risk
from trading_system import trading_clock
from trading_system.core import ET, instant


def sessions():
    return [s for s in trading_clock.calendar_rows(date(2025,6,30),date(2025,7,10),
            available_at="2026-01-01T12:00:00Z") if s["open_at"]]


def empty():
    return {k:{} for k in risk.SIDES}


def point(tick):
    return dict(tick,route="WITHOUT_ONLY",model=[0.,1.],bands={"scaled_at_issue":None},
                horizon_end=(instant(tick["slot_end"])+timedelta(minutes=6)).astimezone(ET).isoformat())


def observation(v, error):
    return dict(step=v["step"],actual=error,
                sides={"model":midquote_fit._side(error,v["model"])},hit={"scaled_at_issue":None})


class ScheduleRiskTest(TestCase):
    def setUp(self):
        self.days = sessions()
        self.short = next(s for s in self.days if s["session_type"]=="early_close")
        self.s = self.days[0]
        self.points = [point(v) for v in risk.scheduled_slots(self.s).values()]
        self.settings = dict(S22=dict(window_sessions=120),T14=dict(aci_gamma=.005),T09=dict(iv_off_width=1.1))

    def test_half_open_windows(self):
        times = [r["slot_end"][11:16] for r in self.points]
        self.assertEqual(times,["13:56","13:58","14:00","14:26","14:28","14:30"])
        self.assertEqual([r["lead"] for r in self.points],[4,2,0]*2)
        self.assertEqual(risk.scheduled_slots(self.short),{})
        with self.assertRaisesRegex(ValueError,"SCHEDULE_EVENT"):
            risk.freeze(self.short,[],True,empty(),self.settings)

    def test_schedule_only_precedes_first_cycle(self):
        d = self.s["session_date"]
        item = dict(mode="simulated",day_credit=0,session=self.s,checkpoints=[
            dict(version="v1",target_session=d,cutoff_at="2025-06-29T23:59:00-04:00")])
        source = dict(basis="TENTATIVE_SCHEDULE_ONLY",url="source",raw="pinned",last_update="version",
                      dates=[d],times=["14:00","14:30"],public_at_label_precision="minute",
                      observed_at="2026-01-01T20:12:00Z",recorded_live=False,
                      published_at="2025-06-29T23:58:00-04:00")
        def scope(x):
            return schedule_replay._scope(x,[item],"2026-02-02T00:00:00Z")
        self.assertEqual(scope(source),{d})
        for changes in (dict(dates=[d,d]),dict(published_at=item["checkpoints"][0]["cutoff_at"]),
                        dict(released="later"),dict(times=["14:00"]),dict(recorded_live=True),
                        dict(dates=[self.short["session_date"]])):
            with self.assertRaises(ValueError):
                scope(dict(source,**changes))

    def test_variance_only_missing_label_not_zero(self):
        rows = risk.freeze(self.s,self.points,True,empty(),self.settings)
        observed = [observation(x,0.) for x in self.points[:-1]]
        grades,update = risk.close(rows,observed,True,False)
        self.assertEqual((len(grades),update),(5,{}))
        self.assertEqual(grades[0]["hit"],None)
        self.assertAlmostEqual(grades[0]["delta"],-log(1.5))
        self.assertEqual(grades[0]["sides"]["control"]["width"]["80"]*1.5,
                         grades[0]["sides"]["candidate"]["width"]["80"])
        with self.assertRaisesRegex(ValueError,"SCHEDULE_INCOMPLETE"):
            risk.close(rows,observed,True,True)
        with self.assertRaisesRegex(ValueError,"SCHEDULE_DUPLICATE"):
            risk.close(rows,observed+observed,True,False)

    def test_no_intervention_control_and_wrong_step(self):
        rows = risk.freeze(self.s,self.points,False,empty(),self.settings)
        self.assertTrue(all(r["sigma"]["candidate"]==r["sigma"]["control"] for r in rows))
        for bad in (self.points[::-1],self.points[:1]*2,
                    [dict(self.points[0],step=float(self.points[0]["step"]))],
                    [dict(self.points[0],slot_end=self.points[1]["slot_end"])]):
            with self.assertRaises(ValueError):
                risk.freeze(self.s,bad,True,empty(),self.settings)
        with self.assertRaisesRegex(ValueError,"SCHEDULE_CALIBRATION"):
            risk.freeze(self.s,[dict(self.points[0],bands=dict(scaled_at_issue={"90":[-1,1]}))],
                        True,empty(),self.settings)

    def test_feedback_is_delayed_and_separate(self):
        s = empty()
        rows = risk.freeze(self.s,self.points,True,s,self.settings)
        scores = [observation(r,3.) for r in self.points]
        _,update = risk.close(rows,scores,True,True)
        pending = {self.s["session_date"]:update}
        self.assertEqual(risk.roll(1,self.days,pending,s,self.settings),0)
        with self.assertRaisesRegex(ValueError,"SCHEDULE_DELAY"):
            risk.roll(2,self.days,pending,s,self.settings)
        pending[self.days[1]["session_date"]] = {}
        self.assertEqual(risk.roll(2,self.days,pending,s,self.settings),6)
        for k,val in (("candidate",2.),("control",3.)):
            self.assertTrue(all(v["errors"]==[val] for v in s[k].values()))

    def test_overlapping_slots_are_one_day(self):
        rows = risk.freeze(self.s,self.points,True,empty(),self.settings)
        def entry(d,n,y):
            arr = [observation(x,y) for x in self.points[:n]]
            return dict(day=str(d),grades=risk.close(rows,arr,True,False)[0],meeting=True)
        a,b = entry(0,6,0.),entry(1,1,3.)
        expected = (-log(1.5)+2.5-log(1.5))/2
        group = [a,b]
        self.assertAlmostEqual(risk.aggregate(group,"meeting")["delta"],expected)
        self.assertEqual(risk.aggregate(group,"complete")["n"],6)
        self.assertEqual(risk.aggregate(group,"statement")["n"],4)
        self.assertEqual(risk.aggregate(group,"advance")["n"],5)
        self.assertEqual(risk.aggregate(group,"boundary")["n"],2)
        self.assertIsNone(risk.aggregate(group,"other"))
        self.assertIsNone(risk.aggregate(group,"meeting")["sides"]["candidate"]["aci"])
        self.assertEqual(risk.inference(group)["primary_tests"],0)
        report = risk.inference([entry(i,6,i%2) for i in range(10)])
        self.assertEqual(report["primary"]["paired_sessions"],10)
        self.assertEqual(report["family"]["registered"],1)

class ScheduleNotesTest(TestCase):
    def setUp(self):
        self.doc = dict(ref="a"*64,publication="2025-06-30T14:00:00-04:00",
                        observed="2026-01-01T00:00:00Z",release_url="https://example.invalid/archive",
                        version_available_at=None,rate_bp=[0,1],change_bp=0)
        self.now = "2026-02-01T00:00:00Z"

    def test_retrospective_label_is_not_an_advance_feature(self):
        begin = "2025-06-30T07:00:00-04:00"
        for doc in (self.doc,dict(self.doc,change_bp=1,rate_bp=[1,2])):
            ix = schedule_notes._Review([doc],self.now)
            self.assertFalse(ix.window(begin,"2025-06-30T14:00:59.999999-04:00")["publication_labels"])
            note = ix.window(begin,"2025-06-30T14:01:00-04:00")
            self.assertEqual(note["publication_labels"],[doc["ref"]])
            self.assertEqual(note["verified_then"],[])
            self.assertEqual(note["approved_events"],[])
            self.assertEqual(ix.cycle("2025-06-30T23:59:00-04:00")["scores"],0)
            self.assertEqual(ix.cycle("2025-07-21T23:59:00-04:00")["intake"]["publication_labels"],[])

    def test_future_receipts_and_revisions_are_never_auto_approved(self):
        for rows in ([self.doc,self.doc],[dict(self.doc,observed="2026-03-01T00:00:00Z")],
                     [dict(self.doc,version_available_at=self.doc["publication"])],
                     [dict(self.doc,observed=self.doc["publication"])]):
            with self.assertRaises(ValueError):
                schedule_notes._Review(rows,self.now)
