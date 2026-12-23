"""Historical only. Calendar and isolation guardrails independent of any private archives."""
from datetime import datetime, timedelta, timezone
from math import fsum
from unittest import TestCase
from unittest.mock import patch

from trading_system import archive_axis as axis, depth_archive, depth_pair, early_archive as source
from trading_system import early_replay as run, live_policy, replay_news, run_policy, scheduled_risk
from trading_system import history_fit, trading_clock
from trading_system.core import ET, canonical, instant


def plan():
    regs = run_policy.overlay()
    return dict(schema="HIST-12", policy=source.POLICY, orders=False, eligible=False, independent_test=False,
                point_in_time=False, day_credit=0, sources=source.SOURCE, commit="e"*40,
                registered_at="2025-01-04T09:00:00-05:00", events=source.EVENTS.copy(),
                calendar=dict(all=source.dates(), closed=source.CLOSED.copy(), short=source.SHORT.copy()),
                clock_refs=source.REFS, settings={k:regs[k] for k in ("T09","T14","S22")},
                rule=live_policy.live_settings()["R02"])


class Early(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = source.calendar(plan())
        cls.items = list(source.timeline(cls.rows))
        cls.by_day = {r["session_date"]:r for r in cls.rows}

    def test_calendar_isolated(self):
        self.assertEqual([len(self.rows[:250]),len(self.rows[250:])],[250,252])
        self.assertEqual(self.rows[249]["session_date"],"2023-12-29")
        self.assertEqual(self.rows[250]["previous_session"],self.rows[249]["session_date"])
        self.assertEqual(self.rows[-1]["session_date"],"2024-12-31")
        self.assertNotIn("2023-04-07",self.by_day)
        self.assertNotIn("2024-03-29",self.by_day)
        self.assertIn("2024-11-07",source.EVENTS)
        self.assertEqual(len(source.EVENTS),16)
        self.assertTrue(all(len(scheduled_risk.scheduled_slots(self.by_day[d]))==6 for d in source.EVENTS))
        self.assertTrue(all(not scheduled_risk.scheduled_slots(self.by_day[d]) for d in source.SHORT))
        self.assertTrue(self.by_day["2024-11-29"]["close_at"].endswith("13:00:00-05:00"))
        self.assertTrue(self.by_day["2023-07-03"]["close_at"].endswith("13:00:00-04:00"))
        with self.assertRaisesRegex(ValueError,"CALENDAR_RANGE"):
            trading_clock.calendar_rows(datetime(2024,1,2).date(),datetime(2024,1,3).date(),
                                       available_at=plan()["registered_at"])

    def test_moved_dates_or_wrong_era(self):
        for key in ("closed","all","short"):
            p = plan()
            p["calendar"][key].pop()
            with self.assertRaisesRegex(ValueError,"EARLY_DATES"):
                source.calendar(p)
        p = plan()
        p["events"][-2] = "2024-11-06"
        with self.assertRaisesRegex(ValueError,"EARLY_DATES"):
            source.calendar(p)
        with self.assertRaisesRegex(ValueError,"EARLY_CLOCK"):
            source.calendar(dict(plan(),registered_at="2024-12-31T15:59:59-05:00"))
        with self.assertRaisesRegex(ValueError,"EARLY_ORDER"):
            list(source.timeline(self.rows[1:]))

    def test_no_inherited_learnings_or_live_rights(self):
        p = plan()
        source._scope(p)
        for k,v in (("eligible",True),("independent_test",True),("day_credit",1),("orders",True),
                    ("policy",dict(p["policy"],no_transfer=False)),("commit","main"),
                    ("settings",dict(p["settings"],T14={})),("schema","HIST-07")):
            with self.assertRaisesRegex(ValueError,"EARLY_SCOPE"):
                source._scope(dict(p,**{k:v}))
        self.assertTrue(run._idea())
        self.assertEqual(depth_archive.POLICY["lag"],2)

    def test_intake_cycles_and_cutoff(self):
        news = replay_news.Index((),(),())
        actions = [run._windows(self.items,i,news) for i in range(len(self.items))]
        self.assertEqual(sum(a["type"]=="cycle" for v in actions for a in v),35)
        self.assertEqual(sum(a["type"]=="intake" for v in actions for a in v),729)
        self.assertEqual([p["version"] for p in self.items[250]["checkpoints"]],
                         ["friday","sunday","v1","v2"])
        self.assertTrue(all(instant(a["at"])<instant(self.rows[i]["open_at"])
                            for i,v in enumerate(actions) for a in v))
        self.assertEqual(self.items[0]["checkpoints"][0]["version"],"prehistory_gap")
        self.assertFalse(any(a["data"].get("formal_scores") for v in actions for a in v))
        with patch.object(news,"cycle",return_value={"formal_scores":1}):
            with self.assertRaisesRegex(ValueError,"EARLY_NEW_MEMBERS"):
                run._windows(self.items,0,news)

    def test_old_period_scope_filters_future_documents(self):
        files = [s for s in source.dates() if s not in source.SHORT][2:]
        p = dict(plan(),download_only=files,manifest_gaps=source.dates()[:2])
        lines = [f"{d},year={d[:4]}/date={d}/part-0.parquet,4680,ref,false," for d in files]
        lines.extend(f"{d},excluded,0,n/a,no," for d in source.SHORT)
        lines.extend(["2025-01-02,no,0,n/a,no,", "2022-12-30,no,0,n/a,no,"])
        header = "date,path,rows,sha256,truncated,data_end\n"
        pins = {d+ext:"ref" for d in files for ext in (".parquet",".parquet.json")}
        def check(rows,keys=pins):
            return source._manifest(p,self.rows,(header+"\n".join(rows)).encode(),keys)
        self.assertEqual(sorted(check(lines)),sorted(files+source.SHORT))
        for bad in (lines[1:],lines+[lines[0]],[lines[0].replace(",4680,",",4681,"),*lines[1:]]):
            with self.assertRaises(ValueError):
                check(bad)
        with self.assertRaisesRegex(ValueError,"EARLY_MANIFEST"):
            check(lines,{**pins,"extra":"ref"})

    def test_symmetric_fit_preserves_daily_bytes_and_recomputes_each_window(self):
        # Independent dense reference from before the one-triangle optimization.
        def dense(columns, target):
            def cov(a, b):
                return fsum(u*v for u,v in zip(a,b))/len(target)
            gram = [[cov(a,b)+(history_fit._RIDGE if i == j else 0)
                     for j,b in enumerate(columns)] for i,a in enumerate(columns)]
            return gram, [cov(a,target) for a in columns]

        p, days = plan(), source.dates()
        day = source.EVENTS[-1]
        i = days.index(day)
        window = days[i-253:i-1]
        batches = {d:[(d,"end",0,((j%3)*1e-7,j%5,j%7,j%11),j%13+.1*j)]
                   for j,d in enumerate(window) if j != 40}
        extra = {d:{"end":(j%2)-.4} for j,d in enumerate(window)}
        flags = {step:True for step in range(384,4609,24)}
        tape = dict(complete=True,mid=[100.+(n%7)/10 for n in range(4680)],flags=flags)

        def simulate():
            chosen = depth_pair.training_days(days,batches,i)
            model = depth_pair.fit_pair(self.rows,i,chosen,batches,extra,None)
            frozen = run._freeze(self.rows[i],tape,model,p["settings"],p["rule"],[flags]*20,
                                 depth_pair.new_errors(),[],{k:{} for k in run.scale.BANDS},
                                 {k:{} for k in scheduled_risk.SIDES},True)
            _, records, issued, planned = frozen
            settled = run._settle(day,tape,records,issued,planned,True)
            self.assertEqual((len(issued),len(planned),len(settled[5])),(177,6,6))
            return canonical((model,frozen,settled))

        with patch.object(history_fit,"_normal",dense):
            expected = simulate()
        self.assertEqual(simulate(),expected)
        # The same date keys with different admitted features cannot reuse old statistics.
        extra[window[-1]]["end"] += .1
        changed = simulate()
        self.assertNotEqual(changed,expected)
        with patch.object(history_fit,"_normal",dense):
            self.assertEqual(changed,simulate())

    def test_t_minus_two_and_missing_dates_are_not_padded(self):
        days = source.dates()
        batches = {d:True for d in days}
        self.assertEqual(depth_pair.training_days(days,batches,250)[-1],days[248])
        batches[days[20]] = False
        chosen = depth_pair.training_days(days,batches,260)
        self.assertEqual((chosen[0],chosen[-1],len(chosen)),(days[7],days[258],251))
        source_day = dict(complete=False,mid=[])
        with patch.object(depth_pair,"close",return_value=([1],{},{},{},[])):
            with self.assertRaisesRegex(ValueError,"EARLY_FEEDBACK"):
                run._settle(days[0],source_day,[],[],[],False)


class OpaqueClocks(TestCase):
    end = datetime(2026,1,9,21,tzinfo=timezone.utc)
    header = b"timestamp,open,high,low,close,volume\n"
    minute = datetime(2026,1,5,9,30,tzinfo=ET)

    def test_do_not_decode_the_suffix(self):
        for value in (b"opaque", b"\xff\x01", b"0.0,0,0,0,0"):
            row = self.header+b"2026-01-05 09:30:00,"+value+b"\n"
            self.assertEqual(axis.axis(row,1,self.end),(self.minute,))

    def test_clocks_must_be_ordered_completed_and_unambiguous(self):
        line = b"2026-01-05 09:30:00,?\n"
        for raw in (line+line,b"2026-01-05 09:31:00,?",b"2026-01-05 09:30:00",
                    b"2025-11-02 01:30:00,?",b"2026-01-09 16:00:00,?",b""):
            with self.assertRaises(ValueError):
                axis.axis(self.header+raw,5,self.end)

    def test_future_absence_cannot_change_input_and_five_minute_cannot_fill(self):
        books = {role:{i:tuple(self.minute+timedelta(minutes=n) for n in range(0,390,i)) for i in (1,5)}
                 for role in axis.ROLES}
        before = axis.coverage(books,self.end.isoformat())
        self.assertEqual(before["counts"]["both"],192)
        m = books["sector"][1]
        books["sector"][1] = m[:2]+m[3:]
        after = axis.coverage(books,self.end.isoformat())
        self.assertEqual(after["counts"]["missing"],[0,1,0])
        self.assertEqual(after["counts"]["five"],78)
        t,u = after["rows"][0]["slots"][:2]
        self.assertTrue(t["input_times"])
        self.assertFalse(t["outcome_times"])
        self.assertFalse(u["input_times"])
        self.assertTrue(u["outcome_times"])
        self.assertEqual(after["counts"]["both"],190)
        self.assertFalse(after["price_fields_decoded"])
        self.assertEqual(after["training_inputs"]+after["day_credit"],0)

    def test_half_day_uses_actual_close(self):
        at = datetime(2025,11,28,9,30,tzinfo=ET)
        check = axis.coverage({r:{1:(at,),5:(at,)} for r in axis.ROLES},self.end.isoformat())
        self.assertEqual(check["counts"]["expected"],102)
        self.assertIn("12:54:00",check["rows"][0]["slots"][-1]["slot"])
