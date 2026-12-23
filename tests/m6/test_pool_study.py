"""Anonymous daily projection. Test arithmetic and evidence binding only."""
from copy import deepcopy
from unittest import TestCase

from desktop import pool_study as ui, refresh_release
from trading_system import daily_pool as pool, daily_pool_replay as replay


class PoolStudy(TestCase):
    def test_private_chronology_required(self):
        dates = replay._dates()
        source = dict(issuer_sha256="z",issuer_plan_sha256="x",issuer_receipt_sha256="u")
        plan = dict(schema="HIST-21",method=pool.METHOD,registered_at="2025-01-01T00:00:00Z",
                    plan="x",summary="z",receipt="u",**replay.LIMITS)
        doc = dict(pin="c",state="s",head="h",months=list(range(20)),schema="HIST-21",promoted=False,
                   **replay.LIMITS)
        seq = dict(inputs=2438,parent=851,order=ui._order(len(dates)),blocked=0,chronology=414,
                   before_label=414,guard="development prefix only",actual_holdout_reads=0)
        receipt = dict(verified=True,production=False,eligible=False,orders=False,day_credit=0,files=851,
            checked="2025-01-02T00:00:00Z",inputs=seq,plan="c",sessions=414,head="h",state="s",parent="x",
            root="z",last=dates[-1],training_cut=dates[-3],pending=dates[-2:],summary="yes")
        ui._proof(source,plan,doc,receipt,"yes",dates)
        for change in (dict(root="y"),dict(verified=1),dict(day_credit=False),dict(pending=dates[-1:]),
                       dict(training_cut=dates[-2]),dict(checked="2024-01-01T00:00:00Z"),
                       dict(files=850),dict(summary="no"),dict(orders=0),dict(state="t"),
                       *[dict(inputs=dict(seq,**c)) for c in
                           (dict(before_label=413),dict(order=ui._order(413)),dict(actual_holdout_reads=1),
                            dict(inputs=2500),dict(blocked=False))]):
            with self.assertRaises(ValueError):
                ui._proof(source,plan,doc,dict(receipt,**change),"yes",dates)
        for key in ("holdout_access","orders","eligible","production","independent","day_credit"):
            with self.assertRaises(ValueError):
                ui._proof(source,plan,dict(doc,**{key:False if key=="day_credit" else 0}),receipt,"yes",dates)

    def test_project_binds_shared_controls(self):
        def counts():
            return dict(log_sum=-2.,abs_sum=1.,square_sum=1.,hits=0,votes=0,extra="PRIVATE")
        def bands():
            return dict(n=0,h80=0,h90=0)
        r = dict(day="a",through=None,n=4,version="a"*64,trained=False,params=pool.fit([]),
                 side={k:counts() for k in pool.SIDES},bands=dict(mix=bands(),joint=bands()),tag="PRIVATE")
        views = ("joint_log","beta_match_log","match_log","base_log","beta_log","zero_log")
        old = dict(day="a",through=None,n=4,abs_sum=1.,zero_abs=1.,joint_abs=1.,hits=0,votes=0,
                   joint80=0,joint90=0,band_n=0,**{k:-.5 for k in views})
        result = ui._project(r,old)
        self.assertNotIn("PRIVATE",str(result))
        self.assertEqual(result["version"],"a"*12)
        for key in views+("joint_abs","abs_sum","zero_abs","hits","joint90","day","through"):
            with self.assertRaises(ValueError):
                ui._project(r,dict(old,**{key:7}))
        for bad in (True,float("inf"),-2.):
            item = deepcopy(r)
            item["side"]["mix"]["square_sum"] = bad
            with self.assertRaises(ValueError):
                ui._project(item,old)

    def test_template_exclusivity_and_lineage(self):
        base = dict(projection_sha256="v",issuer_sha256="i",day_credit=0)
        ref = (("folder","out","path","spec","proof","stamp"),"e"*64)
        link = ui.lineage(base,ref)
        self.assertEqual(link["pool_receipt_sha256"],"stamp")
        self.assertEqual(link["bands_projection"],"v")
        self.assertNotIn("folder",str(link))
        for extra in (dict(pool=ref,studies=(("z",)*6,)*3+("q",)),dict(pool=list(ref)),dict(pool=ref[:-1]),
                      dict(pool=ref,replay=()),dict(pool=(ref[0],"q"))):
            with self.assertRaisesRegex(ValueError,"POOL_INPUTS"):
                refresh_release.create_release(None,None,None,template=("t",),**extra)
