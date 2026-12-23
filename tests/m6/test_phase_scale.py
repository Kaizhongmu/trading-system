"""Boundary fixtures only for HIST-27. No archived price material."""
from copy import deepcopy
from datetime import date, timedelta
from math import sqrt
from unittest import TestCase

from trading_system import midquote_fit, phase_metrics as book, phase_replay as run
from trading_system import phase_scale as phase, run_policy, slots
from trading_system.core import digest,canonical,instant
from trading_system.trading_clock import calendar_rows


def _source(day,n):
    out = []
    for j,k in enumerate(phase.STEPS[:n]):
        start = instant(day["open_at"])+timedelta(seconds=5*k)
        out.append(dict(step=k,start=start.isoformat(),end=(start+slots.HORIZON).isoformat(),
                        sides={"with":[.1,2.]}))
    return out


def _data(count,scale=1):
    start = date(2024,5,1)
    cells = [[0,0.] for _ in range(9)]
    for b,s in enumerate(phase.SIZES):
        cells[3*b+1] = [s,s*scale]
    return [dict(day=(start+timedelta(days=i)).isoformat(),cells=deepcopy(cells),
                 sigma=[2.]*len(phase.STEPS)) for i in range(count)]


class Calibration(TestCase):
    def setUp(self):
        self.day, = calendar_rows(date(2025,1,7),date(2025,1,7),available_at="2025-01-01T09:00:00-05:00")
        self.settings = run_policy.overlay()
        self.model = phase.fit(_data(60,1.5))
        self.bank = {"primary":{}}
        self.forecast = _source(self.day,len(phase.STEPS))

    def issue(self,n=177):
        return phase.freeze(self.day,self.model["through"],self.forecast[:n],
                            self.model,self.bank,self.settings)

    def test_shape_mass_and_boundaries(self):
        self.assertEqual(phase.SIZES,(29,120,28))
        self.assertEqual([phase._cell(i,1.,1.) for i in (28,29,148,149,176)],[1,4,4,7,7])
        self.assertEqual([phase._cell(0,x,1.) for x in (.79,.8,1.25,1.26)],[0,1,1,2])
        first = self.issue(1)[0]
        self.assertAlmostEqual(first["sd"]["primary"],2*sqrt(120/90))
        self.assertEqual(first["sd"]["base"],2.)
        self.assertGreater(first["sd"]["fast"],first["sd"]["slow"])
        self.assertIsNone(first["aci"])
        self.assertEqual(self.model["table"][2]["primary"],1.)
        self.assertEqual(phase.fit(_data(60,36))["table"][1]["primary"],1.25)
        self.assertEqual(phase.fit(_data(60,0))["table"][1]["primary"],.8)

    def test_window_gap_and_reference(self):
        self.assertFalse(phase.fit(_data(59))["active"])
        rows = _data(80)
        for r in rows[-11:]:
            r.update(sigma=None,cells=None)
        self.assertFalse(phase.fit(rows)["active"])
        rows[-1].update(sigma=[2.]*177)
        self.assertTrue(phase.fit(rows)["active"])
        rows[-1]["sigma"][0] = 4.
        self.assertGreater(phase.fit(rows)["ref"][0],2.)
        self.assertAlmostEqual(phase.fit(rows)["ref"][1],2.)
        with self.assertRaises(ValueError):
            phase.fit(_data(121))
        with self.assertRaises(ValueError):
            phase.fit(rows[::-1])

    def test_model_clock_and_future_perturbation(self):
        expected = self.issue()
        self.forecast[1]["sides"]["with"][1] *= 9
        self.assertEqual(self.issue()[0],expected[0])
        self.assertNotEqual(self.issue()[1],expected[1])
        self.assertEqual(self.issue()[2:],expected[2:])
        bad = deepcopy(self.model)
        bad["table"][1]["base"] = 9
        with self.assertRaisesRegex(ValueError,"PHASE_VERSION"):
            phase.freeze(self.day,bad["through"],self.forecast,bad,self.bank,self.settings)
        self.forecast[1]["end"] = self.forecast[2]["end"]
        with self.assertRaisesRegex(ValueError,"PHASE_CLOCK"):
            self.issue()

    def test_feedback_and_partial_day(self):
        points = self.issue()
        seal = digest(canonical(points))
        rewards = {k:dict(y=2.,scores={"with":midquote_fit._side(2.,(.1,2.))}) for k in phase.STEPS}
        def close(full):
            return phase.settle("2025-01-07",self.forecast,points,seal,self.model,rewards,full)
        observed,row = close(True)
        self.assertEqual(len(row["feedback"]),177)
        self.assertAlmostEqual(row["cells"][1][1],29*(1.9/2.)**2)
        del rewards[phase.STEPS[-1]]
        with self.assertRaisesRegex(ValueError,"PHASE_FULL"):
            close(True)
        observed,row = close(False)
        self.assertEqual(len(observed),176)
        self.assertIsNone(row["cells"])
        self.assertIsNone(row["sigma"])
        self.assertFalse(row["feedback"])
        self.assertEqual(book.grade(points,observed)["all"]["missing"],1)
        points[0]["mu"] -= 1.
        with self.assertRaisesRegex(ValueError,"PHASE_SEAL"):
            close(False)

    def test_rolling_origin_and_one_day_gap(self):
        market = [s for s in calendar_rows(date(2025,1,2),date(2025,8,1),
                  available_at="2025-01-01T11:00:00-05:00") if s["open_at"]]
        history,queue = [],{}
        for i,session in enumerate(market):
            phase.advance(i,market,queue,history,self.bank,self.settings)
            run._window(i,market,history)
            day = session["session_date"]
            queue[day] = dict(day=day,sigma=None,cells=None,feedback={})
            if i>=2:
                self.assertEqual(history[-1]["day"],market[i-2]["session_date"])
        self.assertEqual(len(history),120)
        with self.assertRaisesRegex(ValueError,"PHASE_PREFIX"):
            run._window(len(market)-1,market,history[1:])

    def test_complete_only_matures_intervals(self):
        rows = [s for s in calendar_rows(date(2025,1,2),date(2025,10,1),
                available_at="2025-01-01T11:00:00-05:00") if s["open_at"]]
        history,queue = [],{}
        portion = _data(1)[0]
        for i,session in enumerate(rows[:122]):
            phase.advance(i,rows,queue,history,self.bank,self.settings)
            day = session["session_date"]
            labels = {str(s):dict(error_bps=.5,hits=None) for s in phase.STEPS}
            queue[day] = dict(portion,day=day,feedback=labels)
            if i>1:
                self.assertEqual(len(self.bank["primary"]["384"]["errors"]),i-1)
        self.assertEqual(set(self.issue(1)[0]["aci"]),{"80","90"})

    def test_known_bad_versions_and_partial_shapes(self):
        data = _data(60)
        data[-1]["cells"][0][0] = True
        with self.assertRaisesRegex(ValueError,"PHASE_COUNTS"):
            phase.fit(data)
        self.forecast[0]["step"] += 24
        with self.assertRaisesRegex(ValueError,"PHASE_CLOCK"):
            self.issue()
        self.assertEqual(book.grade([],{})["six"]["n"],0)
