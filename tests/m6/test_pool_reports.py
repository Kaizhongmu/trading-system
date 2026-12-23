"""Synthetic aggregates for the static renderer only. No price or issuer records."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import trading_system
from trading_system import daily_pool as pool, pool_reports as report, trading_clock
from trading_system.core import canonical, digest


def arithmetic_fixture():
    days = [d.isoformat() for d in trading_clock._OPEN if "2025-01-02" <= d.isoformat() <= "2026-08-27"]
    rows = []
    for i,d in enumerate(days):
        n = 0 if i < 23 else 4
        used = min(120,max(0,i-24))
        p = dict(n=used,active=used>=30,drift=.01,weights=dict(zip(pool.COMPONENTS,[.1,.2,.3,.4])))
        side = {}
        for j,key in enumerate(pool.SIDES):
            votes = 0 if key in ("matched","zero") else n
            side[key] = dict(log_sum=-n*(j+1+(i%3)/10),abs_sum=2*n,square_sum=4*n,
                             hits=votes//2,votes=votes)
        if not p["active"]:
            side["mix"] = dict(side["joint"])
        else:
            side["mix"]["log_sum"] -= (i%4)*n
        size = 4 if i >= 150 else 0
        cov = dict(n=size,h80=size//2,h90=size,w80=size*2.,w90=size*3.)
        native = dict(n=1,h80=1,h90=1,w80=1.,w90=2.) if size else dict(cov)
        rows.append(dict(day=d,n=n,side=side,bands=dict(mix=cov,joint=dict(cov),native=native),
                         params=p,through=days[i-2] if i>=2 else None,version=digest(canonical(p)),
                         trained=p["active"],internal="DO_NOT_RENDER"))
    return dict(pool.family(rows),schema="HIST-21",day_credit=0,orders=False,eligible=False),rows


class PoolReports(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.run_summary,cls.rows = arithmetic_fixture()

    def test_empty_month_and_fallback(self):
        january = self.rows[:20]
        self.assertIsNone(pool.aggregate(january))
        self.assertIn("本月尚未发出预测",report._stats(None))
        points = [pool.aggregate([r]) for r in self.rows[23:54]]
        table = report._details(self.rows[23:54],points,0)
        self.assertIn("沿用联合",table)
        self.assertNotIn("10.000%",table)
        self.assertTrue(all(x["differences"]["joint"]["mean"]==0 for x in points))
        self.assertIn("本期无可核配对值",report._plots(january,[None]*len(january)))

    def test_direction_coverage_weights_and_baselines(self):
        r = self.rows[250]
        stats = pool.aggregate([r])
        html = report._stats(stats)
        self.assertIn("50.0%",html)
        self.assertIn("2.000",html)
        self.assertIn("原有区间</td><td>1</td>",html)
        self.assertIn("滚动组合</td><td>4</td>",html)
        self.assertIn("同尺度零</td><td>-2.100000</td><td>-1.000000</td>",html)
        self.assertIn("同尺度 β</td><td>-3.100000</td><td>+0.000000</td>",html)
        self.assertIn("四路等权",html)
        details = report._details([r],[stats],196)
        for value in ("10.000%","40.000%","0.01000","<td>197</td>",r["through"]):
            self.assertIn(value,details)
        self.assertNotIn(r["version"],details)

    def test_invalid_clock_or_weight_does_not_reach_markup(self):
        for edit in (lambda r:r.update(through=self.rows[-2]["day"]),
                     lambda r:r.update(version="<script>"),lambda r:r.update(n=True),
                     lambda r:r["params"].update(drift=3),lambda r:r["params"]["weights"].update(drift=0.),
                     lambda r:r["bands"]["mix"].update(n=1),lambda r:r["side"]["mix"].update(votes=5)):
            rows = self.rows[:-1]+[deepcopy(self.rows[-1])]
            edit(rows[-1])
            with self.assertRaises(ValueError):
                report._scope(self.run_summary,rows)
        for change in (dict(orders=0),dict(day_credit=False),dict(holdout_access=True)):
            with self.assertRaises(ValueError):
                report._scope(dict(self.run_summary,**change),self.rows)

    def test_output_boundary_and_reverify(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source,out = root/"input",root/"output"
            source.mkdir(mode=0o700)
            out.mkdir(mode=0o700)
            pin = digest(b"synthetic")
            args = dict(source=source,summary_pin=pin,output=out)
            read = Mock(return_value=(self.run_summary,self.rows))
            with patch.object(trading_system,"daily_pool_replay",SimpleNamespace(read_results=read),create=True):
                for alt in (dict(output=source),dict(summary_pin=None),dict(verify=1)):
                    with self.assertRaises(ValueError):
                        report.render(**dict(args,**alt))
                read.assert_not_called()
                pins = report.render(**args)
                read.assert_called_once_with(source,pin)
                self.assertEqual(len(pins),21)
                self.assertEqual(pins,report.render(**args,verify=True))
                for name,sha in pins.items():
                    path = out/name
                    self.assertEqual(digest(path.read_bytes()),sha)
                    self.assertEqual(path.stat().st_mode & 0o777,0o600)
                    page = path.read_text()
                    for blocked in ("<script","https://","http://","DO_NOT_RENDER",str(root),"NaN"):
                        self.assertNotIn(blocked,page)
                index = (out/"index.html").read_text()
                for text in ("主检验 · 2026","登记 16 项","统一进行 BY 校正","2026-08.html","不发订单"):
                    self.assertIn(text,index)
                first = (out/"2025-01.html").read_text()
                self.assertIn("本月尚未发出预测",first)
                self.assertIn("2025-02.html",first)
                self.assertNotIn("BY q", first)
                last = out/"2026-08.html"
                self.assertNotIn("2026-09.html",last.read_text())
                with self.assertRaises(ValueError):
                    report.render(**args)
                last.write_bytes(b"changed")
                with self.assertRaises(ValueError):
                    report.render(**args,verify=True)
                self.assertEqual(last.read_bytes(),b"changed")
