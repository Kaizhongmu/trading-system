"""Synthetic dense arithmetic independent of the paired fit and its fast residuals."""
from math import fsum, sqrt
from random import Random
from unittest import TestCase

from trading_system import history_fit as fit, replay_candidate as candidate
from trading_system.core import canonical


def reference(rows, flags=None, binary=True):
    points = ([r[3] for r in rows] if flags is None else
              [r[3] + (v,) for r, v in zip(rows, flags)])
    y = [r[4] for r in rows]
    n = len(rows)
    center = fsum(y)/n
    columns = list(zip(*points))
    means = [fsum(c)/n for c in columns]
    scales = [sqrt(fsum((v-m)**2 for v in c)/n) for c, m in zip(columns, means)]
    if binary and flags is not None:
        scales[-1] = 1.
    features = [[(v-m)/s for v in c] for c, m, s in zip(columns, means, scales)]
    gram = [[fsum(u*v for u, v in zip(a, b))/n + (fit._RIDGE if i == j else 0)
             for j, b in enumerate(features)] for i, a in enumerate(features)]
    rhs = [fsum(u*(v-center) for u, v in zip(c, y))/n for c in features]
    model = dict(features=list(fit._NAMES), means=means, scales=scales, ridge=fit._RIDGE,
                 intercept_bps=center, weights_bps=fit._solve(gram, rhs))
    if flags is None:
        model["zero_sigma_bps"] = sqrt(fsum(v*v for v in y)/n)
    else:
        model["features"].append("test")
    model["sigma_bps"] = sqrt(fsum((v-fit._predict(model, x))**2 for x, v in zip(points, y))/n)
    return model


class PairedBytes(TestCase):
    def test_same_window_and_changed_observations(self):
        rng = Random(192)
        for scale in (1e-10, 1., 1e10):
            rows = [(i//3, i, 0, (rng.random()*scale, i % 7, rng.gauss(0, 3), i/11),
                     rng.gauss(0, 2)) for i in range(240)]
            base, terms = fit._fit_terms(rows)
            self.assertEqual(canonical(base), canonical(reference(rows)))
            for binary in (True, False):
                flags = [(i % 2) - ((i % 7)/13) for i in range(len(rows))]
                before = canonical(base)
                for delta in (0, .125):
                    flags[-1] += delta
                    expected = canonical((base, reference(rows, flags, binary)))
                    regular = candidate.add_column(rows, base, flags, "test", binary=binary)
                    paired = candidate._extend(rows, base, flags, "test", binary=binary, terms=terms)
                    self.assertEqual(canonical(regular), expected)
                    self.assertEqual(canonical(paired), expected)
                self.assertEqual(before, canonical(base))
            for other, model in ((list(rows), base), (rows, dict(base))):
                with self.assertRaisesRegex(ValueError, "FIT_PAIR"):
                    candidate._extend(other, model, flags, "test", binary=True, terms=terms)
            with self.assertRaisesRegex(ValueError, "IDEA_SCALE"):
                candidate._extend(rows, base, [1.]*len(rows), "test", binary=True, terms=terms)

    def test_multiply_before_dividing_and_preserve_fsum(self):
        for width in (3, 4, 5):
            model = dict(intercept_bps=0., means=[0.]*width,
                         scales=[1., 5., 1.] + [1.]*(width-3),
                         weights_bps=[1., .1, 1.] + [0.]*(width-3))
            x = (1e20, 3., -1e20) + (0.,)*(width-3)
            y = fit._predict(model, x)
            self.assertEqual(y, .1*3/5)
            self.assertNotEqual(y, .1*(3/5))
            self.assertEqual(fit._sigma(model, [(0, 0, 0, x, y)], [x]), 0.)
