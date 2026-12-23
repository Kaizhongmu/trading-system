"""Anonymous arithmetic boundaries for the optional HIST-28 template."""
from copy import deepcopy
from datetime import date, timedelta
from html import escape
from unittest import TestCase
from unittest.mock import patch

from desktop import amplitude_view as view, refresh_release
from trading_system import amplitude, amplitude_replay, amplitude_reports, phase_metrics, phase_scale
from trading_system.core import canonical, decode, digest


def fixture():
    dates = [date(2000,1,3)+timedelta(days=i) for i in range(90)]
    days = [d.isoformat() for d in dates if d.weekday()<5]
    points = [dict(step=s,mu=1.,sd=dict.fromkeys(phase_metrics.ARM,1.),cell=0,aci=None) for s in amplitude.STEPS]
    graded = phase_metrics.grade(points,{p["step"]:2. for p in points})
    grids = {}
    for weight in (None,0.,.2):
        model = dict(active=weight is not None,weights=dict.fromkeys(amplitude.METHOD["prior"],weight))
        held = [[p["step"],1.,dict(model["weights"],old=1.,zero=0.),None] for p in points] if model["active"] else []
        grids[weight],_ = amplitude.settle(points,held,digest(canonical(held)),model,[2.]*len(points),True,graded)
    bands,phase,rows = [],[],[]
    queue = dict(zero=[],old=[])
    for i,day in enumerate(days):
        cap = days[i-2] if i>=2 else None
        b = dict(day=day,cutoff=cap,issued=len(points),reason=None)
        parent = dict(day=day,version="f"*12 if i else None)
        for key,g in graded.items():
            p,z = g["side"]["primary"],g["side"]["zero"]
            b[key] = dict(n=g["n"],hits=g["n"],votes=g["n"],absolute=g["n"]*1.)
            parent[key] = ([g["n"],p["log_score"],z["log_score"],z["mae"],p["h80"],p["h90"]]
                           +[2.,3.,2.,3.,0,0,0,None,None]) if i else None
        bands.append(b)
        phase.append(parent)
        n = max(0,i-2)
        weight = None if n<60 else 0. if n==60 else .2
        weights = None if weight is None else {k:weight*(n+60)/(n+w) for k,w in amplitude.METHOD["prior"].items()}
        version = digest(canonical(weights)) if weights else None
        changed = bool(i and rows[-1]["active"] and rows[-1]["version"]!=version)
        rows.append(dict(day=day,through=cap,full=i>0,n=n,reason=None,active=n>=60,mature=i>=3,
                         weights=weights,version=version,changed=changed,grids=grids[weight],
                         alarm=phase_scale.monitor(day,queue,grids[weight]["all"]),private="NOT_FOR_DISPLAY",
                         **amplitude_replay.LIMITS))
    before = "2001-03-01T08:30:00.000001-05:00"
    template = dict(schema="HIST-03",risk=[],eligible=False,day_credit=0,bands=bands,phase=phase,phase_at=before)
    raw = canonical(template)
    page = ('<template id="replay-data">'+escape(raw.decode())+'</template>').encode()
    replay = dict(schema="HIST-03",projection_sha256=digest(raw),day_credit=0,phase_plan_sha256="1"*64,
                  phase_sha256="2"*64,phase_state_sha256="3"*64,phase_receipt_sha256="4"*64)
    args = dict(pin="a"*64,refs=({"pin":"1"*64},"2"*64,"3"*64,None,"4"*64))
    refs = (args,"b"*64,"c"*64,None,"d"*64)
    doc = dict(schema="HIST-28",plan=args["pin"],state=refs[2],promotions=0,eliminations=0,**amplitude_replay.LIMITS)
    proof = dict(plan=args["pin"],summary=refs[1],state=refs[2],checked="2001-03-01T08:30:00.000002-05:00")
    return days,page,replay,refs,doc,rows,proof,template


class AmplitudeView(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.days,cls.page,cls.replay,cls.refs,cls.doc,cls.rows,cls.proof,cls.template = fixture()

    def render(self):
        with patch.object(view.risk_reports,"_calendar",return_value=(self.days,set())), \
                patch.object(amplitude_reports,"read",return_value=(self.doc,self.rows,self.proof)):
            return view.overlay(self.page,self.replay,self.refs)

    def test_compact_warmup_silent_and_positive(self):
        raw = self.render()
        self.assertNotIn(b"NOT_FOR_DISPLAY",raw)
        value = decode(raw)
        self.assertEqual(value.pop("amplitude_at"),self.proof["checked"])
        data = value.pop("amplitude")
        self.assertEqual(value,self.template)
        self.assertEqual(data[61]["n"],59)
        self.assertIsNone(data[61]["all"])
        self.assertEqual(data[62]["weight"],0)
        for name,n in (("all",177),("six",59)):
            g = data[62][name]
            self.assertEqual(g[1],g[11])
            self.assertEqual(g[3:5],[0,0])
            self.assertEqual(data[63][name][3:5],[n,n])
            self.assertAlmostEqual(data[63][name][2],1.8*n)
        link = view.lineage(self.replay,(self.refs,digest(raw)))
        self.assertEqual(link["phase_projection"],self.replay["projection_sha256"])
        self.assertEqual(link["amplitude_receipt_sha256"],self.refs[4])

    def test_clock_proof_and_parent(self):
        for k in ("phase_plan_sha256","phase_sha256","phase_state_sha256","phase_receipt_sha256","projection_sha256"):
            with patch.object(self,"replay",dict(self.replay,**{k:"0"*64})),self.assertRaises(ValueError):
                self.render()
        for edit in (dict(checked=self.template["phase_at"]),dict(summary="e"*64),dict(plan="e"*64)):
            with patch.object(self,"proof",dict(self.proof,**edit)),self.assertRaises(ValueError):
                self.render()

    def test_no_parameter_reset_or_unsupported_grades(self):
        for edit in (lambda r:r.update(mature=False),lambda r:r.update(through=r["day"]),
                     lambda r:r.update(day_credit=1),lambda r:r.update(changed=True),
                     lambda r:r["weights"].update(primary=.5),lambda r:r["alarm"].update(zero=True),
                     lambda r:r["grids"]["six"]["side"]["primary"].update(votes=1),
                     lambda r:r["grids"]["all"]["side"]["old"].update(mae=1.),
                     lambda r:r["grids"]["all"]["side"]["zero"].update(log_score=1.)):
            rows = self.rows.copy()
            rows[62] = deepcopy(rows[62])
            edit(rows[62])
            with patch.object(self,"rows",rows),self.assertRaises(ValueError):
                self.render()

    def test_no_unbound_or_competing_release(self):
        args = (self.refs,"e"*64)
        for values in (dict(amplitude=args),dict(template=(None,)*3,amplitude=((),args[1])),
                       dict(template=(None,)*3,phase=args,amplitude=args)):
            with self.assertRaisesRegex(ValueError,"AMPLITUDE_INPUTS"):
                refresh_release.create_release(None,None,None,**values)
