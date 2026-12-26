"""Synthetic unit inputs only. Never delivered to a journal or feed."""
from copy import deepcopy
from datetime import date, timedelta
from math import erfc, expm1, sqrt
from unittest import TestCase

from trading_system.core import canonical, decode, instant
from trading_system.observations import log_bps
from trading_system.runtime import book, signal
from trading_system.runtime.signal_factors import pin
from trading_system.runtime.signal_kernel import estimate, window
from trading_system.slots import MINUTE
from trading_system.trading_clock import calendar_rows


def calendar():
    return calendar_rows(date(2026,11,2),date(2026,12,29),available_at="2025-01-01T00:00:00Z")


def prior(day, duration, width, *, mu=50, sigma=100):
    return dict(version="fixture-prior", target=day, symbol="TEST",
                mu_id=mu, sigma_day=sigma, shares=[width/duration]*(duration//width),
                regime={"trend":.6,"range":.3,"event":.1}, q_sigma=.4,
                beta_market=1.5,beta_sector=.5,gaps=[])


def minutes(session, size, *, offset=0):
    opening = instant(session["open_at"])
    data = {}
    for index,symbol in enumerate(("TEST","MKT","SEC")):
        series = []
        for i in range(size):
            start = opening+i*MINUTE
            price = 100 + ((i+offset) % (7+index))*.025
            series.append(dict(start=start.isoformat(),end=(start+MINUTE).isoformat(),
                               available_at=(start+MINUTE+timedelta(seconds=1)).isoformat(),
                               open=price-.01,close=price,high=price+.02,low=price-.03,
                               vwap=price,volume=100+i,source="unit-"+symbol,symbol=symbol))
        data[symbol] = series
    return data


class Signal(TestCase):
    def setUp(self):
        self.cal = calendar()
        self.session = next(s for s in self.cal if s["session_date"]=="2026-12-21")
        self.settings = book.selection("TEST","MKT","SEC")
        self.card = prior("2026-12-21",390,2)
        self.model = signal.train(settings=self.settings,at="2026-12-20T23:59:00-05:00",
                                  samples=[],calendar=self.cal,previous=None,mode="fixture",
                                  weekly=True,candidates=[])
        self.open = instant(self.session["open_at"])
        self.data = minutes(self.session, 2)
        self.at = (self.open+2*MINUTE+timedelta(seconds=8)).isoformat()

    def context(self):
        return dict(at=self.at,settings=self.settings,session=self.session,
                    model=self.model,card=self.card)

    def features(self):
        return signal.features(minutes=self.data,**self.context())

    def predict(self, f=None, slot=0, **kw):
        f = self.features() if f is None else f
        return signal.predict(features=f,slot=slot,**self.context(),**kw)

    def test_cold_frozen_and_restored(self):
        self.model = decode(canonical(self.model))
        f = self.features()
        self.assertFalse(f["gaps"])
        self.assertNotIn("actual_bps",f)
        result = self.predict(decode(canonical(f)))
        self.assertEqual(result["status"],"RESEARCH_DRIFT")
        expected = (50-log_bps(99.99,100.025))*3/194
        self.assertAlmostEqual(result["drift"],expected)
        self.assertAlmostEqual(result["sigma_bps"],100*sqrt(3/195))
        self.assertAlmostEqual(result["percent"],100*expm1(expected/10000))
        self.assertAlmostEqual(result["p_up"],erfc(-expected/result["sigma_bps"]/sqrt(2))/2)
        self.assertEqual(instant(result["horizon_end"]),self.open+8*MINUTE)
        self.assertEqual(result["cost"]["outcome"],"UNKNOWN")
        self.assertEqual(result["direction"],"NONE")
        self.assertIsNone(result["controls"]["ofi"])
        self.assertAlmostEqual(result["controls"]["market"],1.5*log_bps(99.99,100.025))
        self.assertEqual(result["controls"]["zero"],0.)
        self.assertFalse(result["published"] or result["orders"])
        self.assertEqual(self.predict(f),result)

    def test_future_unknown_reordered_duplicate_and_halt(self):
        original = deepcopy(self.data)
        for problem in ("future","unknown","duplicate","halt","identity","reverse","no_market"):
            with self.subTest(problem=problem):
                self.data = deepcopy(original)
                rows = self.data["TEST"]
                if problem == "future":
                    rows.extend(minutes(self.session,3)["TEST"][-1:])
                elif problem == "unknown":
                    rows[-1]["available_at"] = (instant(self.at)+timedelta(seconds=1)).isoformat()
                elif problem == "duplicate":
                    rows[1] = rows[0]
                elif problem == "halt":
                    rows[-1]["halt_status"] = "halted"
                elif problem == "identity":
                    rows[-1]["symbol"] = "OTHER"
                elif problem == "reverse":
                    rows.reverse()
                else:
                    del self.data["MKT"]
                f = self.features()
                self.assertTrue(f["gaps"])
                self.assertEqual(f["quality"]["global_stop"],problem=="no_market")
                p = self.predict(f)
                self.assertIsNone(p["mean_bps"])
                self.assertFalse(p["contributions"])

    def test_deadlines_and_session_end(self):
        self.at = (self.open+2*MINUTE+timedelta(seconds=10)).isoformat()
        f = self.features()
        self.assertIsNotNone(self.predict(f)["mean_bps"])
        self.at = (instant(self.at)+timedelta(microseconds=1)).isoformat()
        self.assertEqual(self.predict(f)["gaps"],["SLOT_STOP"])
        self.at = (self.open+2*MINUTE+timedelta(seconds=20)).isoformat()
        self.assertEqual(self.predict(f)["gaps"],["SLOT_CANCEL"])
        self.at = (self.open+386*MINUTE).isoformat()
        self.assertEqual(self.predict(f)["gaps"],["INCOMPLETE_HORIZON"])

    def test_cannot_swap_inputs_or_models_after_freeze(self):
        f = self.features()
        for test in ("prior","feature","digest","slot","wrong_session","intraday"):
            with self.subTest(test=test):
                card, model, feat = map(deepcopy,(self.card,self.model,f))
                args = dict(self.context(),card=card,model=model,features=feat,slot=0)
                if test=="prior":
                    card["mu_id"] = 40
                elif test=="feature":
                    feat["raw"]["market_bps"] = 999
                elif test=="digest":
                    model["regimes"] = {"trend":{}}
                elif test=="slot":
                    args["slot"] = 1
                elif test=="wrong_session":
                    args["session"] = dict(self.session,session_date="2026-12-22")
                elif test=="intraday":
                    model["fit_at"] = self.at
                    del model["digest"]
                    model["digest"] = pin(model)
                self.assertIsNone(signal.predict(**args)["mean_bps"])

    def test_cost_boundaries_and_drift_clipping(self):
        self.card["mu_id"] = -1e6
        initial = self.predict()
        self.assertEqual(initial["mean_bps"],-.5*initial["sigma_bps"])
        last = self.data["TEST"][-1]
        last.update(spread_bps=abs(initial["mean_bps"]),slippage_bps=0)
        self.assertEqual(self.predict()["direction"],"NONE")
        last.update(spread_bps=.1,slippage_bps=.2)
        self.assertAlmostEqual(self.predict()["cost_bps"],.3)
        self.assertEqual(self.predict()["direction"],"DOWN")

    def test_true_flow_never_substitutes_a_proxy(self):
        for row in self.data["TEST"]:
            row.update(ofi=3,signed_method="tick_rule",signed_volume=-10)
        f = self.features()
        self.assertEqual(f["ofi_mode"],"TRUE_OFI")
        self.assertEqual(f["raw"]["ofi"],6.)
        self.data["TEST"][-1]["available_at"] = self.at
        f = self.features()
        self.assertEqual(f["ofi_mode"],"SIGNED_VOLUME_PROXY")
        self.assertIsNone(f["raw"]["ofi"])
        self.assertEqual(f["raw"]["signed_volume"],-20.)
        self.assertIsNone(self.predict(f)["controls"]["ofi"])
        del self.data["TEST"][0]["signed_method"]
        self.assertEqual(self.features()["ofi_mode"],"MISSING")

    def test_longer_windows_restart_at_halt(self):
        self.data = minutes(self.session,32)
        self.at = (self.open+32*MINUTE+timedelta(seconds=2)).isoformat()
        full = self.features()
        self.assertIsNotNone(full["raw"]["momentum_30m"])
        self.assertIn("c12_close_pos",full["raw"])
        self.assertIsNotNone(full["raw"]["vwap_distance"])
        self.data["TEST"][28]["halt_status"] = "halted"
        self.data["TEST"][29]["halt_status"] = "resumed"
        tail = self.features()
        self.assertEqual(tail["quality"]["restart_minute"],30)
        self.assertIsNone(tail["raw"]["vwap_distance"])
        self.assertIsNone(tail["raw"]["momentum_5m"])
        self.assertNotIn("c12_close_pos",tail["raw"])

    def test_slot_width_and_short_day(self):
        for width in (1,2,3,6):
            self.session = next(s for s in self.cal if s["session_date"]=="2026-12-24")
            self.settings["minutes"] = width
            self.model = signal.train(settings=self.settings,at="2026-12-23T23:59:00-05:00",
                                      samples=[],calendar=self.cal,previous=None,
                                      weekly=False,candidates=[])
            self.card = prior("2026-12-24",210,width)
            self.data = minutes(self.session,204)
            self.at = (instant(self.session["open_at"])+204*MINUTE+timedelta(seconds=5)).isoformat()
            result = self.predict(slot=204//width-1)
            self.assertAlmostEqual(result["sigma_bps"],100*sqrt(6/210))
            self.assertEqual(instant(result["horizon_end"]),instant(self.session["close_at"]))
            self.assertLessEqual(abs(result["drift"]),.5*result["sigma_bps"])

    def test_probability_mixture_and_event_gate(self):
        win = window(self.card,0,self.open+2*MINUTE,390,2)
        fit = dict(regimes=dict(trend={"x":4},range={"x":1},event={"x":-2}),
                   gate=dict(event=.6,trend_strong=1.5))
        result = estimate(win,self.card,50,{"x":2},fit)
        self.assertAlmostEqual(result["mean_bps"],7.5)
        self.assertAlmostEqual(result["g_equal_one"],5.)
        event = estimate(win,self.card,50,{"x":2},fit,major=True)
        self.assertAlmostEqual(event["mean_bps"],3.)
        self.card["q_sigma"] = None
        self.assertAlmostEqual(estimate(win,self.card,50,{"x":2},fit)["mean_bps"],5.)
