"""Small arithmetic display fixtures only. Not run records or historical observations."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system import center_replay as replay, center_reports as view, center_study as model
from trading_system.core import canonical, digest


def fixture(day,shift=None,interval=False):
    enabled = shift is not None
    params = dict(alpha=0.,beta=.1,drift=0.,local=[0.]*12) if enabled else None
    grids = {k:model._blank() for k in ("all","six")}
    if enabled:
        points = dict(old=1.,zero=0.,slope=.1,drift=0.,center=.1,clock=.1+shift)
        bands = {k:{"80":[-.5,.5],"90":[-2.,2.]} if interval else None for k in model.BANDS}
        for i,value in enumerate((1.,0.)):
            model._score(grids["all"],value,1.,points,bands)
            if i==0:
                model._score(grids["six"],value,1.,points,bands)
    return dict(day=day,cap=None,issued=3 if enabled else 0,missing=[3] if enabled else [],
                active=enabled,changed=False,full=False,matured=False,n=60 if enabled else 0,
                params=params,version=digest(canonical(params)) if params else None,grids=grids,
                alarms={k:False for k in view._ALERTS},reason="SOURCE_TRUNCATED" if enabled else "BASE_WARMUP",
                **replay.LIMITS)


def packet(rows):
    return dict(schema="HIST-24",primary=model.METHOD["primary"],promotions=0,eliminations=0,
                months={r["day"][:7]:None for r in rows},results=model.summary(rows),
                tests=model.review(rows),**replay.LIMITS),rows


class CenterReports(TestCase):
    def test_empty_and_paired(self):
        rows = [fixture("2001-01-01"),fixture("2001-02-01",.1,True)]
        pages = view._pages(*packet(rows))
        index = pages["index.html"].decode()
        self.assertIn("全开发期主项",index)
        self.assertIn("登记 32 项",index)
        self.assertIn("启用前积累 1 个交易日",index)
        self.assertIn("首次启用日为 2001-02-01",index)
        self.assertIn("HAC t",index)
        self.assertIn("暂无配对结果",pages["2001-01.html"].decode())
        month = pages["2001-02.html"].decode()
        self.assertIn("两分钟</td><td>主方案</td><td>1</td><td>2</td>",month)
        self.assertIn("六分钟</td><td>主方案</td><td>1</td><td>1</td>",month)
        self.assertIn("2</td><td>50.0%</td><td>100.0%</td><td>1.000</td><td>4.000",month)
        self.assertIn("截尾",month)
        self.assertIn("逐日时段偏移",month)
        self.assertNotIn("<script",month)
        self.assertNotIn("HAC t",month)

    def test_tail_and_alarms(self):
        first = fixture("2001-01-01",0.)
        first["alarms"]["clock_center"] = True
        def run(shift):
            return view._pages(*packet([first,fixture("2001-02-01",shift)]))
        a,b = run(.1),run(-.1)
        self.assertEqual(a["2001-01.html"],b["2001-01.html"])
        self.assertNotEqual(a["2001-02.html"],b["2001-02.html"])
        self.assertIn("0 / 0 / 1",a["index.html"].decode())

    def test_guards(self):
        doc,rows = packet([fixture("2001-01-01")])
        for key,value in (("day_credit",False),("production",0),("independent",True),("orders",True)):
            with self.assertRaisesRegex(ValueError,"CENTER_REPORT_LIMITS"):
                view._pages(doc,[dict(rows[0],**{key:value})])
        with self.assertRaisesRegex(ValueError,"CENTER_REPORT_SCOPE"):
            view._pages(dict(doc,promotions=False),rows)

    def test_seal(self):
        data = packet([fixture("2001-01-01"),fixture("2001-02-01",.1)])
        with TemporaryDirectory() as tmp, patch.object(replay,"read_results",return_value=data) as reader:
            root = Path(tmp).resolve()
            source,output = root/"source",root/"output"
            source.mkdir(mode=0o700)
            output.mkdir(mode=0o700)
            args = dict(source=source,summary_pin="a"*64,state_pin="b"*64,output=output)
            pins = view.render(**args)
            reader.assert_called_once_with(source,args["summary_pin"],state_pin=args["state_pin"])
            self.assertEqual(sorted(pins),["2001-01.html","2001-02.html","index.html"])
            self.assertEqual(view.render(**args,verify=True),pins)
            with self.assertRaisesRegex(ValueError,"CENTER_REPORT_PATH"):
                view.render(**args)
            (output/"index.html").write_bytes(b"altered")
            with self.assertRaises(ValueError):
                view.render(**args,verify=True)

    def test_resealed_summary_cannot_supply_its_own_state(self):
        from trading_system.shadow_exchange import store_new
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            pin = store_new(root/"summary.json",canonical({"state":"1"*64}))
            with self.assertRaisesRegex(ValueError,"CENTER_STATE_WITNESS"):
                replay.read_results(root,pin,state_pin="2"*64)
