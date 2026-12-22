"""Only timestamps and empty session controls. No market prices or business records."""
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system import replay_context as rc
from trading_system.core import ET, canonical
from trading_system.shadow_exchange import store_new

_START = "2025-12-10T17:00:00-05:00"
_VERIFIED = "2025-12-10T17:04:00-05:00"
_PINS = {k: k.lower() * 64 for k in "ABCD"}


def _sample(folder, name, pin):
    assert _PINS[name] == pin
    meta = dict(stored_at=_START, received_at=_START, adjustment="split_adjusted",
                kind="etf" if name in "AB" else "stock")
    return dict(meta=meta, members={}, coverage={},
                **{k: {datetime(2025, 12, 10, 5, tzinfo=ET): {}} for k in ("1min", "5min")})


class ReplayContext(TestCase):
    def test_boundaries_missing_and_isolation(self):
        opened = datetime(2025, 12, 10, 9, 30, tzinfo=ET)
        closed = opened.replace(hour=16, minute=0)
        day = dict(open_at=opened.isoformat(), close_at=closed.isoformat())
        times = {opened + timedelta(minutes=m) for m in (-331, -330, -61, -60, -1)}
        first = rc._day(times, day, {})
        times.update({opened, closed - rc._MIN, closed})
        second = rc._day(times, day, {})
        self.assertEqual(first["pre"], second["pre"])
        self.assertEqual(first["after_close"]["regular_coverage"],
                         dict(expected=390, observed=0, missing=390, first=None, last=None))
        self.assertEqual(second["after_close"]["regular_coverage"]["observed"], 2)
        self.assertEqual(first["pre"]["premarket_coverage"]["missing"], 326)
        self.assertEqual(first["pre"]["from_0830"], dict(
            expected=60, observed=2, missing=58, first="2025-12-10T08:30:00-05:00",
            last="2025-12-10T09:29:00-05:00"))

    def test_pinned_replay_and_rejection(self):
        with TemporaryDirectory() as tmp, patch.object(rc, "read_sample", _sample), patch.object(
                rc.split_replay, "read_sample", _sample), patch.object(
                    rc, "timestamp", return_value=_VERIFIED):
            root = Path(tmp).resolve()
            folder = root / "拆股样件-01"
            folder.mkdir(mode=0o700)
            result = rc.split_replay._replay(folder, _PINS, _START)
            result["verified_at"] = _VERIFIED
            report = root / "四档同步回放-01.json"
            pin = store_new(report, canonical(result))

            def run(*, symbol="A", receipt=_PINS["A"], report_pin=pin,
                    as_of=_VERIFIED, clock=_START):
                return rc.context(root, dict(receipt=receipt, report=report_pin),
                                  symbol=symbol, calendar_available_at=clock, as_of=as_of)

            actual = run()
            self.assertEqual(list(actual), ["2025-12-10"])
            day = actual["2025-12-10"]
            self.assertEqual(day["pre"]["premarket_coverage"]["observed"], 1)
            for block in day.values():
                self.assertFalse(block["eligible"] or block["point_in_time"])
                self.assertEqual(block["verified_at"], _VERIFIED)
                self.assertEqual(block["adjustment"], "split_adjusted")
            for bad in (dict(symbol="C", receipt=_PINS["C"]), dict(symbol="B"),
                        dict(receipt=""), dict(report_pin="e"*64),
                        dict(as_of=_START), dict(clock=_VERIFIED),
                        dict(as_of="2025-12-10T17:04:01-05:00")):
                with self.subTest(case=bad), self.assertRaises(ValueError):
                    run(**bad)
            result["point_in_time"] = True
            report.write_bytes(canonical(result))
            with self.assertRaises(ValueError):
                run()
            with self.assertRaisesRegex(ValueError, "REPLAY_MISMATCH"):
                run(report_pin=rc.split_replay.digest(report.read_bytes()))
