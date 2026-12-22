"""No real packages or issuer names. Exercise chronology, scope and receipt verification."""
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system import split_replay as replay
from trading_system.core import ET, canonical
from trading_system.shadow_exchange import store_new

_CLOCK = "2025-12-31T23:00:00-05:00"
_PINS = {k: k * 64 for k in "abcd"}


def data(name):
    # Only missing-day controls. The empty mapping must not manufacture a bar.
    return dict(meta=dict(kind="stock" if name in "ab" else "etf", stored_at=_CLOCK),
                members={}, coverage={}, **{k: {datetime(2025, 11, 26, 5, tzinfo=ET): {}}
                                           for k in ("1min", "5min")})


class JointReplay(TestCase):
    def test_dates_and_wall_clock(self):
        sessions, meta = replay._calendar(date(2025, 11, 26), date(2025, 11, 30), _CLOCK)
        rows = {s: data(s) for s in _PINS}
        extra = ((26, 16), (27, 10), (28, 12), (28, 13), (29, 23))
        for d, h in extra:
            rows["a"]["1min"][datetime(2025, 11, d, h, tzinfo=ET)] = {}
        report = replay._daily(rows, sessions)
        self.assertEqual(meta["available_at"], _CLOCK)
        self.assertEqual(report["outside"]["a"]["1min"], {
            "before_open": 1, "at_or_after_close": 2, "closed_date": 2, "short_session": 1})
        self.assertEqual(report["skipped"]["2025-11-28"], "early_close")
        self.assertEqual(report["summary"]["gaps"]["1min"], 4 * 390)
        self.assertEqual(report["summary"]["missing"], 4 * 78)
        self.assertEqual(report["summary"]["joint_days"], 0)
        self.assertIsNone(report["days"][0]["joint"])

    def test_all_regular_days_count_even_when_empty(self):
        sessions, _ = replay._calendar(date(2025, 11, 25), date(2025, 11, 26), _CLOCK)
        report = replay._daily({s: data(s) for s in _PINS}, sessions)
        self.assertEqual(report["summary"]["regular_days"], 2)
        self.assertEqual(report["summary"]["joint_slots"], 0)
        for item in report["days"]:
            self.assertTrue(all(v["latest"] is None for v in item["panels"].values()))

    def test_pin_group_and_metadata(self):
        with self.assertRaisesRegex(ValueError, "SAMPLE_GROUP"):
            replay._replay(None, dict(_PINS, c=_PINS["a"]), _CLOCK)
        with patch.object(replay, "read_sample", side_effect=lambda *args: data("a")):
            with self.assertRaisesRegex(ValueError, "SAMPLE_SCOPE"):
                replay._replay(None, _PINS, _CLOCK)

    def test_inputs_must_precede_the_original_snapshot(self):
        with patch.object(replay, "read_sample", side_effect=lambda d, name, pin: data(name)):
            with self.assertRaisesRegex(ValueError, "SAMPLE_SCOPE"):
                replay._replay(None, _PINS, "2025-12-31T22:59:59.999999-05:00")

    def test_stored_day_and_vintage_changes(self):
        samples = {s: data(s) for s in _PINS}
        with patch.object(replay, "read_sample", side_effect=lambda d, name, pin: samples[name]):
            samples["a"]["1min"][datetime(2025, 12, 16, 11, tzinfo=ET)] = {}
            with self.assertRaisesRegex(ValueError, "SAMPLE_SPAN"):
                replay._replay(None, _PINS, _CLOCK)

    def test_stored_clock_and_report_reconstruction(self):
        with TemporaryDirectory() as tmp, patch.object(replay, "read_sample",
                side_effect=lambda d, name, pin: data(name)), patch.object(
                    replay, "timestamp", return_value=_CLOCK):
            folder = Path(tmp).resolve()
            report = replay.evaluate(folder, _PINS)
            path = folder / "sealed"
            pin = store_new(path, canonical(report))
            self.assertEqual(replay.verify(folder, path, pin), report["summary"])
            self.assertFalse(report["point_in_time"] or report["training"] or report["eligible"])
            with self.assertRaisesRegex(ValueError, "REPLAY_PIN"):
                replay.verify(folder, path, None)
            report["calendar"]["available_at"] = "2025-12-31T23:00:00.000001-05:00"
            path = folder / "later"
            pin = store_new(path, canonical(report))
            with self.assertRaisesRegex(ValueError, "REPLAY_CLOCK"):
                replay.verify(folder, path, pin)
            report["calendar"]["available_at"] = _CLOCK
            report["effective_sessions"] = 1
            path = folder / "fake_credit"
            pin = store_new(path, canonical(report))
            with self.assertRaisesRegex(ValueError, "REPLAY_MISMATCH"):
                replay.verify(folder, path, pin)
