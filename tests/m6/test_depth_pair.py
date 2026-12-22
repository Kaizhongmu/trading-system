"""Isolated boundary arithmetic only. No production evidence or sample files."""
from datetime import date
from math import isclose
from unittest import TestCase

from trading_system import depth_archive as archive, depth_pair as pair, depth_replay as replay
from trading_system import midquote_fit, replay_controls, seasonality, trading_clock
from trading_system.live_policy import live_settings
from trading_system.run_policy import overlay


class DepthWalk(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sessions = [r for r in trading_clock.calendar_rows(
            date(2025,1,2), date(2026,8,27), available_at="2026-12-01T15:00:00Z") if r["open_at"]]
        cls.days = [s["session_date"] for s in cls.sessions]
        cls.grid = midquote_fit._grid(cls.sessions[0])
        cls.rule = live_settings()["R02"]
        cls.settings = overlay()

    def test_flag_equality_and_missing_side(self):
        self.assertFalse(archive._flag(dict(depth0_bid=3., depth0_ask=3.)))
        self.assertTrue(archive._flag(dict(depth0_bid=3., depth0_ask=2.)))
        for x in (None, False, float("inf"), -1):
            with self.assertRaisesRegex(ValueError, "QUEUE_SIDE"):
                archive._flag(dict(depth0_bid=1, depth0_ask=x))

    def test_centered_does_not_pad_missing_or_change_position(self):
        previous = [{384:i < 10, 408:False} for i in range(20)]
        self.assertTrue(isclose(pair.centered(384,True,previous,self.rule),2/3))
        self.assertEqual(pair.centered(408,True,previous,self.rule),1)
        previous[-1] = {408:True}
        self.assertIsNone(pair.centered(384,True,[{384:True}]+previous,self.rule))
        self.assertIsNone(pair.centered(408,False,previous[1:],self.rule))
        with self.assertRaisesRegex(ValueError, "FLAG_REFERENCE"):
            seasonality.centered_flag(1, [True]*20, self.rule)

    def test_short_day_and_post_close_row(self):
        early = next(s for s in self.sessions if s["session_type"] != "regular")
        args = ((),self.rule,None,{},self.settings)
        rows = replay._predict(early,dict(mid=[],flags={}),*args)
        self.assertEqual(len(rows),102)
        self.assertIn("12:54:", rows[-1]["slot_end"])
        with self.assertRaisesRegex(ValueError, "QUEUE_EARLY"):
            replay._predict(early,dict(mid=[1]*2521,flags={}),*args)

    def test_t_minus_one_cannot_affect_fit_or_replace_a_gap(self):
        def batch(i,d):
            return [(d,"end",0,(i%3,i%5,i%7,i%11),i%13+.1*i)]
        batches = {d:batch(i,d) for i,d in enumerate(self.days)}
        extra = {d:{"end":(i%2)-.4} for i,d in enumerate(self.days)}
        del batches[self.days[100]]
        args = (300,self.days,self.sessions,batches,extra,None,())
        fit, selected, changed = replay._advance(*args)
        self.assertTrue(changed)
        self.assertEqual(len(selected),251)
        self.assertEqual((selected[0],selected[-1]),(self.days[47],self.days[298]))
        batches[self.days[299]] = None
        extra[self.days[299]] = {"end":100}
        self.assertEqual(fit,replay._advance(*args)[0])
        self.assertEqual(fit["models"]["model"]["scales"][-1],1)
        self.assertEqual(len(fit["models"]["without"]["scales"]),4)

    def test_slot_119_120_and_delayed_feedback(self):
        errors = pair.new_errors()
        row = {"384":{name:dict(hits=None,error_bps=1.) for name in pair.SIDES}}
        for _ in range(119):
            pair.settle(errors,row,self.settings)
        self.assertIsNone(pair._band(errors,"zero",384,0.,self.settings))
        pair.settle(errors,row,self.settings)
        self.assertEqual(pair._band(errors,"zero",384,0.,self.settings),
                         {"80":[-1.1,1.1],"90":[-1.1,1.1]})
        self.assertIsNone(pair._band(errors,"zero",408,0.,self.settings))
        for name, value in row["384"].items():
            value.update(hits={"80":name=="zero","90":True})
        pair.settle(errors,row,self.settings)
        self.assertNotEqual(errors["model"]["384"]["rates"][80],errors["zero"]["384"]["rates"][80])
        self.assertEqual(errors["model"]["384"]["rates"][90],errors["zero"]["384"]["rates"][90])

    def test_first_prefix_and_future_return(self):
        prior = tuple({384:True} for _ in range(20))
        def freeze(prices):
            return pair.freeze(self.grid[15:16],prices,{384:False},prior,self.rule,None,
                               pair.new_errors(),self.settings)
        prices = [100.+i%7 for i in range(384)]
        first = freeze(prices)
        self.assertEqual(first,freeze(prices+[300.]*72))
        self.assertAlmostEqual(first[0]["centered"],-1)
        x = dict(first[0],status="PAIRED",predictions={k:[0.,1.] for k in pair.SIDES},
                 bands={k:None for k in pair.SIDES})
        def reveal(tail):
            return pair.close(self.days[0],prices+tail,[x],clean=False)
        self.assertEqual(reveal([100.]*71)[-1],[384])
        a = reveal([100.]*72+[2.])
        self.assertEqual(a,reveal([100.]*72+[6.]))
        self.assertNotEqual(a,reveal([100.]*71+[101.]))
        self.assertFalse(a[0])
        self.assertTrue(pair.metrics([a[2]])["sides"]["model"]["total"])

    def test_holdout_fence_and_clocks(self):
        cfg = {k:self.settings[k] for k in ("T09","S22","T14")}
        plan = dict(study="HIST-07",version=1,policy=archive.POLICY,day_credit=0,settings=cfg,
                    point_in_time=False,orders=False,eligible=False,independent_test=False,
                    dates=self.days,calendar=archive.digest(archive.canonical(self.sessions)),exclude_from=self.days[-1])
        with self.assertRaisesRegex(ValueError, "QUEUE_DATES"):
            archive._scope(plan,self.sessions)

    def test_reporting_separates_control_only_from_missing_pairs(self):
        from trading_system.depth_reports import _counts
        row = dict(day="earlier",status={"WITHOUT_ONLY":4},base_only={"n":2},
                   scored=0,unscored=1)
        summary = _counts([row])
        self.assertIn("本期无新配对",summary)
        self.assertIn("配对缺结果 1 格",summary)
        self.assertIn("仅对照发出 4 格，已核 2 格，缺结果 2 格",summary)
        self.assertIn("末次配对评分日为 earlier",_counts([dict(row,scored=1),dict(row,day="later")]))

    def test_no_proxy_market_beta(self):
        with self.assertRaisesRegex(ValueError, "UNPAIRED_REPLAY"):
            replay_controls.aggregate([{"step":{k:None for k in pair.SIDES}}])
        with self.assertRaisesRegex(ValueError, "CONTROL_NAMES"):
            replay_controls.aggregate([],names=("model","without"))
