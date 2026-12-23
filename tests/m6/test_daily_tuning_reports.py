"""Arithmetic summaries only. No source archive, private issuer data, or forecasts."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system import daily_tuning as trial, daily_tuning_reports as reports, trading_clock
from trading_system.core import canonical, decode, digest
from trading_system.shadow_exchange import store_new


def _close(r):
    r["receipt"] = digest(canonical({k:v for k,v in r.items() if k!="receipt"}))


def _row(i,dates):
    day = dates[i]
    n = 4 if i>=23 else 0
    version = digest(day.encode()) if n else None
    count = min(60,max(0,i-24))
    trained = count>=30
    params = dict(n=count,width=60,slope=.5 if trained else 1.,active=trained,
                  weights={"PRIVATE_MEMBER_"+str(j):1. for j in range(4)}) if n else None
    sides = {}
    for key in trial.ARMS:
        votes = 0 if key in ("zero","matched") else n
        shift = (i%3-1)/8 if trained and key in ("joint","scale","mean","short","long","fixed") else 0.
        sides[key] = dict(log_sum=-2.*n+shift,abs_sum=float(n),square_sum=float(n),
                          hits=votes//2,votes=votes)
    ready = 4 if i>=144 else 0
    bands = {k:dict(n=ready,h80=ready//2,h90=ready,w80=2.*ready,w90=3.*ready)
             for k in ("base","joint","native")}
    row = dict(day=day,n=n,version=version,trained=trained,params=params,side=sides,bands=bands,
               through=dates[i-2] if i>=2 else None,issue="1"*64,original="2"*64,feedback="3"*64,
               eligible=False,day_credit=0)
    _close(row)
    return row


def _fixture(root):
    grid = trading_clock.calendar_rows(date(2025,1,2),date(2026,8,27),available_at="2026-09-01T16:00:00Z")
    dates = [d["session_date"] for d in grid if d["open_at"]]
    rows = [_row(i,dates) for i in range(len(dates))]
    months = {}
    for key in sorted({day[:7] for day in dates}):
        part = [r for r in rows if r["day"][:7]==key]
        packet = dict(month=key,rows=part,head=part[-1]["receipt"],metrics=trial.summary(part,False))
        months[key] = store_new(root/(key+".month.json"),canonical(packet))
    result = dict(schema="HIST-17",origin="4"*64,state="5"*64,pin="6"*64,months=months,days=len(rows),
                  head=rows[-1]["receipt"],updates=sum(r["trained"] for r in rows),scored=sum(r["n"] for r in rows),
                  development=trial.summary(rows[:250]),later=trial.summary(rows[250:]),independent=False,
                  eligible=False,production_changed=False,orders=False,day_credit=0)
    return store_new(root/"summary.json",canonical(result))


class DailyTuningReports(TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name).resolve()
        cls.source = cls.root/"input"
        cls.source.mkdir(mode=0o700)
        cls.pin = _fixture(cls.source)

    def test_publish_verify_scope_and_privacy(self):
        pages = self.root/"pages"
        pages.mkdir(mode=0o700)
        args = dict(source=self.source,summary_pin=self.pin,output=pages)
        with self.assertRaisesRegex(ValueError,"REPORT_MISSING"):
            reports.render(**args,verify=True)
        self.assertFalse(list(pages.iterdir()))
        pins = reports.render(**args)
        self.assertEqual(len(pins),21)
        self.assertEqual(pins,reports.render(**args,verify=True))
        self.assertNotIn("2026-09.html",pins)
        index = (pages/"index.html").read_text()
        for label in ("2025　预热与开发","2026　已阅开发后段","原尺度零","同尺度零","原尺度 β",
                      "同尺度 β","仅调均值","仅调波动","主项","BY q","不计真实影子日"):
            self.assertIn(label,index)
        warm = (pages/"2025-01.html").read_text()
        self.assertIn("预热 · 未预测",warm)
        self.assertNotIn("<svg",warm)
        later = (pages/"2026-08.html").read_text()
        for label in ("<svg","更新日","调参生效","方向命中","ACI","2026-08-27","MAE"):
            self.assertIn(label,later)
        for name,pin in pins.items():
            data = (pages/name).read_bytes()
            self.assertEqual(digest(data),pin)
            for forbidden in (b"PRIVATE_MEMBER",b"<script",b"https://",b"http://",b"1"*64):
                self.assertNotIn(forbidden,data)
        (pages/"2026-08.html").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError,"INPUT_PIN"):
            reports.render(**args,verify=True)

    def test_bad_paths_and_wrong_pin(self):
        for output in (self.source,self.source/"nested"):
            if not output.exists():
                output.mkdir(mode=0o700)
            with self.assertRaisesRegex(ValueError,"DAILY_REPORT_PATH"):
                reports.render(source=self.source,summary_pin=self.pin,output=output)
        with self.assertRaisesRegex(ValueError,"INPUT_PIN"):
            reports._load(self.source,"0"*64)
        with self.assertRaisesRegex(ValueError,"DAILY_REPORT_PIN"):
            reports._load(self.source,None)

    def test_resealed_drift(self):
        def reject(code,*,top=None,month=None,row=None,rebuild=True):
            with TemporaryDirectory(dir=self.root) as tmp:
                folder = Path(tmp)
                summary = decode((self.source/"summary.json").read_bytes())
                for key in summary["months"]:
                    filename = key+".month.json"
                    raw = (self.source/filename).read_bytes()
                    if key=="2025-04":
                        packet = decode(raw)
                        if row:
                            r = packet["rows"][1]
                            row(r)
                            if rebuild:
                                _close(r)
                        if month:
                            month(packet)
                        raw = canonical(packet)
                    summary["months"][key] = store_new(folder/filename,raw)
                if top:
                    top(summary)
                pin = store_new(folder/"summary.json",canonical(summary))
                with self.assertRaisesRegex(ValueError,code):
                    reports._load(folder,pin)
        reject("DAILY_REPORT_PROTOCOL",top=lambda d:d.update(orders=True))
        reject("DAILY_REPORT_PROTOCOL",top=lambda d:d["months"].update({"../": "1"*64}))
        reject("DAILY_REPORT_HEAD",top=lambda d:d.update(head="0"*64))
        reject("DAILY_REPORT_DRIFT",top=lambda d:d["later"].update(n=1))
        reject("DAILY_REPORT_DRIFT",top=lambda d:d.update(updates=0))
        reject("DAILY_REPORT_DRIFT",month=lambda d:d["metrics"].update(graded=0))
        reject("DAILY_REPORT_MONTH_HEAD",month=lambda d:d.update(head="0"*64))
        reject("DAILY_REPORT_MONTH",month=lambda d:d["rows"].pop(0))
        reject("DAILY_REPORT_MONTH",row=lambda r:r.update(day="2026-08-28"))
        reject("DAILY_REPORT_CLOSE",row=lambda r:r.update(issue="0"*64),rebuild=False)
        reject("DAILY_REPORT_SCOPE",row=lambda r:r.update(through=r["day"]))
        reject("DAILY_REPORT_SCOPE",row=lambda r:r.update(eligible=True))
        reject("DAILY_REPORT_PARAMS",row=lambda r:r["params"].update(n=500))
        reject("DAILY_REPORT_SCORE",row=lambda r:r["side"]["joint"].update(hits=5))
        reject("DAILY_REPORT_BAND",row=lambda r:r["bands"]["base"].update(h80=2))
        reject("DAILY_REPORT_PIN",row=lambda r:r.update(version="<script>"))
