"""Synthetic raw minutes only."""
from datetime import datetime
import unittest

from trading_system.core import ET
from trading_system.historical_factors import historical_features, historical_labels
from trading_system.observations import log_bps
from trading_system.slots import MINUTE


OPEN = datetime(2024, 7, 3, 9, 30, tzinfo=ET)
ARGS = dict(day=OPEN.date().isoformat(), close="13:00")


def stamp(i):
    return (OPEN + i * MINUTE).isoformat()


def minutes(count):
    return [dict(date=ARGS["day"], start_at=stamp(i), end_at=stamp(i + 1),
                 open=100 + i, high=102 + i, low=99 + i, close=101 + i, volume=i + 1)
            for i in range(count)]


class History(unittest.TestCase):
    def test_anchored_closed_and_warmup(self):
        f = historical_features(minutes(32), **ARGS)
        self.assertIsNone(f[stamp(4)]["periods"]["5"])
        bar = f[stamp(8)]["periods"]["5"]
        self.assertEqual([bar[k] for k in ("open", "high", "low", "close", "volume", "end_at")],
                         [100, 106, 99, 105, 15, stamp(5)])
        self.assertEqual(f[stamp(16)]["periods"]["15"]["end_at"], stamp(15))
        for w in (2, 6, 12):
            self.assertIn("marubozu", f[stamp(24)]["periods"][str(w)]["flags"])
        self.assertNotIn("atr", f[stamp(26)]["periods"]["2"]["continuous"])
        self.assertIn("atr", f[stamp(28)]["periods"]["2"]["continuous"])
        self.assertEqual(f[stamp(32)]["momentum_bps"]["30"], log_bps(102, 132))
        self.assertIsNone(f[stamp(32)]["normalization"])

    def test_prefix_and_separate_target(self):
        bars = minutes(36)
        full = historical_features(bars, **ARGS)
        for n in range(1, 37):
            self.assertEqual(historical_features(bars[:n], **ARGS),
                             {k: v for k, v in full.items() if k <= stamp(n)})
        self.assertFalse(historical_labels(bars[:7], **ARGS))
        self.assertEqual(historical_labels(bars[:8], **ARGS),
                         {stamp(2): dict(horizon_end=stamp(8), return_bps=log_bps(102, 108))})
        bars[7]["close"] += 1
        self.assertEqual(historical_features(bars, **ARGS)[stamp(2)], full[stamp(2)])
        self.assertNotEqual(historical_labels(bars, **ARGS)[stamp(2)]["return_bps"],
                            log_bps(102, 108))

    def test_breaks_restart_and_never_bridge(self):
        for status in (None, "halted", "resumed", "unknown"):
            bars = minutes(30)
            if status:
                bars[8]["halt_status"] = status
            else:
                del bars[8]
            f = historical_features(bars, **ARGS)
            labels = historical_labels(bars, **ARGS)
            self.assertIn(stamp(8), f)
            self.assertNotIn(stamp(10), f)
            self.assertIsNone(f[stamp(12)]["periods"]["5"])
            self.assertIsNone(f[stamp(12)]["momentum_bps"]["5"])
            self.assertEqual(f[stamp(12)]["periods"]["2"]["continuous"]["run_length"], 1)
            self.assertIn(stamp(2), labels)
            for t in (4, 6, 8, 10):
                self.assertNotIn(stamp(t), labels)
            self.assertIn(stamp(12), labels)

    def test_session_boundary(self):
        for count, close in ((210, "13:00"), (390, "16:00")):
            opts = dict(ARGS, close=close)
            bars = minutes(count)
            self.assertEqual(max(historical_features(bars, **opts)), stamp(count - 6))
            self.assertEqual(historical_labels(bars, **opts)[stamp(count - 6)]["horizon_end"],
                             stamp(count))
            with self.assertRaises(ValueError):
                historical_features(minutes(count + 1), **opts)

    def test_reject_mixed_data(self):
        for patch in (dict(date="2024-07-05"), dict(adj_close=3), dict(end_at=stamp(8)),
                      dict(volume=True), dict(low=999), dict(start_at=stamp(0))):
            bars = minutes(8)
            bars[2].update(patch)
            for fn in (historical_features, historical_labels):
                with self.assertRaises(ValueError):
                    fn(bars, **ARGS)
