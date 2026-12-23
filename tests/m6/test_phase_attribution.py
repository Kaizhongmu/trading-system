"""Independent algebra and timing checks. Fixtures are test-only."""
from copy import deepcopy
from math import log
from unittest import TestCase

from trading_system import phase_attribution as diag, phase_metrics, phase_scale


def inputs(n, y=2.):
    steps = phase_scale.STEPS[:n]
    points = [dict(step=s, cell=3*phase_scale.BLOCKS[j]+j%3, mu=1.,
                   sd=dict(dict.fromkeys(phase_scale.ARMS, 2.), base=1.), aci=None)
              for j, s in enumerate(steps)]
    return points, dict.fromkeys(steps, y)


def split(p, labels):
    return diag.split(p, labels, phase_metrics.grade(p, labels))


class Tests(TestCase):
    def test_gaussian_terms(self):
        p, y = inputs(1)
        r = split(p, y)["all"]["total"]
        self.assertEqual((r["hits"], r["votes"]), (1, 1))
        self.assertAlmostEqual(r["mean"], .375)
        self.assertAlmostEqual(r["scale"], log(.5)+.375)
        self.assertEqual((r["aligned"],r["opposed"],r["penalty"]), (.5,0.,.125))

    def test_zero_target_and_zero_forecast(self):
        p, y = inputs(2, 0.)
        p[0]["mu"] = 0.
        y[p[0]["step"]] = 3.
        r = split(p, y)["all"]["total"]
        self.assertEqual((r["n"], r["hits"], r["votes"]), (2, 0, 0))
        self.assertEqual(r["mean"], -.0625)

    def test_original_grid_with_missing_positions(self):
        p, y = inputs(7)
        del y[p[0]["step"]], y[p[4]["step"]]
        r = split(p, y)
        self.assertEqual((r["all"]["total"]["n"], r["six"]["total"]["n"]), (5,2))
        self.assertEqual((r["six"]["cells"][0]["issued"],r["six"]["cells"][0]["n"]), (3,2))
        self.assertEqual(r["six"]["cells"][1]["mean"], 0.)
        self.assertAlmostEqual(r["all"]["cells"][0]["mean"], .375*2/5)

    def test_days_not_slots_and_empties(self):
        p, y = inputs(1, -2.)
        q, v = inputs(3)
        blank = split(p, {})
        self.assertIsNone(blank["all"]["total"]["mean"])
        self.assertEqual(diag._pool([])["six"]["days"],0)
        run = diag._pool([split(p, y), split(q, v), blank])["all"]
        self.assertEqual((run["days"],run["total"]["n"],run["total"]["issued"]), (2,4,5))
        self.assertAlmostEqual(run["total"]["opposed"], -.25)
        self.assertAlmostEqual(run["total"]["aligned"], .25)
        self.assertAlmostEqual(run["total"]["mean"], -.125)
        self.assertAlmostEqual(run["cells"][1]["mean"], .375/6)
        self.assertEqual(run["cells"][0]["issued"], 3)

    def test_clock_and_flipped_outcome(self):
        p, y = inputs(4)
        record = phase_metrics.grade(p,y)
        p[0]["cell"] = 3
        with self.assertRaisesRegex(ValueError, "ATTRIBUTION_TIME"):
            diag.split(p,y,record)
        p[0]["cell"] = 0
        y[p[0]["step"]] = 4.
        with self.assertRaisesRegex(ValueError, "ATTRIBUTION_MISMATCH"):
            diag.split(p,y,record)

    def test_sealed_controls(self):
        p, y = inputs(1)
        result = phase_metrics.grade(p,y)
        for key in ("base", "zero"):
            alt = deepcopy(result)
            alt["six"]["side"][key]["log_score"] += .01
            with self.assertRaisesRegex(ValueError, "ATTRIBUTION_MISMATCH"):
                diag.split(p,y,alt)
        result["all"]["n"] = True
        with self.assertRaisesRegex(ValueError, "ATTRIBUTION_COUNTS"):
            diag.split(p,y,result)
        p[0]["sd"]["zero"] += .01
        with self.assertRaisesRegex(ValueError, "PHASE_SCALE"):
            diag.split(p,y,result)

    def test_boundaries(self):
        p, y = inputs(len(phase_scale.STEPS))
        r = split(p,y)["all"]["cells"]
        self.assertEqual(tuple(sum(b["n"] for b in r[i:i+3]) for i in (0,3,6)), (29,120,28))
        for key in ("scale", "mean"):
            self.assertAlmostEqual(sum(c[key] for c in r), split(p,y)["all"]["total"][key])
