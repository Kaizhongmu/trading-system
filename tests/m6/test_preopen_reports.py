"""Anonymous arithmetic fixtures only. The real reader verifies the history independently."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import trading_system
from trading_system import preopen_reports as report
from trading_system.core import digest


def point(loss,calibrated):
    side = {}
    for k in ("signal","zero","alpha","weak","strong"):
        side[k] = dict(log_sum=-4*(loss if k=="signal" else 3),abs_sum=4*loss,square_sum=4*loss**2,
                       hits=0,votes=0,h80=2,h90=3,w80=16,w90=24)
    n = 2 if calibrated else 0
    return dict(n=4,slope=.125,version=digest(str(loss).encode()),through="2000-12-28",side=side,
                aci=dict(n=n,h80=n//2,h90=n,w80=n*3,w90=n*5))


def fixture():
    a,b = point(1,False),point(3,True)
    rows = [dict(day=day,modes=dict(recent=x,delay=None)) for day,x in
            [("2001-01-02",None),("2001-01-03",a),("2001-02-01",b)]]
    metrics = {k:dict(log_score=-2. if k=="signal" else -3.,mae=2.,rmse=5**.5,hits=0,votes=0,
                      accuracy=None,h80=.5,h90=.75,w80=4.,w90=6.) for k in a["side"]}
    diff = {k:dict(mean=1.,t=None,q=None,nw5=None) for k in metrics if k!="signal"}
    result = dict(days=2,n=8,metrics=metrics,differences=diff)
    return dict(schema="HIST-26",results=dict(recent=result,delay=None),private="DO_NOT_RENDER"),rows


class PreopenReports(TestCase):
    def test_empty_first_day_no_votes_and_independent_denominators(self):
        doc,rows = fixture()
        actual = report._aggregate([r["modes"]["recent"] for r in rows])
        self.assertEqual(actual["metrics"],doc["results"]["recent"]["metrics"])
        self.assertEqual(actual["differences"]["zero"]["mean"],1.)
        self.assertIsNone(report._aggregate([None]))
        files = report._pages(doc,rows)
        home = files["index.html"].decode()
        for label in ("0/0 · —","T−82","50.0%","75.0%","共同斜率 · S22 ACI</td><td>2",
                      "100.0%","2001-02.html","+1.000000","无可评分样本"):
            self.assertIn(label,home)
        jan = files["2001-01.html"].decode()
        self.assertIn("2001-01-02</td><td>预热或缺口",jan)
        self.assertNotIn(rows[-1]["modes"]["recent"]["version"][:12],jan)
        self.assertIn("共同斜率 · S22 ACI</td><td>0",jan)
        self.assertNotIn("BY q",jan)
        self.assertIn("共同斜率 · 实际覆盖率",jan)

    def test_delay_is_separate_and_later_data_cannot_change_earlier_month(self):
        doc,rows = fixture()
        jan = report._pages(doc,rows)["2001-01.html"]
        rows[-1]["modes"]["delay"] = point(3,False)
        data = report._aggregate([rows[-1]["modes"]["delay"]])
        for d in data["differences"].values():
            d.update(t=None,nw5=None,q=None)
        doc["results"]["delay"] = data
        files = report._pages(doc,rows)
        self.assertEqual(jan,files["2001-01.html"])
        self.assertIn("T−82</td><td>1</td><td>4</td>",files["index.html"].decode())

    def test_aggregate_contract_and_separate_aci_check(self):
        from trading_system import preopen_metrics
        doc,rows = fixture()
        for row in rows:
            row["modes"]["delay"] = row["modes"]["recent"]
        doc.update(preopen_metrics.aggregate(rows))
        self.assertEqual(len(report._pages(doc,rows)),3)
        doc["results"]["delay"]["aci"]["n"] += 1
        with self.assertRaises(ValueError):
            report._pages(doc,rows)

    def test_votes_are_pooled_not_mean_of_daily_rates(self):
        a,b = point(1,False),point(3,True)
        a["side"]["signal"].update(hits=1,votes=1)
        b["side"]["signal"].update(hits=0,votes=3)
        self.assertEqual(report._aggregate([a,None,b])["metrics"]["signal"]["accuracy"],.25)

    def test_false_summary_or_bad_row(self):
        doc,rows = fixture()
        for mutate in (lambda d:d.update(schema="OTHER"),lambda d:d.update(eligible=True),
                       lambda d:d.update(day_credit=1),lambda d:d["results"].update(delay=d["results"]["recent"]),
                       lambda d:d["results"]["recent"].update(days=3),
                       lambda d:d["results"]["recent"]["metrics"]["zero"].update(mae=1.),
                       lambda d:d["results"]["recent"]["differences"]["zero"].update(mean=-1.)):
            copy = deepcopy(doc)
            mutate(copy)
            with self.assertRaises(ValueError):
                report._pages(copy,rows)
        for mutate in (lambda r:r.update(through="2001-02-01"),lambda r:r.update(version="<script>"),
                       lambda r:r["side"]["weak"].update(w80=14),lambda r:r["aci"].update(h90=3)):
            copy = deepcopy(rows)
            mutate(copy[-1]["modes"]["recent"])
            with self.assertRaises(ValueError):
                report._pages(doc,copy)

    def test_exclusive_local_output_and_exact_replay(self):
        read = Mock(return_value=fixture())
        with TemporaryDirectory() as folder, patch.object(trading_system,"preopen_replay",
                SimpleNamespace(read_results=read),create=True):
            root = Path(folder).resolve()
            source,out = root/"input",root/"out"
            source.mkdir(mode=0o700)
            out.mkdir(mode=0o700)
            args = dict(source=source,summary_pin=digest(b"arithmetic"),output=out)
            for bad in (dict(summary_pin=""),dict(output=source),dict(verify=1)):
                with self.assertRaises(ValueError):
                    report.render(**dict(args,**bad))
            read.assert_not_called()
            pins = report.render(**args)
            read.assert_called_once_with(source,args["summary_pin"])
            self.assertEqual(set(pins),{"index.html","2001-01.html","2001-02.html"})
            self.assertEqual(pins,report.render(**args,verify=True))
            for name,pin in pins.items():
                path = out/name
                self.assertEqual(digest(path.read_bytes()),pin)
                self.assertEqual(path.stat().st_mode & 0o777,0o600)
                for blocked in ("<script","https://","http://","NaN","DO_NOT_RENDER",str(root)):
                    self.assertNotIn(blocked,path.read_text())
            with self.assertRaises(ValueError):
                report.render(**args)
            (out/"index.html").write_bytes(b"changed")
            with self.assertRaises(ValueError):
                report.render(**args,verify=True)
            self.assertEqual((out/"index.html").read_bytes(),b"changed")
