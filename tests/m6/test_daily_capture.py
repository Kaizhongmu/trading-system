"""Clock and replay boundaries on isolated, non-business receipt doubles."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from trading_system import daily_capture as dc
from trading_system.core import canonical, digest, instant
from trading_system.market_feed import HOST


NOW = "2026-12-23T21:01:00Z"
LATER = "2026-12-24T21:01:00Z"
OPEN = "2026-12-24T14:30:00Z"
ARGS = dict(codes=["X", "Y"], exchange={"X": "NYSE", "Y": "NASDAQ"},
            target="2026-12-24", market="SPY", calendar_available_at="2026-12-22T18:00:00Z")


def pin(value):
    return digest(canonical(value))


def quote(symbol, days, when):
    bars = [dict(date=f"2026-12-{d}", open=1, close=2, low=1, high=3, volume=1) for d in days]
    return dict(status="ok", source=HOST, adjustment="raw", adjusted=False, interval="1d",
                symbol=symbol, bars=bars, sha256=pin(bars), observed_at=when,
                stored_at=when, available_at=when, receipt_id=f"{symbol}-1-{pin(bars)}")


class CaptureTests(unittest.TestCase):
    def test_proxy_calendar_gap_does_not_invalidate_equity_control(self):
        self.history["SPY"] = quote("SPY", (21, 23), NOW)
        frozen = self.capture()
        self.assertEqual(frozen["market_issue"], "DAILY_GAP")
        for entry in frozen["entries"].values():
            self.assertEqual(entry["status"], "ok")
            self.assertIsNone(entry["result"]["market"])
            for controls in entry["result"]["horizons"].values():
                self.assertEqual(controls["zero_return"]["mean_bps"], 0)
                self.assertIsNone(controls["market_beta"]["mean_bps"])

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.history = {s: quote(s, (22, 23), NOW) for s in ("X", "Y", "SPY")}
        self.latest = {s: quote(s, (23, 24), LATER) for s in ("X", "Y")}

        def lookup(symbol, interval, root, *, as_of):
            self.assertEqual((root, interval), (self.root, "1d"))
            src = self.latest if instant(as_of) >= instant(LATER) else self.history
            return src.get(symbol, dict(status="error", error="NO_RECEIPT"))
        loader = patch.object(dc.market_feed, "load_latest", side_effect=lookup)
        loader.start()
        self.addCleanup(loader.stop)

    def capture(self, now=NOW, finished=None, **changes):
        with patch.object(dc, "timestamp", side_effect=[now, finished or now]):
            return dc.capture_daily(self.root, **dict(ARGS, **changes))

    def settle(self, f, now=LATER, finished=None, expected=None):
        with patch.object(dc, "timestamp", side_effect=[now, finished or now]):
            return dc.mature_daily(self.root, frozen=f, frozen_sha256=expected or pin(f))

    def test_stable_keys_no_count(self):
        f = self.capture()
        self.assertEqual(f["close_at"], "2026-12-24T13:00:00-05:00")
        self.assertEqual(f["entries"]["Y"]["result"]["session"]["exchange"], "NASDAQ")
        a, b = self.settle(f), self.settle(f)
        self.assertEqual(a, b)
        self.assertEqual(a["frozen_sha256"], pin(f))
        self.assertNotEqual(a["entries"]["X"]["day_key"], a["entries"]["Y"]["day_key"])
        for packet in (a, b, f):
            self.assertEqual(packet["day_credit"], 0)
            self.assertFalse(packet["eligible"])
            self.assertEqual(packet["entries"]["X"]["day_key"], f["entries"]["X"]["day_key"])
        self.assertTrue(a["entries"]["X"]["result"]["mature"])
        self.assertFalse(self.settle(f, now=OPEN)["entries"]["X"]["result"]["mature"])
        with self.assertRaises(ValueError):
            self.settle(a)

    def test_missing_data_and_replay_isolation(self):
        del self.history["Y"], self.history["SPY"]
        f = self.capture()
        self.assertEqual(f["market_issue"], "NO_RECEIPT")
        self.assertEqual(f["entries"]["Y"]["reason"], "NO_RECEIPT")
        a = self.settle(f)
        self.assertEqual(a["entries"]["X"]["status"], "ok")
        self.assertIsNone(a["entries"]["Y"]["result"])
        self.latest["X"]["bars"][0]["volume"] = 2
        self.assertEqual(self.settle(f)["entries"]["X"]["reason"], "PREVIOUS_BAR_REVISED")

    def test_predeclared_only_without_close(self):
        self.history["X"] = quote("X", (22,), NOW)
        f = self.capture()
        for packet in (f, self.settle(f)):
            entry = packet["entries"]["X"]
            self.assertEqual(entry["reason"], "MISSING_PREVIOUS_CLOSE")
            self.assertEqual(entry["status"], "gap")
            self.assertEqual(entry["result"]["horizons"]["open"]["zero_return"]["mean_bps"], 0)

    def test_independent_digest_and_replay(self):
        f = self.capture()
        expected = pin(f)
        f["entries"]["Y"]["result"]["horizons"]["close"]["zero_return"]["mean_bps"] = 9
        with self.assertRaisesRegex(ValueError, "CAPTURE_CHANGED"):
            self.settle(f, expected=expected)
        a = self.settle(f)
        self.assertEqual(a["entries"]["Y"]["reason"], "CAPTURE_REPLAY")
        self.assertTrue(a["entries"]["X"]["result"]["mature"])

    def test_real_entry_has_no_clock_override(self):
        with self.assertRaises(TypeError):
            dc.capture_daily(self.root, **ARGS, as_of=NOW)
        f = self.capture()
        with self.assertRaises(TypeError):
            dc.mature_daily(self.root, frozen=f, frozen_sha256=pin(f), as_of=LATER)
        for change in (dict(target="2026-12-25"), dict(target="2026-12-28"),
                       dict(target="2026-12-23"), dict(calendar_available_at=LATER),
                       dict(codes=["X", "X"]), dict(market="INDEX"), dict(exchange={"X": "NYSE"}),
                       dict(finished=OPEN), dict(finished="2026-12-23T21:00:59Z")):
            with self.assertRaises(ValueError):
                self.capture(**change)
        for args in (dict(now=NOW), dict(finished=OPEN)):
            with self.assertRaises(ValueError):
                self.settle(f, **args)

    def test_holiday_links(self):
        f = self.capture(now="2026-12-26T18:01:00Z", target="2026-12-28", market=None)
        self.assertEqual(f["entries"]["X"]["result"]["previous_session"], "2026-12-24")
