"""Offline report, verified template and lineage constraints with isolated entries."""
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from desktop import refresh_release, stock_view as view
from trading_system import stock_scale_reports as reports
from trading_system.core import canonical, digest
from test_stock_scale_metrics import point


def record():
    grid = reports.run.metrics.daily([point()])
    return dict(day=grid["day"],prior="a"*64,version="b"*64,through="2000-12-29",
                all=grid,fixed6=grid,active=1,counts=dict(paired=1,issued=1,short_window=0,
                                                        gap_slots=0,unmatched=0,labels_missing=0))


class StockView(TestCase):
    def test_parent_bound_and_minimal_fields(self):
        r = record()
        old = dict(day=r["day"],phase="development",version=r["prior"][:12],through=r["through"],
                   scored=2,issued=3)
        out = view._project(dict(r,secret="hidden"),old,r["through"])
        self.assertEqual(set(out),{"day","version","through","all","fixed6"})
        self.assertEqual(set(out["all"]),{"n","active_n","side"})
        for corrupt in (dict(phase="frozen"),dict(through=r["day"]),dict(scored=0),
                        dict(issued=0),dict(version="b"*12)):
            with self.assertRaises(ValueError):
                view._project(r,dict(old,**corrupt),r["through"])
        for wrong in (dict(version="z"*64),dict(all=dict(r["all"],day="other"))):
            with self.assertRaises(ValueError):
                view._project(dict(r,**wrong),old,r["through"])
        with self.assertRaises(ValueError):
            view._project(r,old,"2000-12-28")
        self.assertNotIn("hidden",str(out))

    def test_no_ambient_release_or_unaudited_base(self):
        for bad in ((),((),""),((None,)*5,"e"*64)):
            with self.assertRaisesRegex(ValueError,"STOCK_INPUTS"):
                refresh_release.create_release(None,None,None,stock=bad)
        with self.assertRaisesRegex(ValueError,"STOCK_INPUTS"):
            refresh_release.create_release(None,None,None,template=(None,)*3,center=((None,)*6,"a"*64),
                                           stock=((None,)*5,"b"*64))
        args = dict(output=Path("."),pin="a"*64,source={"plan_path":"unused","pin":"p"})
        refs = args,"b"*64,"c"*64,None,"d"*64
        initial = dict(schema="HIST-03",projection_sha256="e"*64,minute_sha256="m",day_credit=0,eligible=False)
        link = view.lineage(initial,(refs,"f"*64))
        self.assertEqual(link["center_projection"],initial["projection_sha256"])
        self.assertEqual(link["stock_state_sha256"],refs[2])
        template = dict(schema=initial["schema"],eligible=False,day_credit=0,center=[],center_at="x")
        with patch.object(view,"private_read",return_value=canonical(dict(minute_pin="other"))), \
             patch.object(reports,"read") as read:
            for data in (template,dict(template,stock=[]),dict(template,day_credit=False)):
                with patch.object(view,"_snapshot",return_value=data), self.assertRaises(ValueError):
                    view.overlay(b"",initial,refs)
            read.assert_not_called()

    def test_one_day_and_missing_day_reports_and_no_credit(self):
        for present in (True,False):
            row = record()
            if not present:
                row.update(all=None,fixed6=None)
            totals = reports.run._stats([row])
            summary = dict(totals=totals,reestimates=1,**reports.run._tests([row]))
            pages = reports._pages(summary,[dict(month="2001-01",rows=[row],totals=totals)])
            self.assertEqual(set(pages),{"index.html","2001-01.html"})
            for raw in pages.values():
                self.assertIn("原价",raw.decode())
                self.assertNotIn("<script",raw.decode())
            self.assertIn("16 项",pages["index.html"].decode())
            self.assertIn("2001-01-03",pages["2001-01.html"].decode())

    def test_witness_mismatch_fails_before_restore(self):
        args = dict(output=Path("."),pin="a"*64,source={},plan=Path("p"))
        proof = dict(checked="2001-01-03T15:01:00Z",seconds=1.,cpu_seconds=1.,
                     model_version="a"*64,first_run="b"*64,scope=reports.run.LIMITS)
        registered = dict(registered_at="2001-01-03T15:00:00Z")
        with patch.object(reports.run,"_bind",return_value=(registered,[])), \
             patch.object(reports,"private_read",return_value=canonical(proof)), \
             patch.object(reports.run,"restore") as restore:
            with self.assertRaisesRegex(ValueError,"STOCK_EVIDENCE"):
                reports.read((args,"b"*64,"c"*64,None,digest(canonical(proof))))
            restore.assert_not_called()
