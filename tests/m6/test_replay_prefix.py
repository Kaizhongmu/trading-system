"""Access control for a prefix. Only the calendar and opaque date fingerprints are needed."""
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system import daily_tuning as dt, replay_clock, replay_prefix as rp, run_policy
from trading_system.core import canonical, digest
from trading_system.shadow_exchange import private_dir, private_read, store_new


AVAILABLE = "2026-09-01T16:01:00-04:00"
STAMP = "2026-09-02T17:00:00-04:00"


def seal(root,obj):
    raw = canonical(obj)
    pin = digest(raw)
    path = root/pin
    path.write_bytes(raw)
    path.chmod(0o400)
    return path,pin


class PrefixScope(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.grid = replay_clock.schedule(dt.DAILY_METHOD["first"],dt.DAILY_METHOD["last"],
                     as_of=STAMP,calendar_available_at=AVAILABLE,cycle_anchor="2025-01-01")
        cls.dates = [i["session"]["session_date"] for i in cls.grid]
        cls.anchors = {d:digest(d.encode()) for d in cls.dates}
        settings = run_policy.overlay()
        cls.spec = dict(terms=dt.DAILY_METHOD,source="a"*64,dates=cls.dates,registered_at=STAMP,
                        time=digest(canonical(cls.grid)),scope=digest(canonical(cls.anchors)),
                        settings={k:settings[k] for k in ("T09","T14","S22")})

    def test_no_mixed_source_access(self):
        with TemporaryDirectory() as d:
            root = Path(d).resolve()
            rec = private_dir(root/"receipts",create=True)
            out = private_dir(root/"index",create=True)
            protocol,pin = seal(root,self.spec)
            # The approved inputs are deliberately not JSON. Only raw hashing is valid.
            permitted = {rec/(x+".close.json"):x for x in self.dates}
            for f,day in permitted.items():
                store_new(f,day.encode())
            touched = []
            def restricted(f,*args):
                if f.parent==rec:
                    self.assertIn(f,permitted)
                    touched.append(permitted[f])
                else:
                    self.assertIn(f.name,{"anchors.prefix.json","calendar.prefix.json"})
                return private_read(f,*args)
            params = dict(protocol=protocol,pin=pin,records=rec,calendar_available_at=AVAILABLE,output=out)
            with patch.object(rp,"private_read",restricted):
                rp.prepare(**params)
                self.assertEqual(touched,self.dates)
                touched.clear()
                with patch.object(dt,"private_read",restricted):
                    _,idx,grid = dt.context(protocol,pin,out)
                self.assertEqual(idx,self.anchors)
                self.assertEqual(grid,self.grid)
                self.assertFalse(touched)
                sessions = [x["session"] for x in grid]
                history = dict(news_link=self.spec["source"],dates=self.dates)
                val = rp.news((out,protocol,pin),history,sessions)
                self.assertEqual(val["days"],[dict(day=k,pin=v)for k,v in idx.items()])
                self.assertFalse(touched)
                for change in (dict(news_link="c"*64),dict(dates=self.dates[:-1])):
                    with self.assertRaisesRegex(ValueError,"PREFIX_NEWS"):
                        rp.news((out,protocol,pin),dict(history,**change),sessions)
                with self.assertRaisesRegex(ValueError,"PREFIX_CALENDAR"):
                    rp.news((out,protocol,pin),history,sessions[:-1])
                rp.prepare(**params,verify=True)
                self.assertEqual(touched,self.dates)
                next(iter(permitted)).write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError,"PREFIX_SCOPE"):
                    rp.prepare(**params,verify=True)
            # No implicit fallback even if a legacy file is present.
            store_new(out/"summary.json",b"forbidden")
            with self.assertRaisesRegex(ValueError,"PREFIX_FILES"):
                dt.context(protocol,pin,out)

    def test_reject_wrong_grid_and_anchors(self):
        for problem in ("wrong_date","unexpected_score","wrong_pin"):
            with self.subTest(problem=problem),TemporaryDirectory() as d:
                root = Path(d).resolve()
                doc = dict(sessions=self.grid)
                anchors = self.anchors.copy()
                if problem=="wrong_date":
                    doc["sessions"] = self.grid[::-1]
                elif problem=="unexpected_score":
                    doc.update(test_results={})
                else:
                    anchors[self.dates[-1]] = "0"*64
                store_new(root/"calendar.prefix.json",canonical(doc))
                store_new(root/"anchors.prefix.json",canonical(anchors))
                with self.assertRaises(ValueError):
                    rp.read(root,self.spec)

    def test_stop_before_any_input_outside_authorized_dates(self):
        last = date.fromisoformat(self.dates[-1])
        for dates in (self.dates[:-1],self.dates[::-1],
                      self.dates[:-1]+[(last+timedelta(days=1)).isoformat()]):
            with self.assertRaisesRegex(ValueError,"PREFIX_DATES"):
                rp._days(dict(self.spec,dates=dates))
