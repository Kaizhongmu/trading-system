"""Synthetic split-adjusted arithmetic only."""
import unittest
from datetime import datetime, timezone
from decimal import Decimal as D, localcontext
from math import fsum, log

from trading_system.core import ET, canonical
from trading_system.slots import MINUTE
from trading_system.split_windows import compare_day

OPEN = datetime(2024, 7, 9, 9, 30, tzinfo=ET)
SESSION = dict(exchange="NYSE", time_zone="America/New_York", session_date="2024-07-09",
               open_at=OPEN.isoformat(), close_at="2024-07-09T16:00:00-04:00",
               session_type="regular", previous_session="2024-07-08", next_session="2024-07-10",
               calendar_version="v", calendar_source_ref="c", available_at="2025-01-01T00:00:00Z")


def at(i):
    return OPEN + i * MINUTE


def sample(width):
    return {at(i): dict(open=D(100 + i), high=D(101 + i + width), low=D(99 + i),
                        close=D(100 + i + width), volume=D("1.25") * width)
            for i in range(0, 390, width)}


class Split(unittest.TestCase):
    def setUp(self):
        self.panels = {k: {"1min": sample(1), "5min": sample(5)} for k in "abcd"}
        self.one, self.five = self.panels["a"].values()

    def test_full(self):
        with localcontext() as ctx:
            ctx.prec = 2
            result = compare_day(self.panels, SESSION)
        canonical(result)
        self.assertEqual(result["effective_sessions"], 0)
        for name in ("training", "prediction", "point_in_time", "eligible"):
            self.assertIs(result[name], False)
        row = result["panels"]["a"]
        self.assertEqual(row["comparison"]["exact"], 78)
        rv = fsum((10000 * log((i + 5) / i)) ** 2 for i in range(100, 490, 5))
        self.assertAlmostEqual(result["joint"]["mean_rv_5min_bps2"], rv, places=6)
        self.assertEqual(row["rv_5min_bps2"], row["supplied_rv_5min_bps2"])
        self.assertEqual(result["joint"]["slots"], 192)
        self.assertAlmostEqual(result["joint"]["mean_latest_return_bps"], 10000 * log(490 / 484))
        self.assertEqual(row["latest"]["end_at"], at(384).isoformat())
        self.assertEqual(row["latest"]["label"]["horizon_end"], at(390).isoformat())
        bars = row["latest"]["features"]["periods"]
        self.assertEqual(bars["5"]["end_at"], at(380).isoformat())
        self.assertEqual(D(bars["2"]["volume"]), D("2.50"))
        self.assertIn("atr", bars["2"]["continuous"])

    def test_future_prices_excluded(self):
        before = compare_day(self.panels, SESSION)["panels"]["a"]["latest"]
        self.one[at(389)]["close"] = D(489)
        after = compare_day(self.panels, SESSION)["panels"]["a"]["latest"]
        self.assertEqual(before["features"], after["features"])
        self.assertNotEqual(before["label"], after["label"])

    def test_field_differences_and_independent_five(self):
        self.five[at(0)].update(volume=D("6.250000000000000000000001"), close=D(104))
        del self.five[at(5)]
        result = compare_day(self.panels, SESSION)
        self.assertIsNotNone(result["joint"])
        row = result["panels"]["a"]
        self.assertIsNone(row["supplied_rv_5min_bps2"])
        c = row["comparison"]
        self.assertEqual(c["exceptions"], {at(0).isoformat(): ["close", "volume"],
                                           at(5).isoformat(): ["missing_5min"]})
        self.assertEqual(c["fields"]["volume"], dict(exact=76, different=1, missing=1))
        self.assertEqual(c["fields"]["low"], dict(exact=77, different=0, missing=1))

    def test_gap_resets_and_stays_anchored(self):
        del self.one[at(381)]
        result = compare_day(self.panels, SESSION)
        self.assertIsNone(result["joint"])
        row = result["panels"]["a"]
        self.assertEqual(row["missing_1min"], [at(381).isoformat()])
        self.assertIsNone(row["rv_5min_bps2"])
        self.assertIsNotNone(row["supplied_rv_5min_bps2"])
        self.assertEqual((row["feature_slots"], row["label_slots"]), (191, 188))
        self.assertEqual(row["latest"]["end_at"], at(384).isoformat())
        self.assertIsNone(row["latest"]["features"]["periods"]["5"])
        self.assertIsNone(row["latest"]["features"]["momentum_bps"]["5"])

    def test_missing_horizon_and_both_missing(self):
        del self.one[at(387)]
        del self.five[at(385)]
        row = compare_day(self.panels, SESSION)["panels"]["a"]
        self.assertEqual(row["feature_slots"], 192)
        self.assertEqual(row["latest"]["end_at"], at(380).isoformat())
        self.assertEqual(row["comparison"]["exceptions"],
                         {at(385).isoformat(): ["missing_1min", "missing_5min"]})
        self.one.clear()
        self.assertIsNone(compare_day(self.panels, SESSION)["panels"]["a"]["latest"])

    def test_bounds(self):
        for stamp in (at(390), at(-1), at(1), OPEN.replace(tzinfo=None),
                      OPEN.astimezone(timezone.utc), at(1440)):
            with self.assertRaises(ValueError):
                compare_day(dict(self.panels, a={"1min": {}, "5min": {stamp: self.five[OPEN]}}),
                            SESSION)
        with self.assertRaises(ValueError):
            compare_day(self.panels, dict(SESSION, session_type="early_close",
                                          close_at="2024-07-09T13:00:00-04:00"))
        with self.assertRaises(ValueError):
            compare_day(dict(self.panels, e={}), SESSION)
        for value in (D("-1"), D("0"), D("NaN"), 5):
            self.one[OPEN]["volume"] = value
            with self.assertRaises(ValueError):
                compare_day(self.panels, SESSION)
