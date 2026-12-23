"""Deterministic checks only. No archive, real symbols or market values."""
from collections import deque
from datetime import date
from math import exp, log, sqrt
from unittest import TestCase

from trading_system import depth_replay, scale_replay as sr, slot_scale as scale, trading_clock
from trading_system.core import instant
from trading_system.live_policy import live_settings
from trading_system.run_policy import overlay


def sessions():
    return [s for s in trading_clock.calendar_rows(date(2025,6,30), date(2025,7,10),
            available_at="2026-01-01T12:00:00Z") if s["open_at"]]


def empty(day):
    return dict(day=day, mse=None, feedback={})


class RiskClock(TestCase):
    def test_short_session_exclusions_are_not_empty(self):
        session = next(s for s in sessions() if s["session_type"] == "early_close")
        records = depth_replay.short_records(session)
        self.assertEqual(len(records), 102)
        self.assertEqual(records[-1]["slot_end"][11:16], "12:54")
        self.assertEqual(scale.freeze(session, records, None, {}, None, None), [])
        wrong = dict(records[0], status="PAIRED")
        for broken in ([], records[:-1], records+records[-1:], records[::-1],
                       [wrong]+records[1:], [dict(records[0],step=24.)]+records[1:]):
            with self.assertRaisesRegex(ValueError, "SCALE_SHORT_SESSION"):
                scale.freeze(session, broken, None, {}, None, None)

    def test_short_session_lag_not_a_regular_training_date(self):
        calendar = sessions()
        dates = [s["session_date"] for s in calendar]
        history = deque(maxlen=20)
        pending = {}
        for i,day in enumerate(dates):
            sr._roll(calendar, i, pending, history, {}, {})
            pending[day] = empty(day)
            self.assertEqual([r["day"] for r in history],
                [s["session_date"] for s in calendar[:max(0,i-1)] if s["session_type"]=="regular"])
            self.assertEqual(sorted(pending), dates[max(0,i-1):i+1])
        with self.assertRaisesRegex(ValueError,"SCALE_DELAY"):
            sr._roll(calendar, 2, pending, history, {}, {})

    def test_regular_profile_topology_and_recovery(self):
        rows = [dict(day=f"{i:02}", mse=[4.]*12) for i in range(20)]
        rule = live_settings()["R02"]
        x = scale.scale_fit(rows, rule, 8.)
        self.assertTrue(x["active"])
        for v in x["scales"]:
            self.assertAlmostEqual(v, 4.)
        rows[-1]["mse"] = [9.]*12
        weight = 1/sum(2**(-i/10) for i in range(20))
        expected = ((9*weight+4*(1-weight))*64)**.25
        self.assertAlmostEqual(scale.scale_fit(rows, rule, 8.)["scales"][0],expected)
        for missing in (None, [float("nan")]*12):
            rows[1]["mse"] = missing
            fit = scale.scale_fit(rows, rule, 8.)
            self.assertFalse(fit["active"])
            self.assertEqual(fit["scales"], [8.]*12)
        self.assertFalse(scale.scale_fit(rows[2:],rule,8.)["active"])
        with self.assertRaisesRegex(ValueError, "SCALE_ORDER"):
            scale.profile(rows[::-1], rule)

    def test_fourier_honors_missing_opening_phase(self):
        from math import cos, tau
        levels = [exp(1+cos((i+.5)*tau/13)) for i in range(1,13)]
        rows = [dict(day=f"{i:02}", mse=levels) for i in range(20)]
        fit = scale.scale_fit(rows,live_settings()["R02"],1.)
        for s,want in zip(fit["scales"],levels):
            self.assertAlmostEqual(s**4, want)
        for row in rows:
            row["mse"] = [0]*12
        self.assertEqual(scale.scale_fit(rows,live_settings()["R02"],1.)["reason"],"INVALID_MOMENT")

    def test_different_historical_and_current_scales(self):
        state = {name:{} for name in scale.BANDS}
        settings = overlay()
        feedback = {"384":dict(error=4.,sigma=2.,hits={k:None for k in scale.BANDS})}
        for _ in range(119):
            scale.advance(state, dict(feedback=feedback), settings)
        self.assertEqual(scale._bands(384, 1., 3., state, settings), {k:None for k in scale.BANDS})
        scale.advance(state, dict(feedback=feedback), settings)
        bands = scale._bands(384,1.,3.,state,settings)
        self.assertAlmostEqual(bands["absolute"]["90"][1], 1+4*1.1)
        self.assertAlmostEqual(bands["scaled_at_issue"]["90"][1], 1+2*3*1.1)
        self.assertIsNone(scale._bands(408, 1., 3., state, settings)["absolute"])
        feedback["384"]["hits"] = {k:{"80":i==1, "90":True} for i,k in enumerate(scale.BANDS)}
        scale.advance(state, dict(feedback=feedback), settings)
        for k in scale.BANDS:
            self.assertEqual(len(state[k]["384"]["errors"]), 120)
        self.assertLess(state["absolute"]["384"]["rates"][80],state["scaled_at_issue"]["384"]["rates"][80])

    def test_both_price_streams_end_before_any_future_labels(self):
        s = sessions()[0]
        model = dict(sigma_bps=2., zero_sigma_bps=3., intercept_bps=.5,
                     means=[0.]*4, scales=[1.]*4, weights_bps=[0.]*4)
        records = []
        for i,(step,t) in enumerate(scale.midquote_fit._grid(s)):
            r = dict(step=step, slot_end=t, horizon_end=(instant(t)+scale.HORIZON).isoformat())
            if i < 15:
                r.update(status="OPENING_WINDOW")
            else:
                r.update(status="PAIRED" if i%2 else "WITHOUT_ONLY", prices=[0.]*4,
                         predictions=dict(without=[.5,2.],zero=[0.,3.]))
            records.append(r)
        def issue():
            return scale.freeze(s,records,dict(without=model),dict(scales=[4.]*12),
                                {k:{} for k in scale.BANDS},overlay())
        rows = issue()
        self.assertEqual([r["bucket"] for r in rows[:16]],[1]*15+[2])
        self.assertEqual([r["bucket"] for r in rows[-13:]],[11]+[12]*12)
        labels = dict(day=s["session_date"], clean=True, missing=[], scores={}, base={})
        for r in rows:
            key = "scores" if r["route"]=="PAIRED" else "base"
            labels[key][str(r["step"])] = {k:dict(scale.midquote_fit._side(1.,r[v]),actual_bps=1.)
                                      for k,v in (("without","old"),("zero","zero"))}
        scores, feedback = scale.close(rows,labels)
        self.assertEqual(len(feedback["feedback"]),177)
        self.assertEqual(feedback["mse"],[.25]*12)
        day = scale.daily(scores)
        self.assertEqual(day["calibrated"],0)
        self.assertEqual(day["sides"]["old"]["abs_sum"], day["sides"]["model"]["abs_sum"])
        self.assertNotEqual(day["delta"]["matched_zero"],day["delta"]["zero"])
        labels["missing"].append(rows[-1]["step"])
        last = labels["scores"].pop(str(rows[-1]["step"]))
        with self.assertRaisesRegex(ValueError,"SCALE_PARTIAL_FEEDBACK"):
            scale.close(rows,labels)
        labels["clean"] = False
        scores, update = scale.close(rows,labels)
        self.assertEqual(len(scores),176)
        self.assertIsNone(update["mse"])
        self.assertEqual(update["feedback"],{})
        self.assertEqual(rows, issue())
        labels["base"][str(rows[-1]["step"])] = last
        labels["missing"].clear()
        with self.assertRaisesRegex(ValueError,"SCALE_ROUTE"):
            scale.close(rows,labels)
        records[-1]["predictions"]["without"][0] += 1
        with self.assertRaisesRegex(ValueError,"SCALE_SOURCE_FORECAST"):
            issue()

    def test_pinned_prior_snapshot_and_damaged_overlay(self):
        from desktop import replay_projection as page
        from html import escape
        from trading_system.core import canonical, digest

        base = dict(schema="HIST-03",eligible=False,day_credit=0,description="< & '")
        raw = canonical(base)
        template = ('<template id="replay-data">'+escape(raw.decode())+"</template>").encode()
        self.assertEqual(page._snapshot(template,digest(raw)),base)
        for broken in (template+template,template[:-7],template.replace(b"false",b"true")):
            with self.assertRaises(ValueError):
                page._snapshot(broken,digest(raw))
        old = dict(day="day",issued=2,base_only=2,scored=1,short=False)
        h = {k:{q:dict(hits=1) for q in ("80","90")} for k in scale.BANDS}
        d = dict(n=3,calibrated=1,intervals=h,delta={"old":0,"zero":1,"matched_zero":-1})
        row = dict(day="day",issued=4,daily=d,missing=1,active=False,eligible=False,day_credit=0,
                   scale_version=None)
        x = page._risk_row(row,old)
        self.assertEqual((x["n"],x["gain_old"],x["gain_same"],x["band_n"]),(3,0,-1,1))
        for mutation in (dict(issued=3),dict(day="other"),dict(active=True),dict(day_credit=1),
                         dict(daily=dict(d,calibrated=0)),dict(daily=dict(d,delta=dict(d["delta"],old=1)))):
            with self.assertRaises(ValueError):
                page._risk_row(dict(row,**mutation),old)

    def test_active_dates_only_for_inference_and_missing_preserved(self):
        def entry(day, active, v):
            return dict(day=day, active=active,
                        daily=dict(delta={k:v for k in scale.SIDES[1:]}) if v is not None else None)
        rows = [entry("1", True, 2.),entry("2", False, 1e5),entry("3", True, 1.),entry("4", True, None)]
        stat = sr._tests(rows)
        self.assertEqual(stat["family"]["test_count"],3)
        for x in stat["tests"].values():
            self.assertEqual(x["paired_sessions"],2)
            self.assertEqual(x["excluded_sessions"],("4",))
            self.assertEqual(x["mean"],1.5)

    def test_cross_day_aggregation_and_real_interval_denominator(self):
        def row(y,n,bands):
            pred = dict(step=384,old=[1.,2.],zero=[0.,1.],model=[1.,1.],matched_zero=[0.,1.],
                        bands={k:{"80":[-1,1],"90":[-2,2]} if bands else None for k in scale.BANDS})
            labels = {k:dict(scale.midquote_fit._side(y,pred[v]),actual_bps=y)
                      for k,v in (("without","old"),("zero","zero"))}
            return dict(daily=scale.daily([scale._grade(pred,labels)]*n))
        days = [row(1.,6,False),row(2.,1,True)]
        x = scale.metrics(days)
        self.assertEqual(x["calibrated"],1)
        self.assertEqual(x["intervals"]["absolute"]["90"]["coverage"],1.)
        self.assertEqual(x["intervals"]["absolute"]["80"]["coverage"],0.)
        self.assertEqual(x["intervals"]["scaled_at_issue"]["90"]["width_bps"],4)
        self.assertEqual(x["sides"]["model"]["mae_bps"],1/7)
        self.assertEqual(x["sides"]["model"]["log_score"],
                         sum(r["daily"]["sides"]["model"]["log_score"] for r in days)/2)
