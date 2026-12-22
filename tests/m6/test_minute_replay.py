"""Anonymous arithmetic tapes and an abbreviated 127-session version-chain test."""
import json
from math import fsum
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from test_history_fit import STAMP, tape
from trading_system import history_fit, minute_replay as mr


class Replay(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sessions = [s for s in mr.evaluation_sessions(available_at=STAMP) if s["open_at"]]
        cls.days = [s["session_date"] for s in cls.sessions]
        cls.model = dict(means=[0.]*4, scales=[1.]*4, weights_bps=[0.1]*4,
                         intercept_bps=0.1, sigma_bps=5., zero_sigma_bps=6.)

    def part(self, session, raw, complete=True):
        block = dict(complete=complete, missing=[] if complete else ["gap"], bars=raw)
        sample = SimpleNamespace(symbols=("a",), minutes=lambda *a, **k: block)
        tapes, records = mr._freeze(sample, session, dict(model=self.model))
        return records, mr._reveal(session, tapes, records, train=True, score=True)

    def test_same_features_outcomes_and_baseline_as_batch(self):
        early = next(s for s in self.sessions if s["session_type"] == "early_close")
        for session, count in ((self.sessions[0], 178), (early, 88)):
            raw = tape(session)
            grid = mr.slot_schedule(session, slot_minutes=2, as_of=STAMP)
            records, (rows, results, coverage) = self.part(session, raw)
            self.assertEqual(rows, history_fit._examples(raw, session, grid, 0))
            self.assertEqual((len(rows), len(results), len(records)), (count, count, count+14))
            self.assertEqual(coverage["complete_members"], 1)
            self.assertEqual(results[-1]["horizon_end"], raw[-1]["end_at"])
            self.assertTrue(all("actual_bps" not in r and "complete" not in r for r in records))
            metrics = mr._metrics(results, [fsum(r["delta"] for r in results)/count])
            baseline = history_fit._metrics(self.model, rows)
            for side in ("zero", "model"):
                for key, value in baseline[side].items():
                    self.assertEqual(metrics[side][key], value)
            self.assertEqual(metrics["mean_daily_log_gain_nats"], baseline["mean_daily_log_gain_nats"])
            self.assertEqual(metrics["model"]["direction_hits"],
                             sum(y[-1]*r["mean_bps"] > 0 for y, r in zip(rows, records[14:])))
            self.assertEqual(metrics["zero"]["direction_hits"], 0)

    def test_prefix_does_not_request_the_next_minute(self):
        session = self.sessions[0]
        grid = mr.slot_schedule(session, slot_minutes=2, as_of=STAMP)
        def stream():
            yield from tape(session)[:30]
            raise AssertionError("future row requested")
        sequence = mr._prefix(stream(), mr.instant(session["open_at"]), grid)
        self.assertEqual([next(sequence)[1] for _ in range(15)], ["short_window"]*14+["issued"])

    def test_no_future_gate_and_no_restart(self):
        session = self.sessions[0]
        raw = tape(session)
        records, (_, outcomes, _) = self.part(session, raw)
        raw[-1]["close"] = 107.
        after, (_, changed, _) = self.part(session, raw)
        self.assertEqual(records, after)
        self.assertNotEqual(outcomes[-1], changed[-1])
        self.assertEqual(outcomes[:-1], changed[:-1])
        for missing in (raw[:35]+raw[36:], raw[:35]+[dict(raw[35], halt_status="unknown")]+raw[36:]):
            after, (updates, results, info) = self.part(session, missing, False)
            self.assertEqual(records[:17], after[:17])
            self.assertTrue(all(r["status"] == "gap_slots" for r in after[17:]))
            self.assertEqual([r["reason"] for r in results], ["MISSING_SIX_MINUTES"]*3)
            self.assertEqual((updates, info["incomplete_members"]), ([], 1))
        after, (updates, results, info) = self.part(session, [], False)
        self.assertEqual((updates, results, info["absent_members"]), ([], [], 1))
        self.assertTrue(all(r["status"] == "gap_slots" for r in after))
        self.assertIsNone(mr._metrics([], [])["model"]["mae_bps"])
        self.assertIsNone(mr._score(records[14], 0.)["model"]["hit"])

    def simulate(self, root, *, verify=False, altered=0):
        output = root/"daily"
        output.mkdir(mode=0o700, exist_ok=True)
        def freeze(sample, session, state):
            i = 1+self.days.index(session["session_date"])
            self.assertNotEqual(i, 101)
            x = tuple(i % k for k in (3, 5, 7, 11))
            record = dict(member=0, slot_end=session["open_at"], features=x, status="issued")
            if state:
                model = state["model"]
                record.update(mean_bps=history_fit._predict(model, x), sigma_bps=model["sigma_bps"],
                              zero_bps=0, zero_sigma_bps=model["zero_sigma_bps"])
            return i, [record]

        def reveal(session, i, records, *, train, score):
            day, r = session["session_date"], records[0]
            self.assertEqual(train, i <= 100)
            self.assertEqual(score, i >= 62)
            if score:
                sealed = json.loads((output/(day+".forecast.json")).read_bytes())
                self.assertEqual(sealed["records"][0]["mean_bps"], r["mean_bps"])
            y = i%13-6+(10 if altered == i else 0)
            rows = [(day, r["slot_end"], 0, r["features"], y)] if train else []
            return rows, [mr._score(r, y)] if score else [], {}

        sample = SimpleNamespace(symbols=tuple("abcd"))
        with patch.object(mr, "load_sample", return_value=sample), patch.object(
                mr, "_freeze", freeze), patch.object(mr, "_reveal", reveal):
            return mr.replay(root/"archive", "a"*64, output, verify=verify)

    def test_embargo_and_frozen_invariance(self):
        def run(altered):
            with TemporaryDirectory() as tmp:
                return self.simulate(Path(tmp).resolve(), altered=altered)
        base, dev, last = run(0), run(62), run(102)
        self.assertEqual(base["warmup_days"], self.days[:60])
        self.assertEqual(base["embargo_days"], [self.days[60], self.days[100]])
        self.assertEqual([r["through"] for r in base["days"]], self.days[59:98])
        self.assertEqual(base["days"][0]["version"], base["initial_version"])
        self.assertEqual(base["day_credit"], 0)
        frozen = base["frozen_evaluation"]["days"]
        self.assertEqual([r["day"] for r in frozen], self.days[101:])
        for r in frozen:
            self.assertEqual((r["added_rows"], r["updated_version"]), (0, None))
            self.assertEqual((r["version"], r["through"]), (base["final_version"], self.days[99]))
        for i in range(3):
            self.assertEqual(base["days"][i]["forecast_sha256"] ==
                             dev["days"][i]["forecast_sha256"], i < 2)
        self.assertEqual(base["days"], last["days"])
        self.assertEqual(base["final_version"], last["final_version"])
        self.assertNotEqual(frozen[0]["metrics"], last["frozen_evaluation"]["days"][0]["metrics"])
        self.assertEqual(frozen[1:], last["frozen_evaluation"]["days"][1:])

    def test_check_only_resume_and_refuse_drift(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            out = root/"daily"
            expected = self.simulate(root)
            self.assertEqual(len(list(out.iterdir())), 134)
            self.assertEqual(self.simulate(root, verify=True), expected)
            (out/"summary.json").rename(root/"saved")
            with self.assertRaises(ValueError):
                self.simulate(root, verify=True)
            self.assertFalse((out/"summary.json").exists())
            self.assertEqual(self.simulate(root), expected)
            with self.assertRaises(ValueError):
                self.simulate(root, altered=62)
            (out/"initial.json").rename(root/"first")
            with self.assertRaises(ValueError):
                self.simulate(root)
            self.assertFalse((out/"initial.json").exists())
