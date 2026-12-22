"""Anonymous five-second arithmetic; no archive reads or empirical holdout results."""
from datetime import date, datetime, time, timedelta
from math import log, pi, sqrt
from unittest import TestCase
from unittest.mock import patch

from trading_system import midquote_fit as m


def calendar():
    # Test-only dates. The real loader independently checks its pinned calendar.
    excluded = {"01-19","02-16","04-03","05-25","06-19","07-03","09-07"}
    dates = [date(2026,1,2)+timedelta(i) for i in range(326)]
    dates = [d for d in dates if d.weekday()<5 and d.isoformat()[5:] not in excluded]
    dates = [date(2025,12,31),*dates,date(2026,11,24)]
    return [dict(session_date=d.isoformat(),exchange="NYSE",time_zone=m.ET.key,
                 session_type="regular",open_at=datetime.combine(d,time(9,30),m.ET).isoformat(),
                 close_at=datetime.combine(d,time(16),m.ET).isoformat(),
                 previous_session=dates[i-1].isoformat(),next_session=dates[i+1].isoformat(),
                 calendar_version="arithmetic",calendar_source_ref="test",
                 available_at="2026-12-01T00:00:00Z") for i,d in enumerate(dates[1:-1],1)]


def prefix():
    return [100+(i%29)/10 for i in range(4680)]


class Midpoint(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sessions = calendar()
        cls.days = [s["session_date"] for s in cls.sessions]
        cls.grid = m._grid(cls.sessions[0])

    def state(self):
        rows = [(day,"end",0,(i%3,i%5,i%7,i%11),i%13+.1*i) for i,day in enumerate(self.days[:60])]
        return m._version(rows,self.sessions,59,None)

    def test_no_open_quote_and_no_future_feature(self):
        values = prefix()
        rows = m._freeze(values,self.grid,None,"warmup")
        self.assertEqual(len(rows),192)
        self.assertEqual([r["status"] for r in rows[:15]],["short_window"]*15)
        self.assertTrue(rows[15]["slot_end"].startswith("2026-01-02T10:02:00"))
        self.assertTrue(rows[-1]["slot_end"].startswith("2026-01-02T15:54:00"))
        self.assertEqual(rows[15]["features"],tuple(m.log_bps(values[i],values[383]) for i in (359,323,203,23)))
        self.assertEqual(m._features(values[:384],384),rows[15]["features"])
        with self.assertRaises(ValueError):
            m._features(values,360)
        values[455] += 4
        self.assertEqual(m._freeze(values,self.grid,None,"warmup")[:16],rows[:16])
        train,_ = m._reveal(self.days[0],values,rows,train=True)
        self.assertEqual(len(train),177)
        self.assertEqual(train[0][-1],m.log_bps(values[383],values[455]))
        self.assertEqual(train[-1][-1],m.log_bps(values[4607],values[4679]))

    def test_fit_names_and_separate_control_scales(self):
        state = self.state()
        model = state["model"]
        self.assertEqual(model["features"],list(m._NAMES))
        self.assertNotEqual(model["zero_sigma_bps"],model["intercept_sigma_bps"])
        self.assertEqual(state["version"],m.digest(m.canonical(model)))
        for name,submodel in state["without"].items():
            self.assertNotIn(name,submodel["features"])
            self.assertEqual(set(submodel["features"]),set(m._NAMES)-{name})
        rows = m._freeze(prefix(),self.grid,state,"frozen")
        self.assertTrue(all("without" not in row for row in rows))
        self.assertEqual(rows[15]["intercept"],(model["intercept_bps"],model["intercept_sigma_bps"]))

    def test_gap_retains_issues_but_no_partial_training(self):
        state = self.state()
        values = prefix()[:456]
        forecasts = m._freeze(values,self.grid,state,"development")
        self.assertEqual(forecasts[:19],m._freeze(prefix(),self.grid,state,"development")[:19])
        train,scores = m._reveal(self.days[0],values,forecasts,train=False)
        self.assertFalse(train)
        self.assertEqual(len(scores),4)
        self.assertEqual([v.get("reason") for v in scores],[None]+["MISSING_HORIZON"]*3)
        self.assertEqual(set(scores[0]["without"]),set(m._NAMES))
        self.assertEqual(scores[0]["actual_bps"],m.log_bps(values[383],values[455]))
        with self.assertRaises(ValueError):
            m._reveal(self.days[0],values,forecasts,train=True)

    def test_unequal_denominators_and_zero_direction(self):
        def value(y):
            return {k:m._side(y,(float(k=="model"),1.)) for k in m._SIDES}
        first,second = m._day([value(0)],False),m._day([value(3),value(3)],False)
        report = m._period({"a":first,"b":second},{"b"},False)
        self.assertEqual(report["complete_only"]["observations"],2)
        self.assertEqual(report["model"]["direction_total"],2)
        self.assertEqual(report["model"]["hit_rate"],1.)
        self.assertEqual(report["model"]["covered_80"],1)
        self.assertEqual(report["model"]["covered_90"],1)
        self.assertAlmostEqual(report["model"]["mae_bps"],5/3)
        self.assertAlmostEqual(report["model"]["rmse_bps"],sqrt(3))
        self.assertAlmostEqual(report["model"]["nll"],.5*log(2*pi)+1.25)
        self.assertAlmostEqual(report["differences"]["zero"]["mean_daily_log_gain_nats"],1.)
        self.assertIsNone(m._metrics({})["model"]["nll"])

    def test_fixed_boundary_and_read_order(self):
        # Short arithmetic prefixes on testing dates keep the sequencing regression small.
        class MetadataOnly:
            def __len__(self):
                return 4680
            def __getitem__(self,key):
                raise AssertionError("embargo quote accessed")
        saved,reads,updates = {},[],[]
        def read(day):
            i = self.days.index(day)
            reads.append(i)
            if i==164:
                return dict(prefix=MetadataOnly(),complete=True,reason=None,source_pin=None)
            clean = i<=62 and i!=0 or i==163
            return dict(prefix=prefix()[:4680 if clean else 456],complete=clean,
                        reason=None if clean else "break",source_pin=None)
        def save(name,obj):
            self.assertNotIn(name,saved)
            saved[name] = True
            return m.digest(m.canonical(obj))
        def refit(rows,sessions,n,previous):
            self.assertIn(self.days[n]+".forecast.json",saved)
            self.assertTrue(all(r[0] != self.days[0] for r in rows))
            updates.append(n)
            return dict(state,through=self.days[n],version=str(n))
        state = self.state()
        with patch.object(m,"_version",refit):
            report = m.run(self.sessions,read,save)
        self.assertEqual(reads,list(range(225)))
        self.assertEqual(updates,[60,61,62,163])
        days = report["days"]
        self.assertEqual(days[61]["not_ready"],177)
        self.assertEqual(days[62]["version"],"60")
        self.assertEqual(days[63]["version"],"61")
        self.assertEqual(days[64]["version"],"62")
        self.assertEqual(days[164]["issued"],0)
        self.assertTrue(all(r["version"]=="163" and r["updated"] is None and r["factors_sha256"] is None
                            for r in days[165:]))
        self.assertEqual(report["development"]["family"]["registered"],4)
        self.assertEqual(report["development"]["complete_only"]["evaluated_days"],2)
        self.assertEqual(report["frozen_evaluation"]["evaluated_days"],60)
        self.assertNotIn("factors",report["frozen_evaluation"])
        self.assertEqual(report["day_credit"],0)
        self.assertFalse(report["eligible"])
