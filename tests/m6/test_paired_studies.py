"""The presentation must use authenticated paired evidence, never raw rows or later days."""
from copy import deepcopy
from html import escape
from unittest import TestCase

from desktop import paired_studies as desk, refresh_release
from trading_system import flow_factor, late_factor, intraday_tuning
from trading_system.core import canonical, digest


def fixture(flow=True):
    study = flow_factor if flow else late_factor
    days = ["d%03d"%n for n in range(62)]
    model = study.fit([dict(day=d,pair=[.5,.05]) for d in days[:60]])
    row = dict(day=days[-1], cutoff=days[-3], regular=True, reason=None, train_days=model["n"],
               base_refit=True, refit=True, change=False, slope=model["slope"], base_issued=1,
               issued=1, missing=0, version=model["version"], private="private",
               all=late_factor.total([]), six=late_factor.total([]))
    value = .5
    sides = {"without":[0.,2.], "with":[2.*model["slope"]*value,2.]}
    issue = dict(model=model, version="a"*64, x={"384":value},
                 forecasts=[dict(step=384, sides=sides)], private="private")
    return row, issue, None, days, 61, flow


class PairedStudy(TestCase):
    def test_presentation_model_matches_roll_and_variance(self):
        for flow in (True,False):
            args = fixture(flow)
            desk._model(*args)
            for key,v in (("change",True),("refit",1),("slope",.21),("version","b"*64),("train_days",61)):
                row,*other = deepcopy(args)
                row[key] = v
                with self.assertRaises(ValueError):
                    desk._model(row,*other)
            for key,v in (("through","d060"),("training_start","d001"),("rule","wrong"),
                          ("n",True),("xy",False),("active",1),("evidence","wrong")):
                changed = deepcopy(args)
                changed[1]["model"][key] = v
                with self.assertRaises(ValueError):
                    desk._model(*changed)

    def test_drop_or_shifted_signal_must_fail_even_if_totals_match(self):
        for field,value in (("x",{}),("x",{"385":.5}),("x",{"384":True}),
                            ("x",{"384":.6}),("forecasts",[])):
            args = fixture()
            args[1][field] = value
            with self.assertRaises(ValueError):
                desk._model(*args)

    def test_daily_aggregation_minimal_payload(self):
        grade = dict(n=3, side={k:intraday_tuning._totals() for k in
                     ("current","joint","zero","matched")}, bands=dict(joint=intraday_tuning._coverage()))
        grade["side"]["joint"].update(abs_sum=2.,square_sum=4.,log_sum=-3.,votes=2,hits=1)
        grade["side"]["current"].update(log_sum=-5.)
        grade["bands"]["joint"].update(n=2,h80=0,h90=1)
        row,issue,*_ = fixture()
        row.update(issued=0,base_issued=3)
        data = desk._project(row,issue,grade)
        self.assertEqual(data["base"],dict(n=3,absolute=2.,square=4.,votes=2,hits=1,log=-3.,control=-5.,
                         zero=0.,matched=0.,g80=0,g90=0,intervals=2,h80=0,h90=1))
        self.assertEqual(data["base_version"],"a"*12)
        self.assertEqual(data["version"],row["version"][:12])
        self.assertFalse(any(data["all"].values()))
        for key in ("private","model","forecasts","training_start","through","evidence","rule"):
            self.assertNotIn(key.encode(),canonical(data))

    def test_parent_scope_before_ledger(self):
        valid = dict(schema="HIST-03",eligible=False,day_credit=0,risk=[],transfer=[],issuer=[],tuning=[])
        for change in (dict(flow_at=None),dict(late=[]),dict(day_credit=False),dict(eligible=0)):
            value = canonical(dict(valid,**change))
            html = ('<template id="replay-data">'+escape(value.decode())+'</template>').encode()
            meta = dict(projection_sha256=digest(value),day_credit=0,schema="HIST-03")
            with self.assertRaises(ValueError):
                desk.overlay(html,meta,None,None,None,None)

    def test_release_is_exclusive_and_records_only_pins(self):
        late = ("private","a"*64,"file","b"*64,"receipt","c"*64)
        flow = ("private","d"*64,"file","e"*64,"receipt","f"*64)
        ok = (late,("r","1"*64),flow,("s","2"*64),"3"*64)
        for p,extra in ((ok,dict(template=None)),(ok,dict(replay=(None,)*5,template=("x",))),
                        (ok[:4],dict(template=("x",))), (list(ok),dict(template=("x",))),
                        ((late,("a",),*ok[2:]),dict(template=("x",)))):
            with self.assertRaisesRegex(ValueError,"PAIRED_INPUTS"):
                refresh_release.create_release(None,None,None,paired=p,**extra)
        parent = dict(projection_sha256="0"*64,day_credit=0)
        value = desk.lineage(parent,ok)
        self.assertNotIn("private",str(value))
        self.assertEqual(value["late_price_sha256"],"1"*64)
        self.assertEqual(value["flow_price_sha256"],"2"*64)
        self.assertEqual(value["flow_receipt_sha256"],"f"*64)
        self.assertEqual(value["late_plan_sha256"],"b"*64)
        self.assertEqual(value["projection_sha256"],"3"*64)
        self.assertEqual(value["study_projection"],parent["projection_sha256"])
