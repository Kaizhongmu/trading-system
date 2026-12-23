"""Math-only local roundtrip for a public calendar. No private sources or live operation."""
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system import schedule_reports as pages
from trading_system.core import ET,canonical,decode,digest,instant
from trading_system.shadow_exchange import store_new

risk = pages.risk
PIN = "a"*64


def build(root):
    calendar = pages.trading_clock.calendar_rows(date(2025,1,2),date(2026,8,27),
                                                 available_at="2026-12-01T00:00:00Z")
    sessions = [s for s in calendar if s["open_at"]]
    def save(name,x):
        raw = canonical(x)
        store_new(root/name,raw)
        return digest(raw)
    before = save("bindings.json",dict(schema="HIST-11",protocol=PIN,schedule=PIN))
    rows,pending,streams,segments = [],{},{k:{} for k in risk.SIDES},{}
    for i,s in enumerate(sessions):
        day = s["session_date"]
        applied = risk.roll(i,sessions,pending,streams,pages._SETTINGS)
        short = s["session_type"]=="early_close"
        meeting = not short and i%45==3
        clean = not short and i%37!=0
        points = []
        if i>64 and not short:
            for step,tick in risk.scheduled_slots(s).items():
                band = risk._interval(streams,"control",step,0.,1.,pages._SETTINGS)
                points.append(dict(tick,model=[0.,1.],route="PAIRED",bands=dict(scaled_at_issue=band),
                                   horizon_end=(instant(tick["slot_end"])+timedelta(minutes=6)).astimezone(ET).isoformat()))
        issued = risk.freeze(s,points,meeting,streams,pages._SETTINGS)
        through = rows[-2]["day"] if i>=2 else None
        pin = save(day+".forecast.json",dict(day=day,previous=before,source=PIN,meeting=meeting,
                   through=through,issued=issued,calibration=digest(canonical(pages.depth_pair.serial(streams)))))
        labels = []
        for r in issued if clean else issued[:-1]:
            y = (i%7)-3.
            ctrl = risk._metrics(y,0.,1.,r["bands"]["control"])
            labels.append(dict(step=r["step"],actual=y,sides=dict(model=dict(log_score=ctrl["score"])),
                               hit=dict(scaled_at_issue=ctrl["hits"])))
        grades,feedback = risk.close(issued,labels,meeting,clean)
        pending[day] = feedback
        row = dict(day=day,meeting=meeting,forecast=pin,source=PIN,model=PIN if points else None,
                   scale_version=PIN if points else None,through=through,clean=clean,
                   source_gap="SHORT_SESSION_EXCLUDED" if short else None if clean else "SOURCE_TRUNCATED",
                   source_reason="EXCLUDED_SHORT_DAY" if short else None if points else "NO_PRICE_FIT",
                   expected=0 if short else 6,issued=len(issued),missing=len(issued)-len(grades),
                   grades=grades,generated=len(feedback),applied=applied,eligible=False,day_credit=0)
        before = save(day+".review.json",dict(summary=row,feedback=feedback))
        entry = dict(row,receipt=before)
        rows.append(entry)
        segments.setdefault(day[:7],[]).append(entry)
    months = {m:save(m+".month.json",dict(month=m,rows=days,head=days[-1]["receipt"],
                                           metrics=pages.schedule_replay.metrics(days))) for m,days in segments.items()}
    state = save("final.json",dict(as_of=day,through=through,head=before,pending=pending,
                  streams=pages.depth_pair.serial(streams),source=PIN,eligible=False))
    return save("summary.json",dict(schema="HIST-11",protocol=PIN,source=PIN,head=before,months=months,
                totals=pages.schedule_replay.metrics(rows),inference=risk.inference(rows),state=state,
                eligible=False,orders=False,live_days=0,day_credit=0,promotions=0,released=False,
                point_in_time=False,independent_test=False))


class Reports(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.src,self.out = base/"input",base/"pages"
        self.src.mkdir(mode=0o700)
        self.out.mkdir(mode=0o700)
        self.pin = build(self.src)

    def test_pages(self):
        with self.assertRaises(ValueError):
            pages.publish(self.src,PIN,self.out)
        pins = pages.publish(self.src,self.pin,self.out)
        self.assertEqual(len(pins),21)
        self.assertEqual(pins,pages.publish(self.src,self.pin,self.out,verify=True))
        overview = (self.out/"index.html").read_text()
        self.assertIn("未满 10 日",overview)
        self.assertIn("去掉该日后",overview)
        self.assertNotIn(PIN,overview)
        self.assertNotIn("<script",overview)
        self.assertIn("价格预热",(self.out/"2025-01.html").read_text())
        (self.out/"index.html").write_bytes(b"tampered")
        with self.assertRaises(ValueError):
            pages.publish(self.src,self.pin,self.out,verify=True)

    def test_repin_cannot_mask_drifts(self):
        summary = decode((self.src/"summary.json").read_bytes())
        name = "2025-05"
        path = self.src/(name+".month.json")
        old = path.read_bytes()
        def repin():
            (self.src/"summary.json").write_bytes(canonical(summary))
            return digest(canonical(summary))
        for kind in ("day","order","grade","count","head","monthly"):
            month = decode(old)
            row = next(r for r in month["rows"] if r["issued"])
            if kind=="day":
                row["day"]="2025-05-00"
            elif kind=="order":
                row["grades"].reverse()
            elif kind=="grade":
                row["grades"][0]["sides"]["candidate"]["score"]+=1
            elif kind=="count":
                row["missing"]+=1
            elif kind=="head":
                month["head"]=PIN
            else:
                month["metrics"]["days"]+=1
            path.write_bytes(canonical(month))
            summary["months"][name] = digest(canonical(month))
            with self.assertRaises(ValueError):
                pages.publish(self.src,repin(),self.out)
        path.write_bytes(old)
        summary["months"][name] = digest(old)
        endpoint = self.src/"final.json"
        state = decode(endpoint.read_bytes())
        state["streams"] = {}
        endpoint.write_bytes(canonical(state))
        summary["state"]=digest(canonical(state))
        with self.assertRaises(ValueError):
            pages.publish(self.src,repin(),self.out)
        self.assertFalse(list(self.out.iterdir()))
