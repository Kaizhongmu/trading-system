"""Arithmetic and private file boundaries only. Fixtures are not historical evidence."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system import late_factor as common, late_replay, replay_candidate
from trading_system import risk_bands as bands, risk_reports as report, system_replay
from trading_system.core import canonical, decode, digest
from trading_system.shadow_exchange import store_new

DAYS = ["2001-01-29","2001-01-30","2001-01-31","2001-02-01"]
SHORT = {DAYS[1]}


def empty_case(root, edit=None):
    def save(key,data):
        return store_new(root/(key+".json"),canonical(data))

    pin = digest(b"unit tests")
    origin = head = save("origin",dict(pin=pin,empty=True,learning=bands.idea(),day_credit=0))
    months, part, history, queue, series = {}, [], [], {}, []
    for i,d in enumerate(DAYS):
        if i >= 2:
            queue.pop(DAYS[i-2])
            history.append(dict(day=DAYS[i-2],pair=None))
        model = bands.fit(history)
        cutoff = DAYS[i-2] if i >= 2 else None
        gap = "SHORT_SESSION_EXCLUDED" if d in SHORT else "NO_ARCHIVE" if i==2 else None
        intake = save(d+".intake",dict(day=d,previous=head,events="NO_REVIEWED_NEWS",prior=False,day_credit=0))
        issue = dict(day=d,previous=head,intake=intake,model=model,forecasts=[],orders=False,eligible=False,
                     cutoff=cutoff,day_credit=0,version=None,x=None)
        if i == 2 and edit:
            edit(issue)
        ip = save(d+".issue",issue)
        review = replay_candidate.nightly({},bands.NAME,bands.idea(),head)
        queue[d] = dict(day=d,pair=None,labels={})
        op = save(d+".outcome",dict(day=d,issue=ip,actual=[],missing=[],feedback=queue[d],review=review))
        row = dict(day=d,issue=ip,outcome=op,regular=d not in SHORT,cutoff=cutoff,version=None,
                   refit=False,change=False,slope=None,base_refit=False,base_issued=0,base_n=0,issued=0,
                   missing=0,market_gap=gap,reason=gap or "BASE_WARMUP",applied=0,matured_pair=False,
                   train_days=0,pending=0,cycles=0,checkpoints=0,alert=False,eligible=False,day_credit=0,
                   groups=[0,0,0],multipliers=None,exposure=model["exposure"],
                   all=common.total([]),six=common.total([]))
        head = save(d+".close",row)
        part.append(dict(row,receipt=head))
        series.append(part[-1])
        if i in (2,3):
            m = d[:7]
            months[m] = save(m+".month",dict(month=m,rows=part,head=head,
                              summary=late_replay._aggregate(part,bands.SLOTS)))
            part = []
    scope = dict(eligible=False,orders=False,requires_verified_history=True,day_credit=0)
    state = save("state",dict(pin=pin,head=head,as_of=DAYS[-1],through=DAYS[-3],base=scope,production=False,
                              history=history,queue=queue,fitted=model,**scope))
    years = {str(y):late_replay._aggregate([],bands.SLOTS) for y in bands.METHOD["sequence"]}
    return save("summary",dict(schema="HIST-20",pin=pin,origin=origin,state=state,head=head,months=months,
                years=years,all=late_replay._aggregate(series,bands.SLOTS),tests=bands.tests(series),
                labels=system_replay.cold_status([]),nightly=review,independent=False,production_changed=False,
                day_credit=0,orders=False,eligible=False))


def slot_case(n):
    day = DAYS[-1]
    session = dict(session_type="regular",previous_session=DAYS[-2],open_at=day+"T09:30:00-05:00",
                   close_at=day+"T16:00:00-05:00")
    model = dict(active=True,n=30,through=DAYS[-3],multipliers=[.8,1.,1.4],rule=bands.idea())
    model["version"] = digest(canonical(model))
    points, values = [], {}
    for i,k in enumerate(bands.SLOTS[:n]):
        sigma = [.7,1.,1.4][i%3]
        points.append(dict(step=k,route="WITHOUT_ONLY",sides=dict(current=[1.,1.],joint=[.5,sigma],
                           matched=[0.,sigma],zero=[0.,2.])))
        values[str(k)] = {a:dict(actual_bps=float(i%4)) for a in ("without","zero")}
    clean = n == 177
    missing = [] if clean else list(bands.SLOTS[n-3:n])
    for m in missing:
        values.pop(str(m))
    issued = bands.freeze(session,points,model,None,{a:{} for a in bands.BANDS},
                          {"S22":{"window_sessions":120}})
    actual,absent,feedback = bands.settle(day,issued,points,None,
        dict(day=day,base=values,scores={},clean=clean,missing=missing),model=model)
    row = dict(day=day,regular=True,issued=n,missing=len(absent),base_n=len(actual),
               market_gap=None if clean else "SHORT_TAPE",multipliers=model["multipliers"],
               groups=[sum(v["group"]==j for v in issued) for j in range(3)],all=common.total(actual),
               six=common.total(actual[::3]))
    return row,issued,dict(actual=actual,missing=absent,feedback=feedback)


class RiskReports(TestCase):
    def test_public_clock(self):
        days,short = report._calendar()
        self.assertEqual((len(days),len(short),len({d[:7] for d in days})),(2426,20,116))
        self.assertEqual(days[-1],"2026-08-27")
        self.assertNotIn("2018-12-05",days)
        self.assertIn("2025-07-03",short)

    def test_graded_and_partial_days(self):
        for n in (177,8):
            row,issue,outcome = slot_case(n)
            self.assertEqual(report._check_slots(row,issue,outcome),outcome["feedback"])
            charts = report._curves([row],[common.summary([row])])
            self.assertIn("三组波动率倍率",charts)
            self.assertIn("低组",charts)
            self.assertIn("本期无可核配对值",charts)
            self.assertEqual(row["all"]["n"],177 if n == 177 else 5)
            self.assertEqual(outcome["feedback"]["pair"] is None,n != 177)
            self.assertEqual(row["all"]["sides"]["with"]["absolute"],
                             row["all"]["sides"]["without"]["absolute"])
            for edit in (lambda a,b,c: a.update(groups=[0,0,0]),
                         lambda a,b,c: a["all"]["sides"]["with"].update(hits=99),
                         lambda a,b,c: b[0].update(group=True),
                         lambda a,b,c: b[0].update(step=408),
                         lambda a,b,c: b[0].update(end=DAYS[-1]+"T10:09:00-05:00"),
                         lambda a,b,c: b[0]["sides"].update(without=[.1,1.]),
                         lambda a,b,c: c["actual"][0].update(y=9.),
                         lambda a,b,c: c["feedback"].update(pair=[[1,0,0],[1,0,0]])):
                bad = deepcopy((row,issue,outcome))
                edit(*bad)
                with self.assertRaises(ValueError):
                    report._check_slots(*bad)

    def test_separate_interval_denominators_and_equal_day_weight(self):
        r, issued, outcome = slot_case(8)
        for name in bands.BANDS:
            issued[0]["bands"][name] = {"80":[.25,.75],"90":[-.5,1.5]}
        marks,missing,update = common._grade(r["day"],issued,
            {str(a["step"]):a["y"] for a in outcome["actual"]},set(outcome["missing"]),None)
        outcome.update(actual=marks,missing=missing,feedback=update)
        r.update(all=common.total(marks),six=common.total(marks[::3]))
        report._check_slots(r,issued,outcome)
        other = slot_case(177)[0]
        daily = [common.summary([day]) for day in (r,other)]
        stats = common.summary([r,other])
        side = stats["sides"]["with"]
        self.assertEqual((stats["scored"],side["intervals"],side["aci80"],side["aci90"]),(182,1,0.,1.))
        self.assertAlmostEqual(side["log"],sum(v["sides"]["with"]["log"] for v in daily)/2)
        self.assertAlmostEqual(side["mae"],sum(v["all"]["sides"]["with"]["absolute"] for v in (r,other))/182)
        self.assertIn("100.0%",report._stats(dict(all=stats,six=common.summary([r,other],"six"))))

    @patch.object(report,"_calendar",return_value=(DAYS,SHORT))
    def test_reanchored_month_not_believed(self,_):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            empty_case(root)
            path = root/"2001-01.month.json"
            packet = decode(path.read_bytes())
            packet["summary"]["day_credit"] = False
            path.write_bytes(canonical(packet))
            run = decode((root/"summary.json").read_bytes())
            run["months"]["2001-01"] = digest(canonical(packet))
            (root/"summary.json").write_bytes(canonical(run))
            with self.assertRaisesRegex(ValueError,"LATE_MONTH_SCORE"):
                report._load(root,digest(canonical(run)))

    @patch.object(report,"_calendar",return_value=(DAYS,SHORT))
    def test_offline_seal_and_empty_month(self,_):
        with TemporaryDirectory() as tmp:
            src,dest = [Path(tmp).resolve()/p for p in ("in","out")]
            src.mkdir(mode=0o700)
            dest.mkdir(mode=0o700)
            args = dict(source=src,output=dest,summary_pin=empty_case(src))
            with self.assertRaises(ValueError):
                report.render(**args,verify=True)
            self.assertFalse(list(dest.iterdir()))
            with self.assertRaises(ValueError):
                report.render(**dict(args,summary_pin="a"*64))
            pins = report.render(**args)
            self.assertEqual(set(pins),{"index.html","2001-01.html","2001-02.html"})
            self.assertEqual(report.render(**args,verify=True),pins)
            index = (dest/"index.html").read_text()
            self.assertIn("登记 60 项",index)
            self.assertIn("0 项可检验",index)
            self.assertIn("不可检验",index)
            first = (dest/"2001-01.html").read_text()
            for text in ("早收","底模预热","缺档","2001-02.html","正式影子计日为 0"):
                self.assertIn(text,first)
            for text in ("<script","http://","https://",str(src),"NaN"):
                self.assertNotIn(text,first)
            path = dest/"index.html"
            path.write_bytes(b"corrupt")
            with self.assertRaises(ValueError):
                report.render(**args,verify=True)
            self.assertEqual(path.read_bytes(),b"corrupt")

    @patch.object(report,"_calendar",return_value=(DAYS,SHORT))
    def test_rebound_bad_day_and_clock(self,_):
        for edit in (lambda r:r.update(orders=0),lambda r:r.update(day_credit=False),
                     lambda r:r.update(previous="9"*64),lambda r:r.update(cutoff=DAYS[1]),
                     lambda r:r["model"].update(multipliers=[1.,1.,1.])):
            with TemporaryDirectory() as tmp:
                src = Path(tmp).resolve()
                with self.assertRaises(ValueError):
                    report._load(src,empty_case(src,edit))

    @patch.object(report,"_calendar",return_value=(DAYS,SHORT))
    def test_wrong_totals_and_production_types(self,_):
        with TemporaryDirectory() as tmp:
            src = Path(tmp).resolve()
            empty_case(src)
            path = src/"summary.json"
            valid = decode(path.read_bytes())
            for edit in (lambda r:r["all"].update(issued=1),lambda r:r.update(eligible=0),
                         lambda r:r.update(day_credit=False),lambda r:r.update(head="a"*64),
                         lambda r:r["tests"]["family"].update(test_count=2)):
                bad = deepcopy(valid)
                edit(bad)
                path.write_bytes(canonical(bad))
                with self.assertRaises(ValueError):
                    report._load(src,digest(canonical(bad)))
