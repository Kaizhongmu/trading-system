"""Isolated synthetic quotes and clocks. These never enter a study or live journal."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system import daily_capture as dc,forward_session as fw,live_book as log
from trading_system import market_feed,preopen_observation as probe,preopen_replay as replay
from trading_system.core import canonical, digest, instant
from trading_system.observations import log_bps
from trading_system.shadow_exchange import private_dir

BEFORE = "2026-12-23T06:01:00-05:00"
OPEN = "2026-12-23T09:30:00-05:00"
AFTER = "2026-12-23T16:01:00-05:00"
CAL = "2026-12-22T12:30:00-05:00"


def _quote(s, current):
    days = (22,23) if current else (21,22)
    stamp = AFTER if current else BEFORE
    bars = [dict(date=f"2026-12-{d}",open=d,high=d+3,low=d-1,close=d+1,volume=100) for d in days]
    pin = digest(canonical(bars))
    return dict(status="ok", source=market_feed.HOST, adjustment="raw", adjusted=False, interval="1d",
                symbol=s,bars=bars,sha256=pin,observed_at=stamp,available_at=stamp,stored_at=stamp,
                receipt_id=f"{s}-1-{pin}")


def _state():
    def branch():
        return {s:dict(errors=[.7,1.3]*60,rates={"80":"1/5","90":"1/10"},
                       clipped={"80":0,"90":0}) for s in "ABCD"}
    model = dict(through="2026-08-27",n=120,sigma=dict.fromkeys("ABCD",100.),
                 slope=dict(signal=.03,weak=.04,strong=.02))
    return dict(as_of=model["through"],model=model,matured={mode:branch() for mode in replay.LAGS})


class PreopenObservation(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.output = private_dir(root/"only",create=True)
        self.book = root/"log"
        self.seals = private_dir(root/"seals",create=True)
        self.now = BEFORE
        self.prior = {s:_quote(s,False) for s in (*"ABCD","SPY")}
        self.latest = {s:_quote(s,True) for s in "ABCD"}
        self.state = _state()
        def load(symbol, interval, root, *, as_of):
            return (self.latest if instant(as_of)>=instant(AFTER) else self.prior)[symbol]
        def apply(mock):
            mock.start()
            self.addCleanup(mock.stop)
        for obj in (fw,log,dc,probe):
            apply(patch.object(obj,"timestamp",side_effect=lambda:self.now))
        apply(patch.object(market_feed,"load_latest",side_effect=load))
        apply(patch.object(replay,"restore",return_value=self.state))
        plan = dict(prices=root,plan=dict(market="SPY",list_version="test"))
        apply(patch.object(fw,"load_plan",return_value=plan))
        apply(patch.object(fw,"_venues",return_value=dict.fromkeys("ABCD","NYSE")))
        apply(patch.object(fw,"_screen",return_value=dict(status="screened",issues=[])))
        confirmation = fw.capture_controls(self.book,self.seals,anchor=log.create(self.book),
            path=root/"plan",pin="1"*64,target="2026-12-23",calendar_available_at=CAL)
        self.args = dict(book=self.book,seals=self.seals,prices=root,history={},
                         summary_pin="b"*64,confirmation=confirmation,anchor=confirmation["anchor"])

    def capture(self):
        return probe.capture(self.output,**self.args)

    def mature(self):
        self.now = AFTER
        receipt = fw.reconcile_controls(self.book,self.seals,**{k:self.args[k]
                                               for k in ("prices","anchor","confirmation")})
        self.args["anchor"] = receipt["anchor"]
        return receipt

    def test_real_chain_exclusive_capture_matched_outcome(self):
        receipt = self.capture()
        question = probe.verify(self.output,witness=receipt,**self.args)
        self.assertEqual(question["feature"],dict.fromkeys("ABCD",log_bps(22,23)))
        self.assertEqual(question["age"],82)
        self.assertEqual(question["lag_session"],"2026-12-22")
        self.assertNotIn("alpha",question["points"]["A"])
        self.assertIs(question["eligible"],False)
        with self.assertRaises(ValueError):
            self.capture()
        with self.assertRaises(ValueError):
            probe.settle(self.output,witness=receipt,outcome_confirmation=None,**self.args)
        outcome = self.mature()
        score = probe.settle(self.output,witness=receipt,outcome_confirmation=outcome,**self.args)
        self.assertAlmostEqual(score["scores"]["zero"]["abs_sum"],4*log_bps(23,24))
        self.assertEqual(score["n"],4)
        self.assertEqual(score["day_credit"],0)
        self.assertFalse(score["release"])
        self.latest["B"]["bars"][1]["open"] += 1
        with self.assertRaises(ValueError):
            probe.settle(self.output,witness=receipt,outcome_confirmation=outcome,**self.args)

    def test_late_disk_completion_not_counted(self):
        receipt = self.capture()
        self.now = OPEN
        with self.assertRaises(ValueError):
            probe.verify(self.output,witness=dict(receipt,witnessed_at=OPEN),**self.args)

    def test_prewrite_clock_reversal_retains_unusable_orphan(self):
        end = "2026-12-23T09:29:59.999999-05:00"
        with patch.object(probe,"timestamp",side_effect=[BEFORE,end,BEFORE,BEFORE,BEFORE]):
            with self.assertRaisesRegex(ValueError,"PROBE_LATE"):
                self.capture()
        self.assertTrue((self.output/"question.json").is_file())
        self.assertFalse((self.output/"witness.json").exists())
        with self.assertRaisesRegex(ValueError,"PROBE_OCCUPIED"):
            self.capture()

    def test_new_witness_final_check_cannot_reach_open(self):
        end = "2026-12-23T09:29:59.999999-05:00"
        with patch.object(probe,"timestamp",side_effect=[BEFORE,BEFORE,BEFORE,end,OPEN]):
            with self.assertRaisesRegex(ValueError,"PROBE_LATE"):
                self.capture()
        self.assertTrue((self.output/"witness.json").is_file())
        with self.assertRaisesRegex(ValueError,"PROBE_OCCUPIED"):
            self.capture()

    def test_already_witnessed_record_stays_readable_after_open(self):
        witness = self.capture()
        self.now = AFTER
        self.assertEqual(probe.verify(self.output,witness=witness,**self.args)["at"],BEFORE)

    def test_witness_must_preserve_prewrite_sample(self):
        witness = self.capture()
        self.assertEqual(witness["write_at"],BEFORE)
        with self.assertRaises(ValueError):
            probe.verify(self.output,witness=dict(witness,write_at=OPEN),**self.args)
        with self.assertRaisesRegex(ValueError,"PROBE_LATE"):
            probe._window(dict(at=BEFORE,open_at=OPEN),
                          dict(witness,write_at="2026-12-23T08:31:00-05:00"),OPEN)

    def test_open_boundary_and_aged_fit(self):
        self.now = OPEN
        with self.assertRaises(ValueError):
            self.capture()
        self.now = BEFORE
        self.state["model"]["through"] = self.state["as_of"] = "2026-08-28"
        with self.assertRaises(ValueError):
            self.capture()
        self.assertFalse(list(self.output.iterdir()))

    def test_prior_raw_boundary_and_replaced_point(self):
        witness = self.capture()
        self.prior["A"]["bars"][-1]["open"] += 1
        with self.assertRaises(ValueError):
            probe.verify(self.output,witness=witness,**self.args)
        self.prior["A"]["bars"][-1]["open"] -= 1
        self.state["model"]["slope"]["signal"] = .2
        with self.assertRaises(ValueError):
            probe.verify(self.output,witness=witness,**self.args)

    def test_partial_outcome_and_timing(self):
        receipt = self.capture()
        self.latest["A"] = self.prior["A"]
        outcome = self.mature()
        with self.assertRaises(ValueError):
            probe.settle(self.output,witness=receipt,outcome_confirmation=outcome,**self.args)
