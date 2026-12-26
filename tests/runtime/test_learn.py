"""Synthetic nightly records, never fed into an application book."""
from datetime import date
from unittest import TestCase

from trading_system.core import canonical, decode, instant
from trading_system.runtime import book, signal
from trading_system.runtime.signal_factors import pin
from trading_system.runtime.signal_training import folds
from trading_system.slots import MINUTE
from trading_system.trading_clock import calendar_rows


def evidence(factor="c2_marubozu"):
    return dict(factor=factor, work="Synthetic hypothesis", year=2025, chapter_or_page="Test 1",
                applicability="Unit test only", first_known_at="2025-01-03T12:00:00Z",
                verified_at="2025-01-03T13:00:00Z",verified_ref="test-check", evidence_key="proof-1",
                applicability_checked=True, qualitative=True)


def create_calendar():
    return calendar_rows(date(2025,1,1),date(2026,12,29),available_at="2024-12-30T00:00:00Z")


def training_samples(cal, settings):
    """A compact 24-day training ledger, distinct from the raw-minute tests."""
    result = []
    width = settings["minutes"]
    for j,s in enumerate(cal):
        day = s["session_date"]
        start = instant(s["open_at"])
        duration = (instant(s["close_at"])-start)//MINUTE
        card = dict(version="fixture/"+day, target=day, symbol="TEST", mu_id=0., sigma_day=100.,
                    shares=[width/duration]*(duration//width),
                    regime={"trend":.6,"range":.3,"event":.1},q_sigma=.4,
                    beta_market=1.,beta_sector=0.,gaps=[])
        for i in range((duration-6)//width):
            t = start+(i+1)*width*MINUTE
            raw = dict(c2_upper_long=(i+j)%3==0, c2_lower_long=(i+j)%2==0,
                       c2_doji_body_ratio=(i+j)%4==0, volume=10+i+j, market_bps=.1,
                       ofi=None)
            f = dict(slot=i,day=day,scope=["TEST","MKT","SEC",width,"D249-297/LIVE-01/1"],
                     duration=duration,slot_end=t.isoformat(),available_at=t.isoformat(),
                     card_digest=pin(card),raw=raw,gaps=[],quality=dict(restart_minute=0),
                     r_sofar_bps=.01,ofi_mode="MISSING",cost_bps=None)
            f["digest"] = pin(f)
            result.append(dict(day=day,slot=i,features=f,card=card,actual_bps=(1 if (i+j)%3 else -1),
                               cost_bps=None,matured_at=(t+6*MINUTE).isoformat()))
    return result


class Learning(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cal = create_calendar()
        cls.sessions = [r for r in cls.cal if r["open_at"]]
        cls.settings = book.selection("TEST","MKT","SEC",minutes=6)

    def propose(self, sources, old=None, day="2026-12-21"):
        return signal.propose(settings=self.settings,at=day+"T23:59:00-05:00",
                              previous=old,calendar=self.cal,sources=sources)

    def train(self, *, samples=(), previous=None, candidates=(), day="2026-12-21",weekly=True):
        return signal.train(settings=self.settings,at=day+"T23:59:00-05:00",calendar=self.cal,
                            previous=previous,weekly=weekly,samples=samples,candidates=candidates,
                            mode="fixture")

    def test_sources_cutoff_dedup_limit_and_definition(self):
        bad = [None, {}, dict(evidence(),applicability_checked=False),
               dict(evidence(),verified_at="2026-12-22T23:59:00-05:00"),
               dict(evidence(),chapter_or_page=" ")]
        self.assertEqual(self.propose(bad),[])
        sources = [evidence(x) for x in ("c2_marubozu","c2_marubozu","c2_spinning_top",
                                         "momentum_5m_x_volume_ratio","gate_lookup")]
        cards = self.propose(bad+sources)
        self.assertEqual(len(cards),3)
        self.assertEqual(len({c["rule_key"] for c in cards}),3)
        self.assertEqual(cards[0]["thresholds"]["central"],"0.90")
        model = self.train(candidates=cards)
        self.assertIn("S31_S34_WARMUP",model["candidate_decisions"][0]["reasons"])
        self.assertFalse(model["active"] or model["shadow"])
        cards[0]["formula"] = "0"
        altered = self.train(candidates=cards)
        self.assertEqual(altered["candidate_decisions"][0]["status"],"REJECTED")

    def test_cooldown_crosses_holidays_and_new_source_must_be_new(self):
        dates = [x["session_date"] for x in self.sessions if x["session_date"]<="2026-12-21"]
        card, = self.propose([evidence()])
        prior = self.train(day=dates[-21])
        prior["rejections"] = [dict(session=dates[-21],identity=card["candidate_id"],
                                    rule_key=card["rule_key"],evidence_keys=["proof-1"],
                                    rejected_at=dates[-21]+"T23:59:00-05:00")]
        self.assertEqual(self.propose([evidence()],prior),[])
        self.assertEqual(self.propose([dict(evidence(),evidence_key="renamed")],prior),[])
        new = dict(evidence(),evidence_key="proof-2",first_known_at="2026-12-21T19:00:00Z",
                   verified_at="2026-12-21T20:00:00Z")
        self.assertEqual(len(self.propose([new],prior)),1)
        self.assertEqual(len(self.propose([evidence()],prior,"2026-12-22")),1)

    def test_weekly_refit_is_purged_and_persistent(self):
        dates = [d for d in self.sessions if d["session_date"] <= "2026-12-21" and
                 d["session_type"]=="regular"][-24:]
        rows = training_samples(dates,self.settings)
        model = self.train(samples=rows)
        self.assertTrue(model["training"]["refit"],model["training"]["exclusions"])
        self.assertEqual(set(model["regimes"]),{"trend","range","event"})
        self.assertEqual(model["study"]["last_day"],dates[-2]["session_date"])
        self.assertIn("NO_VALIDATED_MODEL",model["gaps"])
        self.assertIsNone(model["active"])
        self.assertFalse(model["training"]["live_day_credit"])
        self.assertEqual(model,decode(canonical(model)))
        original = pin(model)
        rows[-1]["actual_bps"] = 777
        changed = self.train(samples=rows)
        self.assertEqual(model["version"],changed["version"])
        retained = self.train(samples=rows,previous=model,weekly=False,day="2026-12-22")
        self.assertEqual(retained["version"],model["version"])
        self.assertEqual(pin(model),original)
        self.assertFalse(retained["training"]["refit"])
        self.assertNotIn("actual_bps",canonical(model).decode())
        self.assertNotIn("features",canonical(model).decode())

    def test_missing_or_unmatured_labels_do_not_become_a_day(self):
        dates = [d for d in self.sessions if d["session_date"] <= "2026-12-21"][-2:]
        rows = training_samples(dates,self.settings)
        self.assertEqual(self.train(samples=rows)["training"]["complete_sessions"],2)
        for row in [dict(rows[0],matured_at="2026-12-23T00:00:00Z"),
                    dict(rows[0],actual_bps=None), dict(rows[0],matured_at=None),
                    dict(rows[0],cost_bps=False),dict(rows[0],slot=False)]:
            model = self.train(samples=[row,*rows[1:]])
            self.assertEqual(model["training"]["complete_sessions"],1)
            self.assertTrue(model["training"]["exclusions"])
        duplicate = self.train(samples=[rows[0],*rows])
        self.assertEqual(duplicate["training"]["complete_sessions"],1)
        self.assertIn("DUPLICATE_OR_UNORDERED",duplicate["training"]["exclusions"])

    def test_cannot_fit_intraday_or_cross_environments(self):
        args = dict(settings=self.settings,samples=[],previous=None,weekly=True,
                    candidates=[],calendar=self.cal)
        with self.assertRaisesRegex(ValueError,"NO_INTRADAY_FIT"):
            signal.train(**args,at="2026-12-21T10:30:00-05:00")
        args["previous"] = self.train()
        with self.assertRaisesRegex(ValueError,"CROSS_ENVIRONMENT_MODEL"):
            signal.train(**args,at="2026-12-22T23:59:00-05:00",mode="local")

    def test_exact_walk_forward_boundaries(self):
        days = {d["session_date"]:d for d in self.sessions[:273]}
        panel = {}
        for name,row in days.items():
            t = instant(row["open_at"])+2*MINUTE
            panel[name] = [dict(slot=0,end=t,ready=t+6*MINUTE)]
        panel[list(days)[0]][0]["ready"] = instant(days[list(days)[253]]["open_at"])
        first, second = folds(panel,days)
        self.assertEqual(len(first["train_keys"]),251)
        self.assertEqual(first["deferred"],1)
        self.assertEqual(first["embargoed"],1)
        self.assertEqual(first["test_dates"],list(days)[253:263])
        self.assertEqual(second["test_dates"],list(days)[263:273])
        self.assertFalse(set(first["test_dates"]).intersection(second["test_dates"]))
