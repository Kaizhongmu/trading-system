"""D262. Five preceding ranges are enough, independently of the ten-body window."""

from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system import slot_candles as shapes
from trading_system.runtime import approved_view
from trading_system.runtime.book import Book

if __package__:
    from .test_closed_candles import exercise_model, opened, evidence, sf
else:
    from test_closed_candles import exercise_model, opened, evidence, sf


class DistanceSignals(TestCase):
    def test_five_previous_bars_only_including_exact_thresholds(self):
        for minutes in (2, 6, 12):
            for gap, expected in (
                (0.05, (True, False, True)),
                (0.2, (True, False, False)),
                (0.6, (False, True, False)),
            ):
                with self.subTest(period=minutes, gap=gap):
                    start = sf.et(sf.DAY, "09:30")
                    bars = [shapes._shape(9.7, 10.2, 9.2, 10)] * 5 + [
                        shapes._shape(round(10 + gap, 2), 11, 9, 10.8)
                    ]
                    ends = [start + timedelta(minutes=j * minutes) for j in range(1, 7)]
                    fields, _ = shapes._shape_fields(bars, ends, 2, ends[-1], ratio=None)
                    self.assertEqual(tuple(fields[k] for k in ("near", "far", "equal")), expected)
                    self.assertNotIn("body_z", fields)
                    fields, _ = shapes._shape_fields(bars[1:], ends[1:], 2, ends[-1], ratio=None)
                    self.assertTrue({"near", "far", "equal"}.isdisjoint(fields))

    def test_earliest_eligible_close_reaches_projection_and_settlement(self):
        with TemporaryDirectory() as root:
            b = Book(Path(root).resolve() / "fixture", "fixture")
            self.addCleanup(b.close)
            model, panels = exercise_model(("c2_near",), indices=(4, 5, 8))
            sample = opened(b, model)
            self.assertTrue(sample.activate()["slot_ready"])
            sf.propose(sample, 4, precomputed=evidence(model, panels, 4, ready=False), verify=False)
            denied = sample.slot(4)["forecast"]
            self.assertEqual(denied["kind"], "NO_PREDICTION")
            self.assertEqual(denied["reason_codes"], ["R02_DISTANCE_2M_WARMUP"])
            for i in (5, 8):
                sf.propose(sample, i, precomputed=evidence(model, panels, i))
                self.assertEqual(sample.slot(i)["forecast"]["kind"], "PREDICTION")
            result = approved_view.project(
                b, sf.et(sf.DAY, "09:48:09").isoformat(), symbol="AA", day=sf.DAY, slot=5
            )
            self.assertEqual(result["status"], "mature")
            self.assertIs(result["issue"]["features"]["factors"][0]["value"]["raw"], True)
            self.assertEqual(result["uses"], 2)
            self.assertEqual(b.verify()["pending"], 0)
