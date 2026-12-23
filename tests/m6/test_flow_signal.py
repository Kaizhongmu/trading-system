"""Synthetic interval arithmetic only. No source files or market access."""
from math import fsum, inf, nan
from random import Random
from unittest import TestCase

from trading_system.flow_signal import signal


def point(net=1., total=10., unsigned=0., n=1):
    return dict(signed_volume=net, trading_volume=total, midpoint_volume=unsigned, n_trades=n)


class FlowSignal(TestCase):
    def test_slot_edges_and_prefix(self):
        rows = [point()] * 4680
        for size in (0, 383, 384, 407, 408, 4607, 4608, 4680):
            expected = {i: True for i in range(384, 4609, 24) if i <= size}
            stats = {"VALID_POSITIVE": len(expected)} if expected else {}
            self.assertEqual(signal(rows, [10.] * size), (expected, stats))
        self.assertEqual(signal(rows[:407], [10.] * 432),
                         ({384: True}, {"VALID_POSITIVE": 1, "TRUNCATED": 2}))

    def test_untouched_suffix_and_each_used_bucket_read_once(self):
        class Once(list):
            def __init__(self, values):
                super().__init__(values)
                self.next_index = 312

            def __getitem__(self, index):
                if index != self.next_index or index >= 432:
                    raise AssertionError("read outside closed windows or repeated access")
                self.next_index += 1
                return super().__getitem__(index)

        rows, prices = Once([point()] * 4680), Once([10.] * 455)
        self.assertEqual(signal(rows, prices)[0], {384: True, 408: True, 432: True})
        self.assertEqual((rows.next_index, prices.next_index), (432, 432))

    def test_empty_midpoint_and_cancellation(self):
        empty = point(None, 0., 0., 0)
        mid = [10.] * 384
        rows = [empty] * 383 + [point(0., 0., 0., 0)]
        self.assertEqual(signal(rows, mid), ({}, {"EMPTY": 1}))
        rows[-1] = point(0., 10., 10.)
        self.assertEqual(signal(rows, mid), ({}, {"MIDPOINT_ONLY": 1}))
        rows[-2] = point(-1.)
        self.assertEqual(signal(rows, mid), ({384: False}, {"VALID_NEGATIVE": 1}))
        rows[-3] = point(1.)
        self.assertEqual(signal(rows, mid), ({384: False}, {"VALID_ZERO": 1}))
        mid[-3] = 11.
        self.assertEqual(signal(rows, mid), ({384: True}, {"VALID_POSITIVE": 1}))

    def test_use_fsum_across_the_whole_window(self):
        rows = [point(None, 0., 0., 0)] * 384
        rows[312], rows[313], rows[383] = point(1e20, 1e20), point(1., 1.), point(-1e20, 1e20)
        self.assertEqual(signal(rows, [1.] * 384), ({384: True}, {"VALID_POSITIVE": 1}))

    def test_invalidity_expires_after_last_overlapping_window(self):
        bad = [None, {}, point(n=-1), point(n=1.), point(n=2**31), point(None),
               point(total=-1), point(unsigned=-1), point(unsigned=11), point(unsigned=10),
               point(0., 0., 0., 1), point(1., 0., 0., 0), point(0., 10., 0., 0),
               point(1e308), point(10**400)]
        for field in point():
            bad.append({k: v for k, v in point(None, 0., 0., 0).items() if k != field})
            for value in (True, False, "1", nan, inf, -inf):
                bad.append(dict(point(), **{field: value}))
        for invalid in bad:
            rows = [point()] * 480
            rows[384] = invalid
            with self.subTest(invalid=invalid):
                self.assertEqual(signal(rows, [10.] * 480),
                                 ({384: True, 480: True}, {"VALID_POSITIVE": 2, "INVALID": 3}))
        for price in (None, True, 0, -1., inf, nan):
            self.assertEqual(signal([point()] * 384, [10.] * 383 + [price]), ({}, {"INVALID": 1}))
        self.assertEqual(signal([point(total=1e308)] * 384, [10.] * 384),
                         ({}, {"OVERFLOW": 1}))

    def test_direct_reference_and_future_perturbation(self):
        rng = Random(31)
        mid = [rng.uniform(9., 10.) for _ in range(4680)]
        rows = [point(rng.choice((-1., 1.)), p) for p in mid]
        expected = {t: fsum(mid[i]*rows[i]["signed_volume"] for i in range(t-72, t)) > 0
                    for t in range(384, 4609, 24)}
        flags, diag = signal(rows, mid)
        self.assertEqual(flags, expected)
        self.assertEqual(sum(diag.values()), 177)
        rows[408:] = [None] * (len(rows)-408)
        mid[408:] = [nan] * (len(mid)-408)
        self.assertEqual(signal(rows, mid)[0], {t: expected[t] for t in (384, 408)})
