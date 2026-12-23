"""Public chronology tests. All market observations and receipts stay local."""
from datetime import timedelta
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import TestCase

from trading_system import depth_archive, early_archive as source, intraday_tuning as tune
from trading_system import live_policy, replay_news, replay_session, run_policy, transfer_study as run
from trading_system.core import canonical, instant


def protocol():
    regs = run_policy.overlay()
    return dict(schema="HIST-16", policy=tune.TUNE_POLICY, base=depth_archive.POLICY, start_empty=True,
                orders=False, eligible=False, independent_test=False, production=False, point_in_time=False,
                day_credit=0, sources=source.SOURCE, commit="d"*40, session_lag=2, approved_articles=0,
                registered_at="2022-01-05T09:00:00-05:00",warmup_year=2020,stress_year=2021,
                calendar=dict(all=run.dates(),closed=run.CLOSED.copy(),short=run.SHORT.copy()),
                reference=run.REFERENCE, settings={k:regs[k] for k in ("T09","T14","S22")},
                rule=live_policy.live_settings()["R02"])


class LockedTransfer(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = run.calendar(protocol())
        cls.items = list(source._timeline(cls.rows,run.dates()))
        cls.index = {r["session_date"]:i for i,r in enumerate(cls.rows)}

    def test_older_exchange_only(self):
        self.assertEqual(len(self.rows),505)
        self.assertEqual((self.rows[252]["session_date"],self.rows[253]["session_date"]),
                         ("2020-12-31","2021-01-04"))
        self.assertEqual(self.rows[-1]["session_date"],"2021-12-31")
        self.assertIn("2020-02-28",self.index)
        self.assertNotIn("2020-07-03",self.index)
        self.assertNotIn("2021-12-24",self.index)
        self.assertEqual([d for d,i in self.index.items() if self.rows[i]["session_type"]=="early_close"],
                         ["2020-11-27","2020-12-24","2021-11-26"])
        for d in run.SHORT:
            r = self.rows[self.index[d]]
            self.assertEqual(instant(r["close_at"])-instant(r["open_at"]),timedelta(minutes=210))
        with self.assertRaisesRegex(ValueError,"EARLY_ORDER"):
            list(source.timeline(self.rows))
        for k in ("closed","short","all"):
            bad = protocol()
            bad["calendar"][k].pop()
            with self.assertRaisesRegex(ValueError,"TRANSFER_DATES"):
                run.calendar(bad)
        with self.assertRaisesRegex(ValueError,"TRANSFER_CLOCK"):
            run.calendar(dict(protocol(),registered_at="2020-12-10T10:10:00-05:00"))

    def test_frozen_policy_no_contamination(self):
        plan = protocol()
        before = dict(plan,registered_at="2022-01-04T09:00:00-05:00")
        run.scope(plan,before)
        for k,v in dict(policy={},base={},session_lag=1,stress_year=2022,rule={},settings={},sources="",
                        production=True,day_credit=1,eligible=True,orders=True,approved_articles=1,
                        independent_test=True,start_empty=False,point_in_time=True).items():
            with self.subTest(k=k),self.assertRaisesRegex(ValueError,"TRANSFER_SCOPE"):
                run.scope(dict(plan,**{k:v}),before)
        for mod in (dict(policy={}),dict(settings={}),dict(registered_at="2023-01-06T09:00:00-05:00")):
            with self.assertRaisesRegex(ValueError,"TRANSFER_SCOPE"):
                run.scope(plan,dict(before,**mod))

    def test_no_claims_before_open(self):
        news = replay_news.Index((),(),())
        prev = "2019-12-31T16:00:00-05:00"
        count,cycles,days = 0,0,run.dates()
        for i,r in enumerate(self.rows):
            actions = run._news(self.items[i],prev,news)
            order = [instant(a["at"]) for a in actions]
            self.assertEqual(order,sorted(order))
            self.assertLess(instant(prev),order[0])
            self.assertLess(order[-1],instant(r["open_at"]))
            count += sum(a["type"]=="intake" for a in actions)
            cycles += sum(a["type"]=="cycle" for a in actions)
            self.assertEqual(self.items[i]["prior_days"],days[max(0,i-3):i])
            prev = r["close_at"]
        self.assertEqual((cycles,count),(35,730))
        self.assertEqual([p["version"] for p in self.items[253]["checkpoints"]],
                         ["initial","friday","v1","v2"])
        self.assertEqual([p["cutoff_at"][:16] for p in self.items[253]["checkpoints"]],
                         ["2020-12-31T23:59","2021-01-01T23:59","2021-01-03T23:59","2021-01-04T08:30"])

    def test_warm_month_callbacks_and_isolation(self):
        seen = []
        def observe(m,values):
            seen.append((m,values))
            if values:
                values["side"]["current"]["votes"] = 0
        for m in ("a","b"):
            empty = tune.comparison([dict(n=0)],test=False)
            run._notify(observe,m,empty)
        self.assertEqual(seen,[("a",None),("b",None)])
        report = dict(side=dict(current=dict(votes=1)))
        orig = canonical(report)
        run._notify(observe,"c",report)
        self.assertEqual(seen[-1][1]["side"]["current"]["votes"],0)
        self.assertEqual(canonical(report),orig)
        run._notify(None,"d",None)
        self.assertEqual(len(seen),3)

    def test_warm_prefix_recovery_never_rewrites(self):
        with TemporaryDirectory() as d:
            folder = Path(d).resolve()
            save,_ = replay_session._pinned(folder,False)
            val = dict(summary=None)
            pin = save("warm.json",val)
            asset = folder/"warm.json"
            before = asset.stat().st_ino
            with self.assertRaises(ValueError):
                replay_session._pinned(folder,False)[0]("warm.json",dict(summary={}))
            save,finish = replay_session._pinned(folder,False)
            self.assertEqual(save("warm.json",val),pin)
            run._notify(lambda m,v:self.assertIsNone(v),"a",val["summary"])
            save("next.json",dict(previous=pin))
            finish()
            self.assertEqual(asset.stat().st_ino,before)
