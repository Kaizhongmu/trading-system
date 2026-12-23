"""Small arithmetic and leakage fixtures, never used in research reports."""
from datetime import date, datetime, time, timedelta
from math import fsum
from unittest import TestCase

from trading_system import amplitude as model, amplitude_replay as replay
from trading_system import phase_metrics, phase_scale, run_policy
from trading_system.calibration import log_score
from trading_system.core import ET,canonical,decode,digest


def days(n, c=1., d=2.):
    first = date(2024,1,1)
    return [dict(day=str(first+timedelta(days=j)),moment=[c,d]) for j in range(n)]


def cases(n):
    return [dict(step=k,mu=1.,cell=phase_scale.BLOCKS[j]*3,aci=None,
                 sd=dict.fromkeys(phase_scale.ARMS,2.)) for j,k in enumerate(model.STEPS[:n])]


def settle(data,result,full=False,training=60):
    fitted = model.fit(days(training))
    held = model.freeze(data,fitted,{"primary":{}},run_policy.overlay())
    labels = {p["step"]:y for p,y in zip(data,result) if y is not None}
    base = phase_metrics.grade(data,labels)
    return model.settle(data,held,digest(canonical(held)),fitted,result,full,base)


class FitTests(TestCase):
    def test_window_and_inactive(self):
        hist = days(60)
        self.assertFalse(model.fit(hist[:-1])["active"])
        fit = model.fit(hist)
        self.assertEqual(fit["weights"]["primary"],.25)
        self.assertGreater(fit["weights"]["weak"],.25)
        self.assertLess(fit["weights"]["strong"],.25)
        hist[2]["moment"] = None
        self.assertFalse(model.fit(hist)["active"])
        for h in (days(253),days(1)*2,days(60,1.,0.),days(60,False,1.)):
            with self.assertRaises(ValueError):
                model.fit(h)

    def test_sides_and_cap(self):
        for c,d,w in ((4.,1.,.5),(-1.,1.,0.),(0.,0.,0.)):
            fit = model.fit(days(60,c,d))
            self.assertEqual(fit["weights"]["primary"],w)

    def test_likelihood_identity(self):
        a = [(i%7-3.,i%5+1.,.2*i-9.) for i in range(len(model.STEPS))]
        c,d = model.moment(a)
        for z in (0.,.25,.6,1.):
            truth = fsum(log_score(y,z*m,s)-log_score(y,0.,s) for m,s,y in a)/len(a)
            self.assertAlmostEqual(truth,z*c-z*z*d/2,places=12)
        with self.assertRaisesRegex(ValueError,"AMP_MOMENT_GRID"):
            model.moment(a[:-1])

    def test_lag_and_gap_expiry(self):
        source = days(256)
        def stamp(day,t):
            return datetime.combine(date.fromisoformat(day),t,tzinfo=ET).isoformat()
        market = [dict(session_date=h["day"],open_at=stamp(h["day"],time(9,30)),
                       close_at=stamp(h["day"],time(16))) for h in source]
        self.assertTrue(market[0]["open_at"].endswith("-05:00"))
        self.assertTrue(market[-1]["open_at"].endswith("-04:00"))
        queue,history = {},[]
        for i,h in enumerate(source):
            model.advance(i,market,history,queue,{}, {})
            self.assertEqual(model.fit(history)["through"],source[i-2]["day"] if i>=2 else None)
            queue[h["day"]] = dict(moment=None if i==1 or i==60 else h["moment"],feedback={})
            if i==61:
                self.assertEqual(len(history),60)
                self.assertFalse(model.fit(history)["active"])
        self.assertEqual(len(history),252)
        self.assertEqual(history[0]["day"],source[2]["day"])
        self.assertEqual(model.fit(history)["n"],251)

    def test_queue_must_match_sessions(self):
        with self.assertRaisesRegex(ValueError,"AMP_QUEUE"):
            model.advance(1,[{"session_date":"2024-01-02"}],[],{}, {},{})

    def test_issue_order(self):
        est = model.fit(days(60))
        p = cases(7)
        m = run_policy.overlay()
        z = model.freeze(p,est,{"primary":{}},m)
        p[-1]["mu"] = -4.
        alt = model.freeze(p,est,{"primary":{}},m)
        self.assertEqual(alt[:-1],z[:-1])
        self.assertLess(alt[-1][2]["primary"],0)
        z[-1][2]["primary"] = 4.
        with self.assertRaisesRegex(ValueError,"AMP_ISSUE"):
            model.settle(p,z,digest(canonical(z)),est,[1.]*7,False,{})
        with self.assertRaisesRegex(ValueError,"AMP_SEAL"):
            model.settle(p,z,digest(canonical(alt)),est,[1.]*7,False,{})

    def test_feedback_after_full_day_only(self):
        p = cases(len(model.STEPS))
        y = [1.]*len(p)
        for n in (12,60):
            g,feed = settle(p,y,True,n)
            self.assertEqual(feed["moment"],[.25,.25])
            self.assertEqual(g["all"]["n"],0 if n==12 else 177)
            self.assertEqual(len(feed["feedback"]),0 if n==12 else 177)
        y[6] = None
        with self.assertRaisesRegex(ValueError,"AMP_INCOMPLETE"):
            settle(p,y,True)
        g,feed = settle(p,y,False)
        self.assertIsNone(feed["moment"])
        self.assertFalse(feed["feedback"])
        self.assertEqual((g["all"]["n"],g["six"]["n"]),(176,58))
        self.assertEqual(g["six"]["missing"],1)

    def test_equal_day_weights(self):
        a = settle(cases(2),[1.,0.])[0]["all"]
        b = settle(cases(1),[-2.])[0]["all"]
        g = model._group([a,b,dict(model._empty(),issued=0,missing=0)])
        primary = g["side"]["primary"]
        self.assertAlmostEqual(primary["log_score"],sum(i["side"]["primary"]["log_score"] for i in (a,b))/2)
        self.assertEqual((primary["hits"],primary["votes"]),(1,2))
        self.assertAlmostEqual(primary["mae"],(.75+.25+2.25)/3)
        self.assertEqual(g["side"]["zero"]["votes"],0)

    def test_empty_targets(self):
        g,obs = settle([],[])
        self.assertIsNone(model._group([g["all"]])["side"]["primary"]["log_score"])
        self.assertEqual(obs,dict(moment=None,feedback={}))
        self.assertFalse(any(replay.LIMITS.values()))

    def test_missing_day_and_zero_weight_round_trip(self):
        blank = dict(day="2026-01-02",mature=False,active=False,changed=False,weights=None,
                     alarm=dict(old=False,zero=False),grids=settle([],[])[0])
        pair = cases(3)
        fitted = model.fit(days(60,-1.,1.))
        held = model.freeze(pair,fitted,{"primary":{}},run_policy.overlay())
        base = phase_metrics.grade(pair,{p["step"]:1. for p in pair})
        scored,_ = model.settle(pair,held,digest(canonical(held)),fitted,[1.]*3,False,base)
        rows = [blank]+[dict(blank,day=day,active=True,weights=fitted["weights"],grids=scored)
                        for day in ("2026-01-05","2026-01-06")]
        doc = model.summary(rows)
        self.assertEqual(doc, decode(canonical(doc)))
        test = doc["tests"][doc["primary"]]
        self.assertEqual(test["excluded_sessions"],["2026-01-02"])
        self.assertEqual(test["status"],"UNAVAILABLE")
        self.assertIsNone(test["q"])
        self.assertEqual(doc["spans"]["2026"]["silent"],2)
