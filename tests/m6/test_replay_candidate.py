"""Arithmetic checks for single-idea event-clock research. No original or holdout inputs."""
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_history_fit import STAMP, tape
from trading_system import replay_candidate as c


class Candidate(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sessions = [s for s in c.minute.evaluation_sessions(available_at=STAMP) if s["open_at"]]

    def test_future_unread_and_open_close_not_sufficient(self):
        s = self.sessions[0]
        bars = tape(s)
        row = dict(member=0, slot_end=bars[29]["end_at"], status="issued")
        def value(source):
            return c._add(s,[dict(bars=source)],[row])[0,row["slot_end"]]
        before = value(bars)
        self.assertEqual(before,value(bars[:30]))
        bars[30]["high"] += 9
        bars[35]["close"] += 1
        self.assertEqual(value(bars),before)
        bars[29]["high"] += 1
        self.assertLess(value(bars),before)
        bars[29]["high"] -= 1
        bars[28]["low"] -= 1
        self.assertGreater(value(bars),before)
        for r in bars[28:30]:
            r.update(open=100.,close=100.,high=100.,low=100.)
        self.assertEqual(value(bars),0)
        with self.assertRaises(ValueError):
            value(bars[:28]+bars[29:])

    def test_embargo_and_same_ridge(self):
        rows, extra = {}, {}
        for i,s in enumerate(self.sessions[:60]):
            day = s["session_date"]
            rows[day] = [(day,"end",0,(i%3,i%5,i%7,i%11),i%13+0.1*i)]
            extra[day] = {(0,"end"):i%17}
        # No entries exist for the gap or target date. Reading them would fail.
        train = c.replay_factors._window(self.sessions,61,rows)
        self.assertEqual(len(train),60)
        base,model = c._fit(train,extra)
        self.assertEqual(base,c.fit._fit(train))
        augmented = [(d,t,j,x+(extra[d][j,t],),y) for d,t,j,x,y in train]
        with patch.object(c.fit,"_NAMES",c.fit._NAMES+(c._NAME,)):
            direct = c.fit._fit(augmented)
        direct.pop("zero_sigma_bps")
        self.assertEqual(model,direct)
        with self.assertRaises(ValueError):
            c._fit(train,{d:{(0,"end"):0} for d in extra})

    def test_pairing_and_gaps(self):
        pair = dict(member=0,slot_end="t",with_factor=(2.,1.),without_factor=(1.,1.),zero=(0.,1.))
        actual = dict(member=0,slot_end="t",actual_bps=2.)
        score, = c._score([pair],[actual])
        self.assertEqual((score["with_abs"],score["without_abs"],score["delta"]),(0,1,0.5))
        with self.assertRaises(ValueError):
            c._score([pair],[dict(actual,member=1)])
        with self.assertRaises(ValueError):
            c._score([pair],[])
        self.assertEqual(c._score([pair],[dict(member=0,slot_end="t",reason="MISSING_SIX_MINUTES")]),[])

    def test_ten_days_are_not_approval(self):
        history = {str(i).zfill(2):dict(n=2,gain=Fraction(i+1,10),zero=Fraction(i+1,20),
                   with_sum=2,without_sum=4) for i in range(39)}
        with patch.object(c,"_learning",return_value="key"):
            r = c._night(history,{},"previous")
        self.assertTrue(r["replay_ten_days"])
        self.assertGreater(r["t"],3)
        self.assertEqual(r["s34_shortfall"],21)
        self.assertEqual(r["p_raw"],r["q_adjusted"])
        self.assertEqual(r["learning"]["previous_review_sha256"],"previous")
        self.assertFalse(r["factor_screen"] or r["eligible"] or r["released"] or r["day_credit"])
        self.assertEqual(r["learning"]["inspect_learning"],"NOT_RUN")

    def test_protocol_tamper_or_missing_card_rejected(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp).resolve()/"protocol.json"
            p.write_bytes(b"{}")
            p.chmod(0o400)
            with self.assertRaisesRegex(ValueError,"IDEA_PIN"):
                c._read_protocol(p,"0"*64)
            p.chmod(0o600)
            with self.assertRaisesRegex(ValueError,"IDEA_PRIVATE"):
                c._read_protocol(p,c.digest(b"{}"))
        with self.assertRaisesRegex(ValueError,"IDEA_CARD"):
            c._learning({})

    def test_no_frozen_call_and_forecast_before_scores(self):
        days = [s["session_date"] for s in self.sessions]
        prior = dict(warmup_days=days[:60],embargo_days=[days[60],days[100]],
                     days=[dict(day=d,forecast_sha256="f",review_sha256="r") for d in days[61:100]])
        accessed, saved, reference = [], {}, {}

        def freeze(sample,session,state):
            day = session["session_date"]
            i = days.index(day)
            self.assertLess(i,100)
            accessed.append(day)
            bars = tape(session)[:36]
            bars[29]["high"] += i%17
            x = (i%3,i%5,i%7,i%11)
            row = dict(member=0,slot_end=bars[29]["end_at"],features=x,status="issued")
            if state:
                self.assertEqual(state["through"],days[i-2])
                model = state["model"]
                row.update(mean_bps=c.fit._predict(model,x),sigma_bps=model["sigma_bps"],
                           zero_bps=0,zero_sigma_bps=model["zero_sigma_bps"])
                identity = {k:v for k,v in state.items() if k!="model"}
                reference["f"] = c.canonical(dict(identity,records=[row]))
            return [dict(bars=bars)],[row]

        def reveal(session,tapes,records,*,train,score):
            day = session["session_date"]
            y = days.index(day)%13
            row = records[0]
            result = []
            if score:
                self.assertIn(day+".forecast.json",saved)
                result.append(dict(member=0,slot_end=row["slot_end"],actual_bps=y))
                reference["r"] = c.canonical(dict(forecast_sha256="f",results=result))
            return [(day,row["slot_end"],0,row["features"],y)],result,{}

        def save(name,data):
            saved[name] = c.digest(c.canonical(data))
            return saved[name]

        with patch.object(c.minute,"_freeze",freeze),patch.object(c.minute,"_reveal",reveal),patch.object(
                c,"private_read",lambda path,key:reference[key]),patch.object(c,"_learning",return_value="key"):
            result = c._run(None,self.sessions,prior,Path("unused"),save,{})
        self.assertEqual(accessed,days[:100])
        self.assertEqual(result["paired_sessions"],39)
        self.assertFalse(result["frozen_evaluated"])
        self.assertEqual(len(saved),78)
