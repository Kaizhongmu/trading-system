"""Small arithmetic invariants. None of these fixtures are replay evidence."""
from copy import deepcopy
from datetime import date, timedelta
from unittest import TestCase

from trading_system import center_replay, center_study as m, run_policy, trading_clock
from trading_system.core import canonical, digest
from trading_system.shadow_exchange import timestamp


def training_rows(n=60,sign=1.):
    moment = m.moments([(s,x*.5,10.,x*sign) for i,s in enumerate(m.STEPS) for x in ((i%3)-1,)])
    return [dict(day=(date(2023,1,1)+timedelta(days=i)).isoformat(),moments=moment) for i in range(n)]


class Center(TestCase):
    def setUp(self):
        market = [s for s in trading_clock.calendar_rows(date(2025,1,2),date(2025,1,16),
                  available_at=timestamp()) if s["session_type"]=="regular"]
        self.market = market
        self.session = market[2]
        self.day = self.session["session_date"]
        self.settings = run_policy.overlay()
        self.streams = {name:{} for name in m.BANDS}
        self.fit = m.fit(training_rows())
        self.source = []
        self.targets = {}
        for step in m.STEPS:
            start = m.instant(self.session["open_at"])+timedelta(seconds=step*5)
            self.source.append(dict(step=step,start=start.isoformat(),end=(start+m.slots.HORIZON).isoformat(),
                                    sides={"with":[1.,10.]}))
            self.targets[step] = dict(y=1.,scores={"with":m.midquote_fit._side(1.,[1.,10.])})

    def issue(self):
        return m.freeze(self.session,self.fit["through"],self.source,self.fit,self.streams,self.settings)

    def settle(self,points,full=True):
        return m.settle(self.day,self.source,points,digest(canonical(points)),self.fit,self.targets,full)

    def test_prior_clip_eligibility_and_order(self):
        self.assertFalse(m.fit(training_rows(59))["active"])
        self.assertEqual(self.fit["params"]["beta"],.5)
        self.assertEqual(m.fit(training_rows(sign=-1))["params"]["beta"],0.)
        rows = training_rows()
        rows[-1]["moments"] = None
        self.assertFalse(m.fit(rows)["active"])
        for altered in (rows[::-1],rows+rows[-1:],training_rows(253)):
            with self.assertRaises(ValueError):
                m.fit(altered)
        equal = m.moments([(s,0.,1.,12.) for s in m.STEPS])
        self.assertEqual(equal["z"],4.)
        fitted = m.fit([dict(day=v["day"],moments=equal) for v in rows])
        self.assertEqual(fitted["params"]["alpha"],.02)
        self.assertEqual(fitted["params"]["beta"],0.)
        self.assertEqual(fitted["params"]["local"],[0.]*12)

    def test_issue_future_independence_and_grid(self):
        self.assertEqual((len(m.STEPS),m.TIMES[0],m.TIMES[-1]),(177,0,11))
        pts = self.issue()
        self.source[-1]["sides"]["with"][0] = 4.
        self.assertEqual(pts[:-1],self.issue()[:-1])
        self.source[0]["end"] = self.source[0]["start"]
        with self.assertRaisesRegex(ValueError,"CENTER_TIME"):
            self.issue()

    def test_reject_modified_mean_and_sigma(self):
        for key in m.NAMES:
            pts = self.issue()
            pts[1][2][key] += .1
            with self.assertRaisesRegex(ValueError,"CENTER_MATCH"):
                self.settle(pts)
        pts = self.issue()
        pts[0][1] *= 2.
        with self.assertRaisesRegex(ValueError,"CENTER_MATCH"):
            self.settle(pts)

    def test_lag_and_partial(self):
        pts = self.issue()
        scores,update = self.settle(pts)
        self.assertEqual((scores["grids"]["all"]["n"],scores["grids"]["six"]["n"]),(177,59))
        self.assertEqual(scores["grids"]["all"]["side"]["zero"]["votes"],0)
        del self.targets[m.STEPS[1]]
        del self.targets[m.STEPS[3]]
        scores,partial = self.settle(pts,False)
        self.assertEqual((scores["grids"]["all"]["n"],scores["grids"]["six"]["n"]),(175,58))
        self.assertIsNone(partial["moments"])
        self.assertFalse(partial["feedback"])
        with self.assertRaisesRegex(ValueError,"CENTER_COMPLETE"):
            self.settle(pts)
        queue = {self.day:update,self.market[3]["session_date"]:None}
        history = []
        with self.assertRaisesRegex(ValueError,"CENTER_QUEUE"):
            m.roll(3,self.market,queue,history,self.streams,self.settings)
        self.assertTrue(m.roll(4,self.market,queue,history,self.streams,self.settings))
        self.assertEqual(len(history),1)
        self.assertEqual(len(self.streams["center"][str(m.STEPS[0])]["errors"]),1)

    def test_version_and_families(self):
        pts = self.issue()
        scores,_ = self.settle(pts)
        self.fit["params"]["alpha"] = 2.
        with self.assertRaisesRegex(ValueError,"CENTER_MODEL"):
            self.issue()
        doc = m.review([dict(scores,day="2026-01-05")])
        self.assertEqual(doc["family"]["registered"],32)
        self.assertEqual(doc["reports"][m.METHOD["primary"]]["paired_sessions"],1)
        self.assertFalse(doc["screens"])
        self.assertEqual(m._group([scores["grids"]["all"]])["paired"]["center"]["n"],177)

    def test_preopen_prefix_and_full_ledger_use_identical_maturity(self):
        rows = training_rows(258)
        for i in (0,1,2,3,60,61,252,253,254,257):
            start = max(0,i-253)
            mature = rows[start:max(0,i-1)]
            for ledger in (rows,rows[:i]):
                actual = center_replay._mature(ledger,i)
                self.assertEqual(actual,mature)
                fit = m.fit(actual)
                self.assertEqual(fit["through"],rows[i-2]["day"] if i>=2 else None)
                self.assertEqual(fit["active"],i>=61)
                self.assertEqual(fit["n"],min(252,max(0,i-1)))
        with self.assertRaisesRegex(ValueError,"CENTER_PREFIX"):
            center_replay._mature(rows[:3],4)
