"""Presentation-only arithmetic fixtures. No market, policy or performance evidence."""
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system import policy_reports as report, policy_windows as w


def row(day,status="scheduled",*,active=False,leads=(4,2,0),missing=(),calibrated=False):
    grades = []
    for lead in leads:
        logs = dict.fromkeys(w.UNIVERSE,-3.)
        if status=="scheduled":
            logs.update(fixed=-2.,adaptive=-1. if active else -2.)
        levels = {"80":False,"90":True}
        widths = {"80":1.,"90":2.}
        sides = {k:dict(score=logs[k],covered=levels,width=widths,
                        hits=levels if calibrated else None,span=widths if calibrated else None)
                 for k in w.TRACK}
        grades.append(dict(lead=lead,log=logs,sides=sides,err=1.,hit=None,y=0.))
    return dict(day=day,status=status,reason="NO_ARCHIVE" if not leads and not missing else None,
                issued=len(grades)+len(missing),missing=list(missing),grades=grades,
                scale=2. if active else 1.5,n=15 if active else 0,active=active,
                alarm=False,matured=False,changed=False)


def fixture(rows):
    return dict(schema="HIST-22",months={r["day"][:7]:None for r in rows},
                results=w.summary(rows),tests=w.inference(rows),primary="fixed_vs_control",
                independent=False,promotions=0,eliminations=0,**report.policy_replay.LIMITS),rows


class PolicyPages(TestCase):
    def test_grouping_and_gate(self):
        rows = [row("2001-01-02"),row("2001-01-03","ordinary",active=True),
                row("2001-01-04","quarantine"),row("2001-01-05",active=True,leads=()),
                row("2001-01-08",active=True,leads=(4,),missing=(2,),calibrated=True)]
        doc,_ = fixture(rows)
        pages = report._pages(doc,rows)
        overview = pages["index.html"].decode()
        self.assertIn("1 / 60 个预定日",overview)
        self.assertIn("还差 59 日",overview)
        self.assertIn("登记 12 项",overview)
        self.assertIn("学习 − 原风险</td><td>2</td>",overview)
        self.assertIn("只看整点 · 固定 − 原风险</td><td>1</td>",overview)
        month = pages["2001-01.html"].decode()
        self.assertEqual(month.count("2001-01-04"),1)
        self.assertIn("缺档",month)
        self.assertIn("同钟普通日 · 逐日核分",month)
        self.assertIn("0.0% / 100.0%</td><td>1</td><td>0.0% / 100.0%",month)
        self.assertNotIn("<script",month)
        doc["tests"]["reports"]["adaptive_active"]["paired_sessions"] = 2
        with self.assertRaisesRegex(ValueError,"POLICY_REPORT_PAIRED"):
            report._pages(doc,rows)

    def test_gate_never_substitutes_fallback_or_counts_grids_as_days(self):
        def gate(active):
            rows = [row((date(2001,1,1)+timedelta(days=i)).isoformat(),active=i>=60-active)
                    for i in range(60)]
            doc,_ = fixture(rows)
            return report._tests(doc["results"],doc["tests"])
        self.assertIn("还差 1 日",gate(59))
        self.assertIn("只达到样本数量要求",gate(60))

    def test_prefix_empty_and_flags(self):
        rows = [row("2001-01-02",leads=())]
        doc,rows = fixture(rows)
        empty = report._pages(doc,rows)
        self.assertIn("0 / 60",empty["index.html"].decode())
        self.assertIn("无配对",empty["2001-01.html"].decode())
        pages = report._pages(*fixture(rows+[row("2001-02-01")]))
        changed = report._pages(*fixture(rows+[row("2001-02-01",active=True)]))
        self.assertEqual(changed["2001-01.html"],pages["2001-01.html"])
        self.assertNotEqual(changed["2001-02.html"],pages["2001-02.html"])
        for k,v in (("production",0),("day_credit",False),("eligible",True)):
            with self.assertRaisesRegex(ValueError,"POLICY_REPORT_SCOPE"):
                report._pages(dict(doc,**{k:v}),rows)

    def test_sealed_pages(self):
        data = fixture([row("2001-01-02"),row("2001-02-01","ordinary")])
        with TemporaryDirectory() as tmp, patch.object(report.policy_replay,"read_results",return_value=data) as read:
            source,output = [Path(tmp).resolve()/k for k in ("source","output")]
            source.mkdir(mode=0o700)
            output.mkdir(mode=0o700)
            args = dict(source=source,summary_pin="a"*64,output=output)
            pins = report.render(**args)
            read.assert_called_once_with(source,args["summary_pin"])
            self.assertEqual(sorted(pins),["2001-01.html","2001-02.html","index.html"])
            self.assertEqual(report.render(**args,verify=True),pins)
            with self.assertRaisesRegex(ValueError,"POLICY_REPORT_PATH"):
                report.render(**args)
            (output/"2001-02.html").write_bytes(b"changed")
            with self.assertRaises(ValueError):
                report.render(**args,verify=True)
