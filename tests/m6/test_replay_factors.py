"""Anonymous arithmetic checks for retrospective price diagnostics. No private inputs."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from trading_system import replay_factors as f


def vector(i):
    return (i%3, i%5, i%7, i%11)


class ReplayFactors(TestCase):
    def test_restricted_models_equal_independent_three_column_fit(self):
        rows = [(str(i), 0, 0, vector(i), i%13+0.1*i) for i in range(80)]
        full, models = f._models(rows)
        self.assertEqual(full, f.fit._fit(rows))
        for i, name in enumerate(f._NAMES):
            model = models[name]
            self.assertNotIn(name, model["features"])
            reduced = [(day,t,m,x[:i]+x[i+1:],y) for day,t,m,x,y in rows]
            with patch.object(f.fit,"_NAMES",tuple(k for k in f._NAMES if k != name)):
                expected = f.fit._fit(reduced)
            expected.pop("zero_sigma_bps")
            self.assertEqual(model,expected)

    def test_clustering_and_nightly_rules(self):
        def score(delta):
            return dict(with_abs_bps=1, zero_delta=delta,
                        values={k:dict(delta=delta*(i-1),without_abs_bps=2)
                                for i,k in enumerate(f._NAMES)})
        first = {"01":f._daily([score(1)]*5)}
        one = f._report(first,None)
        self.assertEqual(one["family"]["test_count"],0)
        first["02"] = f._daily([score(3)])
        first["03"] = f._daily([])
        report = f._report(first,"previous")
        self.assertEqual(report["family"]["registered"],4)
        self.assertEqual(report["family"]["test_count"],3)
        self.assertEqual(report["family"]["adjustment"],"BY")
        self.assertEqual(report["learning"]["previous_review_sha256"],"previous")
        self.assertEqual(report["learning"]["inspect_learning"],"NOT_RUN")
        self.assertFalse(report["learning"]["proposal_created"])
        self.assertEqual(len(set(report["learning"]["rule_keys"].values())),4)
        row = report["factors"][f._NAMES[2]]
        self.assertEqual((row["paired_sessions"],row["observations"],row["mean_log_gain_nats"]),(2,6,2))
        self.assertIsNone(row["daily_gain_nats"])
        self.assertFalse(row["factor_screen"])
        self.assertIsNotNone(report["factors"][f._NAMES[0]]["q_adjusted"])
        self.assertIsNone(report["factors"][f._NAMES[1]]["q_adjusted"])
        with patch.object(f.learning,"_rule_key",return_value="repeated"):
            with self.assertRaises(ValueError):
                f._report(first,None)

    def test_no_cross_pair_or_label_fill(self):
        pair = dict(member=1,slot_end="end")
        with self.assertRaises(ValueError):
            f._score([pair],[])
        with self.assertRaises(ValueError):
            f._score([pair],[dict(pair,member=2)])
        self.assertEqual(f._score([pair],[dict(pair,reason="MISSING_SIX_MINUTES")]),[])

    def test_reconcile_sealed_replay_and_fence(self):
        calendar = f.minute.evaluation_sessions(available_at="2025-01-02T15:00:00Z")
        days = [s["session_date"] for s in calendar if s["open_at"]]
        sample = SimpleNamespace(symbols=tuple("abcd"))
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            original, out = root/"minute",root/"factors"
            original.mkdir(mode=0o700)
            out.mkdir(mode=0o700)
            replaying = False

            def freeze(sample,session,state):
                i = days.index(session["session_date"])
                if replaying:
                    self.assertLess(i,100)
                x = vector(i)
                row = dict(member=0,slot_end=session["open_at"],features=x,status="issued")
                if state:
                    self.assertLessEqual(days.index(state["through"]),i-2)
                    model = state["model"]
                    row.update(mean_bps=f.fit._predict(model,x),sigma_bps=model["sigma_bps"],
                               zero_bps=0,zero_sigma_bps=model["zero_sigma_bps"])
                return i,[row]

            def reveal(session,i,records,*,train,score):
                day,r,y = session["session_date"],records[0],i%13-6
                if replaying and score:
                    self.assertTrue((out/(day+".forecast.json")).exists())
                result = dict(member=0,slot_end=r["slot_end"],**f.minute._score(r,y)) if score else None
                rows = [(day,r["slot_end"],0,r["features"],y)] if train else []
                return rows,[result] if score else [],{}

            args = root/"archive","a"*64
            with patch.object(f.minute,"load_sample",return_value=sample), patch.object(
                    f.minute,"_freeze",freeze), patch.object(f.minute,"_reveal",reveal):
                f.minute.replay(*args,original)
                prior = {p.name:f.digest(p.read_bytes()) for p in original.iterdir()}
                replaying = True
                kw = dict(minute_root=original,summary_pin=prior["summary.json"])
                report = f.replay(*args,out,**kw)
                self.assertEqual(len(report["days"]),39)
                self.assertEqual(len(list(out.iterdir())),80)
                self.assertEqual(report["day_credit"],0)
                for r in report["factors"].values():
                    self.assertTrue(r["replay_ten_days"])
                    self.assertEqual(r["s34_shortfall"],21)
                    self.assertFalse(r["factor_screen"])
                for previous,current in zip(report["days"],report["days"][1:]):
                    self.assertEqual(previous["review_sha256"],current["learning"]["previous_review_sha256"])
                self.assertEqual({p.name:f.digest(p.read_bytes()) for p in original.iterdir()},prior)
                self.assertEqual(report,f.replay(*args,out,verify=True,**kw))
                (out/"summary.json").rename(root/"saved")
                with self.assertRaises(ValueError):
                    f.replay(*args,out,verify=True,**kw)
                self.assertFalse((out/"summary.json").exists())
                (original/(days[61]+".forecast.json")).write_bytes(b"{}")
                with self.assertRaises(ValueError):
                    f.replay(*args,out,**kw)
