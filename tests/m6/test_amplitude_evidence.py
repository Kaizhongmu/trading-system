"""Paired replay evidence tests. No external data or network."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system import amplitude as fit, amplitude_replay as replay
from trading_system.core import canonical, digest
from trading_system.shadow_exchange import store_new


class Evidence(TestCase):
    def test_origin_checksum_and_end_link(self):
        with TemporaryDirectory() as name:
            root = Path(name).resolve()
            day = "2026-01-05"
            item = dict(day=day,points=[1],price="a",seal=digest(canonical([1])))
            issued = store_new(root/(day+".issue.json"),canonical(item))
            self.assertEqual(replay._open(root, day, issued), item)
            price = store_new(root/(day+".price"),canonical(dict(day=day,actual_bps=[.1],issue="b")))
            close = store_new(root/(day+".close.json"),canonical(dict(day=day,issue=issued,price=price)))
            other = root/"prices"
            other.mkdir(mode=0o700)
            store_new(other/(day+".close.json"),(root/(day+".price")).read_bytes())
            with self.assertRaisesRegex(ValueError,"AMP_PRICE"):
                replay._close(root,other,day,close,issued,item)
            with self.assertRaisesRegex(ValueError,"AMP_CLOSE"):
                replay._close(root,other,day,close,"another",item)

    def test_label_must_be_within_issued_support(self):
        state = fit.fit([])
        with self.assertRaisesRegex(ValueError,"AMP_LABELS"):
            fit.settle([],[],digest(canonical([])),state,[1.],False,{})

    def test_weekend_does_not_identify_trading_sessions(self):
        def day(d):
            return dict(session_date=d,open_at=d+"T09:30:00-05:00",close_at=d+"T16:00:00-05:00")
        schedule = [day(d) for d in ("2026-01-02","2026-01-05","2026-01-06")]
        bank = {"2026-01-02":dict(moment=[.2,1.],feedback={}),
                "2026-01-05":dict(moment=[1.,1.],feedback={})}
        history = []
        self.assertTrue(fit.advance(2,schedule,history,bank,{},{}))
        self.assertEqual(history,[dict(day="2026-01-02",moment=[.2,1.])])
        self.assertEqual(list(bank),["2026-01-05"])

    def test_role_contract(self):
        root = Path(__file__).resolve().parents[2]
        policy = (root/"AGENTS.md").read_text()
        self.assertIn("LIVE-01.37 · S95–S97",policy)
        for role in ("training_agent","learning_agent","professional_supervisor","leakage_audit"):
            text = (root/".codex"/"agents"/(role+".toml")).read_text()
            self.assertEqual(text.count("LIVE-01.37 · "),1)
            self.assertLess(text.index("只收尾并通知 Mu。"),text.index("LIVE-01.37 · "))
            self.assertIn("milestones/M6/amplitude.md",text)
