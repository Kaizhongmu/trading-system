"""No raw prices or research outcomes. Exercise a sealed, bounded forecast overlay."""
from copy import deepcopy
from datetime import timedelta
from math import sqrt
from unittest import TestCase

from trading_system import intraday_tuning as calc, midquote_fit
from trading_system import run_policy, tuning_reports as report
from trading_system.core import ET, canonical, instant


def session():
    return dict(session_date="2023-01-04",open_at="2023-01-04T09:30:00-05:00",
                close_at="2023-01-04T16:00:00-05:00",session_type="regular")


def ticket(step, r):
    start = instant(session()["open_at"]).astimezone(ET)+timedelta(seconds=step*5)
    model,zero = [2.,3.],[0.,2.]
    origin = dict(step=step,slot_end=start.isoformat(),horizon_end=(start+timedelta(minutes=6)).isoformat())
    return (dict(origin,model=model,zero=zero,route="WITHOUT_ONLY",bands={"scaled_at_issue":None}),
            dict(origin,status="WITHOUT_ONLY",prices=[r,1.,3.,4.],predictions=dict(without=model,zero=zero)))


def frozen(rows,stream=None):
    left,right = zip(*rows)
    return calc.freeze(session(),left,right,stream or {k:{} for k in calc.BANDS},run_policy.overlay())


def result(step, y, missing=()):
    value = dict(without={"actual_bps":y},zero=dict(actual_bps=y,**midquote_fit._side(y,[0.,2.])))
    return dict(scores={},base={str(step):value},missing=list(missing),clean=False)


class IntradayTuning(TestCase):
    def test_one_step_formula_and_matched_control(self):
        state = {}
        x = calc.predict(state,3.,2.,3.,[0.,5.])
        expected = 1+2*(1-2**(-1/6))
        self.assertAlmostEqual(x["joint"][1],3*sqrt(.25+.75*expected))
        self.assertEqual(x["joint"][1],x["matched"][1])
        self.assertEqual(x["shrink"],[1.,3.])
        self.assertEqual(x["scale"][0],2.)
        self.assertEqual(x["zero"],[0.,5.])
        self.assertEqual(x["matched"][0],0.)
        self.assertEqual(x["current"],[2.,3.])

    def test_caps_and_nonfinite(self):
        self.assertEqual(calc.predict({},4000.,0.,1.,[0.,5.])["scale"][1],2.)
        self.assertEqual(calc.predict({6:0.},0.,0.,1.,[0.,5.])["scale"][1],.6)
        for value in (True,float("nan"),float("inf")):
            with self.assertRaisesRegex(ValueError,"TUNE_PRICE"):
                calc.predict({},value,1.,3.,[0.,5.])

    def test_causal_prefix_and_gap_reset(self):
        a,b = ticket(384,6.),ticket(408,0.)
        two = frozen([a,b])
        self.assertEqual(canonical(two[:1]),canonical(frozen([a,ticket(408,999.)])[:1]))
        self.assertNotEqual(two[-1]["sides"],frozen([b])[-1]["sides"])
        c = ticket(432,0.)
        self.assertEqual(frozen([a,c])[-1],frozen([c])[-1])
        self.assertEqual(canonical(frozen([a,b])),canonical(two))

    def test_misaligned_clock_wrong_price_and_future(self):
        a,b = ticket(384,0.)
        for name,value in (("step",408),("slot_end",a["horizon_end"]),("status","WARMUP")):
            with self.assertRaisesRegex(ValueError,"TUNE_CLOCK"):
                frozen([(a,dict(b,**{name:value}))])
        with self.assertRaisesRegex(ValueError,"TUNE_CLOCK"):
            frozen([ticket(4632,1.)])
        with self.assertRaisesRegex(ValueError,"TUNE_ORIGINAL"):
            frozen([(dict(a,model=[-3.,3.]),b)])
        with self.assertRaisesRegex(ValueError,"TUNE_CALIBRATION"):
            frozen([(dict(a,bands={"scaled_at_issue":{"80":[1,2]}}),b)])

    def test_failed_close_cannot_train_or_add_zero(self):
        f = frozen([ticket(384,1.),ticket(408,1.)])
        scores,q = calc.settle(f,result(384,2.,[408]))
        self.assertEqual((scores["n"],scores["missing"],q),(1,1,{}))
        self.assertEqual(scores["side"]["joint"]["abs_sum"],1.)
        self.assertEqual(scores["side"]["zero"]["votes"],0)
        with self.assertRaisesRegex(ValueError,"TUNE_FEEDBACK"):
            calc.settle(f,dict(result(384,2.,[408]),clean=True))
        with self.assertRaisesRegex(ValueError,"TUNE_OUTCOMES"):
            calc.settle(f,result(384,2.,[384]))

    def test_two_session_feedback_isolation(self):
        settings = run_policy.overlay()
        def follow(key):
            return dict(session_date=key,open_at=key+"T09:30:00-05:00",close_at=key+"T16:00:00-05:00",
                        session_type="regular")
        dates = ["2024-01-05","2024-01-08","2024-01-09"]
        tape = [follow(k) for k in dates]
        v = dict(current=dict(error_bps=1.,hits=None),joint=dict(error_bps=2.,hits=None))
        moves = {str(i):deepcopy(v) for i in range(384,4609,24)}
        def state():
            return {k:{} for k in calc.BANDS}
        with self.assertRaisesRegex(ValueError,"TUNE_LAG"):
            calc.advance(2,tape,{dates[0]:moves,dates[2]:{}},state(),settings)
        with self.assertRaisesRegex(ValueError,"TUNE_INCOMPLETE"):
            calc.advance(2,tape,{dates[0]:{"384":v},dates[1]:{}},state(),settings)
        queue = {dates[0]:moves}
        streams = state()
        self.assertEqual(calc.advance(1,tape,queue,streams,settings),0)
        queue[dates[1]] = {}
        self.assertEqual(calc.advance(2,tape,queue,streams,settings),177)
        self.assertEqual(streams["current"]["384"]["errors"],[1.])
        self.assertEqual(streams["joint"]["384"]["errors"],[2.])
        self.assertEqual(queue,{dates[1]:{}})

    def test_test_family_and_nonoverlap(self):
        data = []
        for j in range(12):
            g,_ = calc.settle(frozen([ticket(384,j%5)]),result(384,j*.8))
            data.append(dict(g,day=f"slot-{j}"))
        total = calc.comparison(data)
        self.assertEqual(total["family"]["registered"],10)
        self.assertEqual(total["scored_days"],12)
        self.assertEqual(total["side"]["current"]["accuracy"],total["side"]["joint"]["accuracy"])
        self.assertEqual(total["side"]["current"]["mae_bps"],total["side"]["scale"]["mae_bps"])
        self.assertIsNotNone(report.hac(data))
        self.assertIsNone(report.hac(data[:4]))
        with self.assertRaisesRegex(ValueError,"TUNE_DATES"):
            calc.comparison(data+data)

    def test_unscored_day_and_old_base_alignment(self):
        f = frozen([ticket(384,1.)])
        g,_ = calc.settle(f,result(384,2.))
        x = dict(n=0)
        self.assertIsNone(calc.comparison([x]))
        with self.assertRaisesRegex(ValueError,"TUNE_SOURCE_COUNT"):
            calc.audit_base(dict(issued=1,missing=0,eligible=False,day_credit=1),g)
