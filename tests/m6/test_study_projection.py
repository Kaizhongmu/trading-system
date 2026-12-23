"""No business contents in the comparative overlays."""
from copy import deepcopy
from unittest import TestCase

from desktop import study_projection as desk, refresh_release
from trading_system.core import canonical


def sample():
    side = {name:dict(log_sum=-4.,abs_sum=2.,votes=2,hits=1) for name in
            ("base","current","zero","joint","scale","beta","matched","matched_beta")}
    bands = {name:dict(h80=1,h90=2,n=2) for name in ("current","base","joint","native")}
    return dict(day="2001-01-05",version="a"*64,issued=2,n=2,missing=0,cutoff="2001-01-03",
                through="2001-01-03",side=side,bands=bands,reason=None,refit=True,
                trained=True,params=dict(slope=.2,weights={"private":1}),private="private")


def reference():
    return dict(day="2001-01-05",model="a"*12,version="a"*12,hits=1,votes=2,
                risk=dict(n=2,band_n=2,issued=2,norm80=1,norm90=2),abs_sum=2.,log_score=-2.,
                phase="development",scored=2,through="2001-01-03",mae=1.,zero_mae=1.,p80=1,p90=2)


class Projection(TestCase):
    def test_allow_list_and_ancestry(self):
        raw = sample()
        ref = reference()
        a = desk._projection(raw,"early",ref)
        b = desk._projection(raw,"issuer",ref)
        c = desk._projection(raw,"cross")
        self.assertEqual(set(a),{"day","n","base_log","joint_log","match_log","scale_log",
                                 "base80","base90","joint80","joint90","joint_abs","band_n"})
        self.assertEqual(set(b)-set(a),{"through","version","abs_sum","zero_abs","zero_log","hits","votes",
            "beta_log","beta_match_log","native80","native90","native_n","slope","trained"})
        self.assertEqual(set(c)-set(a),{"through","version","abs_sum","zero_abs","zero_log","hits","votes",
                                      "issued","refit","gap"})
        self.assertNotIn(b"private",canonical(dict(a=a,b=b,c=c)))
        self.assertEqual(b["version"],"a"*12)
        self.assertEqual(b["joint_abs"],2.)
        self.assertEqual(c["joint_log"],-2.)
        for m in ("early","issuer"):
            for patch in (dict(day="2001-01-06"),dict(hits=2),dict(votes=1)):
                with self.assertRaises(ValueError):
                    desk._projection(raw,m,dict(ref,**patch))
        with self.assertRaises(ValueError):
            desk._projection(raw,"issuer",dict(ref,phase="frozen"))
        with self.assertRaises(ValueError):
            desk._projection(raw,"early",dict(ref,log_score=-2.00001))

    def test_gaps_and_changed_direction(self):
        a = sample()
        for change in (dict(issued=1),dict(version=None),dict(reason="NO_ARCHIVE"),dict(reason="free text")):
            with self.assertRaises(ValueError):
                desk._projection(dict(a,**change),"cross")
        for key,bad in (("log_sum",float("inf")),("hits",0),("abs_sum",-1.)):
            v = deepcopy(a)
            v["side"]["joint"][key] = bad
            with self.assertRaises(ValueError):
                desk._projection(v,"cross")
        a["bands"]["joint"]["h90"] = 3
        with self.assertRaises(ValueError):
            desk._projection(a,"cross")
        a.update(n=0,issued=0,missing=0,version=None,refit=False,reason="NO_ARCHIVE")
        for s in a["side"].values():
            s.update(abs_sum=0.,log_sum=0.,hits=0,votes=0)
        for b in a["bands"].values():
            b.update(n=0,h80=0,h90=0)
        self.assertIsNone(desk._projection(a,"cross")["base_log"])

    def test_daily_requires_limited_prefix_proof(self):
        p = dict(scope="a",time="b",dates=["day1","day2"])
        s = dict(pin="c",head="d",days=2,months={"one":"p"})
        a = dict(scope="a",prefix="b",plan="c",head="d",verified=True,day_credit=0,inputs=4,
                 outputs=8,gate="only dated files in scope, no mixed outcome or dates")
        desk._daily_proof(p,s,a)
        for k,v in (("prefix","c"),("scope","b"),("verified",False),("day_credit",1),("inputs",3),
                    ("outputs",7),("gate","mixed"),("plan","p"),("head","z")):
            with self.assertRaisesRegex(ValueError,"STUDY_PREFIX"):
                desk._daily_proof(p,s,dict(a,**{k:v}))
        with self.assertRaisesRegex(ValueError,"STUDY_PREFIX"):
            desk._daily_proof(p,s,dict(verified=True,days=2,head="d"))

    def test_multiple_studies_never_mix_source_modes(self):
        a = tuple(range(6))
        pack = (a,a,a,"end")
        parent = {"projection_sha256":"origin"}
        bind = desk.lineage(parent,pack)
        self.assertEqual(parent,{"projection_sha256":"origin"})
        self.assertEqual(bind["historical_projection"],"origin")
        for k in ("issuer","tuning","transfer"):
            self.assertEqual([bind[k+f+"_sha256"] for f in ("","_plan","_receipt")],[1,3,5])
        for opts in (dict(template=None),dict(template=True,replay=()),dict(template=True,risk=(1,)*5),
                     dict(template=True,historical=((1,)*4,(1,)*4,1))):
            with self.assertRaisesRegex(ValueError,"STUDY_INPUTS"):
                refresh_release.create_release(None,None,None,studies=pack,**opts)
