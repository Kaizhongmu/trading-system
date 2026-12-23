"""Arithmetic projection fixtures. No archive, identity, native release, or actual market data."""
from copy import deepcopy
from html import escape
from unittest import TestCase
from unittest.mock import patch

from desktop import phase_view as view, refresh_release
from trading_system import phase_metrics, phase_replay, phase_reports, risk_reports
from trading_system.core import canonical, decode, digest


def fixture():
    empty = phase_metrics.grade([],{})
    points = [dict(step=s,cell=0,mu=1.,sd=dict.fromkeys(phase_metrics.ARM,2.),aci=None)
              for s in phase_metrics.risk_bands.SLOTS]
    live = phase_metrics.grade(points,{p["step"]:3. for p in points})
    rows,bands = [],[]
    days,_ = risk_reports._calendar()
    for i,day in enumerate(days):
        # Ten complete days before reference, then 60 eligible days, both subject to T-2.
        cap = days[i-2] if i>=2 else None
        n = min(120,max(0,i-12))
        active = n>=60
        b = dict(day=day,cutoff=cap,reason=None,issued=177)
        for key,g in live.items():
            v = g["side"]["base"]
            b[key] = dict(n=g["n"],log=v["log_score"]*g["n"],hits=g["n"],votes=g["n"],
                          g80=g["n"],g90=g["n"],absolute=2*g["n"],square=4*g["n"])
        bands.append(b)
        rows.append(dict(day=day,cap=cap,full=True,reason=None,n=n,active=active,reference=i>=11,
                         matured=i>=13,version=digest(canonical(i)) if active else None,changed=i>72,
                         scale=("a" if i<74 else "b")*64 if active else None,table_update=i==74,
                         grids=live if active else empty,private="DO_NOT_RENDER",**phase_replay.LIMITS))
    data = dict(schema="HIST-03",eligible=False,day_credit=0,risk=[],bands=bands,bands_at="2000-01-03T04:00:00-05:00",
                stock=[{}]*39,stock_at="2000-01-03T04:00:00.123456-05:00")
    raw = canonical(data)
    page = ('<template id="replay-data">'+escape(raw.decode())+'</template>').encode()
    parent = dict(projection_sha256=digest(raw),day_credit=0,schema=data["schema"],bands_plan_sha256="1"*64,
                  bands_sha256="2"*64,bands_receipt_sha256="3"*64,bands_price_sha256="4"*64)
    refs = (dict(pin="a"*64),"b"*64,"c"*64,None,"d"*64)
    report = dict(schema="HIST-27",pin=refs[0]["pin"],state=refs[2],promotions=0,eliminations=0,**phase_replay.LIMITS)
    proof = dict(checked="2000-01-03T04:00:00.123457-05:00",
                 origin=dict(plan="1"*64,summary="2"*64,review="3"*64,price="4"*64))
    return page,parent,refs,report,rows,proof,bands


class PhaseView(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page,cls.base,cls.refs,cls.doc,cls.rows,cls.proof,cls.bands = fixture()

    def test_only_paired_after_second_warmup(self):
        with patch.object(phase_reports,"read",return_value=(self.doc,self.rows,self.proof)) as read:
            raw = view.overlay(self.page,self.base,self.refs)
            read.assert_called_once_with(self.refs)
        value = decode(raw)
        self.assertNotIn(b"DO_NOT_RENDER",raw)
        self.assertEqual(value["phase_at"],self.proof["checked"])
        self.assertEqual(value["bands"],self.bands)
        items = value["phase"]
        self.assertEqual(len(items),2426)
        self.assertEqual(items[71]["n"],59)
        self.assertIsNone(items[71]["all"])
        self.assertEqual((items[72]["all"][0],items[72]["six"][0]),(177,59))
        self.assertEqual(items[72]["all"][-5:],[0,0,0,None,None])
        self.assertFalse(items[73]["update"])
        self.assertTrue(items[74]["update"])
        self.assertEqual(items[74]["version"],self.rows[74]["version"][:12])
        self.assertEqual(set(items[74]),{"day","version","update","n","all","six"})
        pins = view.lineage(self.base,(self.refs,digest(raw)))
        self.assertEqual(pins["stock_projection"],self.base["projection_sha256"])
        self.assertEqual(pins["phase_state_sha256"],self.refs[2])
        self.assertEqual(pins["projection_sha256"],digest(raw))

    def test_source_and_witness_binding(self):
        with patch.object(phase_reports,"read",return_value=(self.doc,self.rows,self.proof)):
            for key in ("bands_sha256","bands_plan_sha256","bands_price_sha256","bands_receipt_sha256",
                        "projection_sha256"):
                with self.subTest(key=key),self.assertRaises(ValueError):
                    view.overlay(self.page,dict(self.base,**{key:"f"*64}),self.refs)
        for clock in ("2000-01-03T04:00:00.123456-05:00","2099-01-02T12:00:00-05:00"):
            with patch.object(phase_reports,"read",return_value=(self.doc,self.rows,dict(self.proof,checked=clock))), \
                    self.assertRaisesRegex(ValueError,"PHASE_TEMPLATE_TIME"):
                view.overlay(self.page,self.base,self.refs)

    def test_parent_grid_and_training_drift(self):
        for key in ("log","absolute","square","hits","g80","n"):
            b = deepcopy(self.bands[72])
            b["six"][key] -= 1
            with self.assertRaises(ValueError):
                view._grid(self.rows[72]["grids"]["six"],b["six"],59)
        for change in (dict(table_update=True),dict(cap=None),dict(n=2),dict(matured=False)):
            rows = self.rows.copy()
            rows[73] = dict(rows[73],**change)
            with patch.object(phase_metrics,"_validate"),self.assertRaises(ValueError):
                view._project(rows,self.bands)

    def test_only_explicit_parent_and_exclusive_overlay(self):
        phase = (self.refs,"b"*64)
        for kw in [dict(phase=phase),dict(template=(None,)*3,phase=(self.refs[:4],"a"*64)),
                   dict(template=(None,)*3,stock=phase,phase=phase)]:
            with self.assertRaisesRegex(ValueError,"PHASE_INPUTS"):
                refresh_release.create_release(None,None,None,**kw)
