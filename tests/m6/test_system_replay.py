"""Anonymous boundary arithmetic only. No external feed, issue or user material."""
from datetime import datetime, timedelta, timezone
from unittest import TestCase

from trading_system import midquote_archive as mq, replay_clock as clock, replay_news as news
from trading_system import replay_reports as reports, replay_controls as controls, system_replay as system
from trading_system.core import canonical, digest


class MidpointTape(TestCase):
    @staticmethod
    def point(n, value=100):
        return dict(ts=datetime(2026, 3, 10, 9, 30, tzinfo=timezone.utc)+timedelta(seconds=5*n),
                    halted=False, depth5_truncated=False, spread=1, midquote=value,
                    depth0_bid=1, depth0_ask=1, depth5_ask=1, depth5_bid=1)

    def test_maximum_change_inclusive_decimal(self):
        for v in (80., 120., 79.99, 120.01):
            self.assertEqual(mq._quality_break(v, 100., 1.), "ABRUPT_MIDPOINT")
        for v in (8.08, 12.12):
            self.assertEqual(mq._quality_break(v, 10.10, 9999.), "ABRUPT_MIDPOINT")
        for v in (8.081, 12.119):
            self.assertIsNone(mq._quality_break(v, 10.10, 9999.99))
        self.assertEqual(mq._quality_break(11., None, 10000.), "EXTREME_SPREAD")

    def test_preserve_prefix_and_never_restart(self):
        opening = "2026-03-10T09:30:00-04:00"
        for change, reason in [
            (dict(midquote=51.), "ABRUPT_MIDPOINT"),
            (dict(midquote=0.), "INVALID_MIDPOINT"), (dict(halted=True), "HALT_OR_UNKNOWN"),
            (dict(spread=None), "UNVERIFIED_SPREAD"), (dict(spread=10000.), "EXTREME_SPREAD"),
            (dict(depth5_ask=None), "UNVERIFIED_DEPTH"), (dict(ts=None), "TIME_DISCONTINUITY"),
            (dict(depth5_truncated=True), "DEPTH_TRUNCATED")]:
            p = [self.point(1), dict(self.point(2), **change), self.point(3)]
            self.assertEqual(mq.safe_prefix(p, opening, None), ([100], reason))
        p = [self.point(1), self.point(2)]
        self.assertEqual(mq.safe_prefix(p, opening, "09:30:05"), ([100], "SOURCE_TRUNCATED"))
        self.assertEqual(mq.safe_prefix(p[1:], opening, ""), ([], "TIME_DISCONTINUITY"))


