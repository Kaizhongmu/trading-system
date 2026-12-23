"""Arithmetic fixtures only. Full exchange calendar validation belongs upstream."""
from datetime import date, datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from trading_system import early_reports as pages, midquote_fit, scheduled_risk as risk, slot_scale as scale
from trading_system.core import ET, canonical, decode, digest
from trading_system.shadow_exchange import store_new


def _fixture(day, meeting):
    t = datetime.combine(date.fromisoformat(day),time(13,56),ET)
    base = dict(step=3192,slot_end=t.isoformat(),horizon_end=(t+timedelta(minutes=6)).isoformat(),
                route="PAIRED")
    v = dict(base,bucket=9,model=[1.,2.],old=[1.,2.],zero=[0.,3.],matched_zero=[0.,2.],
             bands=dict(absolute=None,scaled_at_issue=None))
    labels = {k:dict(actual_bps=2.,**midquote_fit._side(2.,v[s]))
              for k,s in (("without","old"),("zero","zero"))}
    score = scale._grade(v,labels)
    tick = dict(base,lead=4,kind="statement",mu=1.,sigma=dict(control=2.,candidate=3. if meeting else 2.),
                bands=dict(control=None,candidate=None))
    grades,_ = risk.close([tick],[score],meeting,False)
    return [v],[tick],grades,scale.daily([score])


def _populate(root):
    previous = "a"*64
    top = dict(schema="HIST-12",origin=previous,months={},eligible=False,orders=False,point_in_time=False,
               independent_test=False,day_credit=0,promotions=0)
    days = []
    for i,key in enumerate(pages._MONTHS):
        d = date.fromisoformat(key+"-10")
        day = (d+timedelta(days=7-d.weekday() if d.weekday()>=5 else 0)).isoformat()
        meeting = i==22
        issued,selected,grades,stats = _fixture(day,meeting) if i>=22 else ([],[],[],None)
        ticket = dict(day=day,previous=previous,issued=issued,risk=selected)
        pin = store_new(root/(day+".forecast.json"),canonical(ticket))
        model = "b"*64 if issued else None
        row = dict(day=day,previous=previous,forecast=pin,model=model,version=model,refit=i==22,
                   model_through=days[-2] if model else None,through=days[-2] if i>=2 else None,
                   scale_version=None,active=False,clean=False,source_gap="SOURCE_TRUNCATED",
                   reason="SHORT_OR_INCOMPLETE" if issued else "NO_PRICE_FIT",daily=stats,role=pages._ROLES[key[:4]],
                   issued=len(issued),routes={"PAIRED":1} if issued else {},missing=0,updates=0,cycles=1,
                   paired=len(issued),meeting=meeting,grades=grades,news_checks=1,risk_issued=len(selected),
                   risk_feedback=0,risk_applied=0,eligible=False,day_credit=0)
        previous = store_new(root/(day+".review.json"),canonical(dict(summary=row)))
        row["receipt"] = previous
        month = dict(month=key,rows=[row],head=previous,scale=scale.summary([row]),
                     risk={k:risk.aggregate([row],k) for k in risk.GROUPS})
        top["months"][key] = store_new(root/(key+".month.json"),canonical(month))
        days.append(day)
    top["head"] = previous
    top["state"] = store_new(root/"final.json",canonical(dict(as_of=days[-1],head=previous,
                                                             eligible=False,day_credit=0)))
    return store_new(root/"summary.json",canonical(top))


class EarlyReports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name).resolve()
        cls.source = cls.root/"input"
        cls.source.mkdir(mode=0o700)
        cls.pin = _populate(cls.source)

    def test_verify(self):
        out = self.root/"pages"
        out.mkdir(mode=0o700)
        options = dict(source=self.source,output=out,summary_pin=self.pin)
        with self.assertRaises(ValueError):
            pages.render(**options,verify=True)
        pins = pages.render(**options)
        self.assertEqual(len(pins),25)
        self.assertEqual(pins,pages.render(**options,verify=True))
        self.assertIn("预热与走步反馈",(out/"2023-01.html").read_text())
        content = (out/"2024-11.html").read_text()
        for word in ("后续压力复算","严格提前","同尺度零","<svg","bbbbbbbbbb","Agent 1"):
            self.assertIn(word,content)
        self.assertNotIn("<script",content)
        (out/"index.html").write_bytes(b"broken")
        with self.assertRaises(ValueError):
            pages.render(**options,verify=True)

    def test_pinned(self):
        with self.assertRaises(ValueError):
            pages._load(self.source,"0"*64)

    def test_repinned_month(self):
        root = self.root/"modified"
        root.mkdir(mode=0o700)
        month = "2023-01.month.json"
        for path in self.source.glob("2023-01-*.json"):
            store_new(root/path.name,path.read_bytes())
        top = decode((self.source/"summary.json").read_bytes())
        for k,v in (("head","0"*64),("scale",{}),("risk",{}),("day","2023-02-10"),("previous","1"*64)):
            data = decode((self.source/month).read_bytes())
            (data if k in data else data["rows"][0])[k] = v
            raw = canonical(data)
            (root/month).write_bytes(raw)
            (root/month).chmod(0o600)
            top["months"]["2023-01"] = digest(raw)
            raw = canonical(top)
            (root/"summary.json").write_bytes(raw)
            (root/"summary.json").chmod(0o600)
            with self.subTest(k=k), self.assertRaises(ValueError):
                pages._load(root,digest(raw))

    def test_bad_score_and_denominator(self):
        issued,selected,grades,stats = _fixture("2024-11-11",True)
        row = dict(grades=grades,risk_issued=1,risk_feedback=0,issued=1,missing=0,meeting=True,clean=False)
        grades[0]["delta"] += 1
        with self.assertRaises(ValueError):
            pages._scheduled(row,issued,selected)
        stats["sides"]["model"]["votes"] = 2
        with self.assertRaises(ValueError):
            pages._daily(stats,1)

    def test_calibration_clock(self):
        issued,selected,grades,_ = _fixture("2024-11-11",True)
        row = dict(grades=grades,risk_issued=1,risk_feedback=0,issued=1,missing=0,meeting=True,clean=False)
        bands = {"80":[-1.,3.],"90":[-2.,4.]}
        self.assertTrue(pages._band(bands))
        selected[0]["bands"]["candidate"] = bands
        with self.assertRaisesRegex(ValueError,"EARLY_INTERVAL_CLOCK"):
            pages._scheduled(row,issued,selected)
        bands["80"][1] = 5.
        with self.assertRaisesRegex(ValueError,"EARLY_INTERVAL_ORDER"):
            pages._band(bands)