class AsKnown(TestCase):
    def title(self, seen, key="k"):
        return dict(available_at=seen, run_end=seen, eligible=False, published_at=None, has_body=False,
                    evidence_level="headline", time_precision="unknown", source_sha256=digest(key.encode()),
                    stable_key_sha256=key, article_id=key)

    def test_observation_is_not_publication(self):
        now = "2026-03-10T23:59:00-04:00"
        next_day = "2026-03-11T00:00:00-04:00"
        archive = news.Index([self.title(now), self.title(next_day, "later")], [], [])
        r = archive.cycle(now)
        self.assertEqual((r["intake"]["unique"], r["intake"]["no_publication_clock"]), (1,1))
        self.assertFalse(r["intake"]["evidence"])
        self.assertEqual(r["agent1"], "NO_QUALIFIED_RESEARCH")
        self.assertFalse(r["released"])
        with self.assertRaisesRegex(ValueError, "RETROACTIVE_NEWS"):
            news.Index([dict(self.title(now), captured_at=next_day)], [], [])
        self.assertIsNone(news.preview(review={}, evidence={}, version="", effective="",
                                        available_at=next_day, cutoff=now))

    def test_old_publication_late_receipt_and_duplicate(self):
        t = "2026-03-10T23:59:00-04:00"
        row = dict(available_at=t, approved_for_prediction=False, event_eligible=False,
                   is_shadow=False, is_backfill=False, published_at="2026-03-01T09:00:00-05:00",
                   evidence_level="body", article_id="a", time_precision="exact",
                   revision=1, actual_skill2_eligible=True, consumer="skill2", admission="evidence",
                   status="READY", coverage="complete", source_sha256="a"*64)
        archive = news.Index([], [row, dict(row, article_id="b", duplicate_of="a")], [])
        self.assertEqual(archive.window("2026-03-09T07:00:00-04:00", t)["early_publications"], 2)
        self.assertFalse(archive.cycle("2026-03-09T23:59:00-04:00")["intake"]["skill2"])
        self.assertEqual(archive.cycle(t)["intake"]["skill2"], ["a@1"])
        with self.assertRaisesRegex(ValueError, "REQUIRES_EVENT_REPLAY"):
            news.Index([], [dict(row, event_eligible=True)], [])

    def test_exact_match_waits_for_strictly_later_issue(self):
        from trading_system.midquote_months import annotations
        a, b = "2026-03-10T10:02:00-04:00", "2026-03-10T10:04:00-04:00"
        index = news.Index([self.title(a), self.title(b, "later")], [], [])
        session = dict(open_at="2026-03-10T09:30:00-04:00", close_at="2026-03-10T16:00:00-04:00")
        first = dict(slot_end=a, status="issued")
        later = dict(slot_end=b, status="issued")
        notes = annotations(news=index, session=session, forecast=dict(records=[first, later]),
                            review=dict(results=[dict(first, actual_bps=1.), later]))
        self.assertEqual((notes["assigned"], notes["unusable"], notes["paired_windows"]), (1,1,0))
        self.assertFalse(notes["used_for_features"])

    def test_weekend_and_early_close(self):
        stamp = "2026-12-14T18:01:00-05:00"
        schedule = clock.schedule("2026-11-24", "2026-11-30", cycle_anchor="2026-11-23",
                                  as_of=stamp,calendar_available_at=stamp)
        self.assertEqual([x["version"] for x in schedule[-1]["checkpoints"]], ["friday","v1","v2"])
        early = schedule[-2]["session"]
        trace = clock.slot_checks(early, as_of=stamp, health_by_end={}, instrument="unit")
        self.assertEqual(trace["expected"], 102)
        self.assertEqual(trace["issued"], 0)
        self.assertEqual(trace["windows"][-1][1], early["close_at"])
        x = system._timeline(schedule[-1], news.Index([], [], []), None, None, early["close_at"])
        self.assertEqual([v["data"]["prior"] is not None for v in x], [False,True,True])
        self.assertTrue(all(v["data"]["agent3"]["start"][:10]=="2026-11-24" for v in x))
        with self.assertRaisesRegex(ValueError, "LABEL_REPLAY_REQUIRED"):
            system.cold_status(["entry"])

    def test_month_chart_missing_and_safety(self):
        graph = reports.chart("A", ["a","b","c"], [("X",[1,None,4])])
        self.assertEqual(graph.count("<circle"),2)
        self.assertIn('<path d="M66.00,185.00 M524.00,21.00"', graph)
        self.assertIn("本期无",reports.chart("A",["a"],[("X",[None])]))
        self.assertIn(b"footer{overflow-wrap:anywhere", reports.page("", "", "", ""))
        with self.assertRaisesRegex(ValueError,"PLOT_COVERAGE"):
            reports.chart("A",["a"],[("X",[101])],percent=True)


class TestsControls(TestCase):
    def test_equal_day_scores_and_pooled_errors(self):
        def row(a):
            return {k:dict(log_score=a if k=="model" else 0., error_bps=a, hit=None, hits=None)
                    for k in controls.NAMES}
        r = controls.aggregate([{"a":row(2)}, {"a":row(6),"b":row(4)}])
        self.assertEqual(r["differences"]["market_beta"]["log_score"],3.5)
        self.assertEqual(r["sides"]["model"]["mae_bps"],4)
        self.assertEqual(r["sides"]["model"]["interval_count"],0)
        with self.assertRaisesRegex(ValueError,"UNPAIRED_REPLAY"):
            controls.aggregate([{"a":{"model":{}}}])

    def test_t_minus_two_and_aci_lock(self):
        symbols = ["A"]
        c = controls.Controls(symbols, {})
        for d in ("01","02"):
            pre = dict(day=d,phase="warmup",model=None)
            review = dict(day=d,phase="warmup",forecast_sha256=digest(canonical(pre)))
            self.assertFalse(c.close(pre, review, None)["updated"])
        model = dict(daily=dict(through="02"),effective_from="02")
        pre = dict(day="02", phase="development", through="02",model=model,version=digest(canonical(model)))
        with self.assertRaisesRegex(ValueError,"CONTROL_MODEL"):
            c.seal(pre,{})
        with self.assertRaisesRegex(ValueError,"CONTROL_FORECAST"):
            c.close(pre, review, None)
        self.assertEqual(len(c.pending),2)
