"""Synthetic unit boundaries only. No local quotes or article contents."""
from datetime import date
import unittest

from trading_system.closed_session import make_observation, market_rows
from trading_system.core import canonical, digest
from trading_system.market_feed import HOST
from trading_system.trading_clock import calendar_rows


class ClosedSession(unittest.TestCase):
    def setUp(self):
        self.now = "2026-12-01T12:00:00-05:00"
        self.sessions = calendar_rows(date(2026, 10, 22), date(2026, 12, 1),
                                      available_at=self.now)
        raw = [dict(date=s["session_date"], open=1, high=2, low=1, close=2, volume=1)
               for s in self.sessions[:-1] if s["open_at"]]
        self.receipt = dict(status="ok", symbol="XXXXX", source=HOST, interval="1d",
                            receipt_id="unit", adjustment="raw", adjusted=False, bars=raw,
                            observed_at="2026-12-01T10:00:00-05:00",
                            stored_at="2026-12-01T10:01:00-05:00",
                            available_at="2026-12-01T10:02:00-05:00")

    def rows(self, **changes):
        return market_rows(dict(self.receipt, **changes), self.sessions,
                           kind="equity", as_of=self.now)

    def observe(self, bars, links=()):
        return make_observation("XXXXX", "unit", "v1", bars, sessions=self.sessions,
                                as_of=self.now, links=links)

    def test_short_day_and_links(self):
        bars = self.rows()
        self.assertEqual(bars[-2]["bar_end"], "2026-11-27T13:00:00-05:00")
        self.assertEqual(bars[-1]["received_at"], self.receipt["observed_at"])
        self.assertEqual(bars[-1]["available_at"], self.receipt["available_at"])
        self.assertEqual(bars[-1]["halt_status"], "unknown")
        link = dict(article_ref="unit", credibility="media", available_at=self.now)
        result = self.observe(bars, [link])
        self.assertEqual(result["historical_match"]["sample_count"], 0)
        self.assertIsNone(result["news"][0]["direction"])
        short, full = result["observations"]
        self.assertIsNone(short["volume_ratio"])
        self.assertIsNone(full["volume_ratio"])
        self.assertEqual(full["snapshot_ref"], "bar-" + digest(canonical(bars[-1])))
        self.assertEqual(full["return_bps"], 0)
        self.assertTrue(any("raw_log_bps" in f for f in result["missing_fields"]))
        with self.assertRaises(ValueError):
            self.observe(bars, [dict(link, available_at="2026-12-02T00:00:00Z")])

    def test_missing_never_shifted(self):
        bars = self.rows()
        row = self.observe(bars[:-2] + bars[-1:])
        self.assertIn("observations", row["missing_fields"])
        item, = row["observations"]
        self.assertEqual(item["trading_date"], "2026-11-30")
        self.assertIsNone(item["return_bps"])
        self.assertIsNone(item["gap_bps"])
        self.assertEqual(self.observe([])["observations"], [])
        self.assertEqual(self.observe(bars[:-2])["observations"], [])

    def test_receipt_and_replay(self):
        raw = self.receipt["bars"]
        for change in (dict(bars=raw[:-2] + raw[-1:]), dict(adjusted=True),
                       dict(available_at="2026-12-02T00:00:00Z"), dict(interval="1m")):
            with self.assertRaises(ValueError):
                self.rows(**change)
        bars = self.rows()
        for change in (dict(bar_start="2026-11-30T11:00:00-05:00"), dict(kind="etf"),
                       dict(instrument_id="YYYYY"), dict(halt_status="trading"),
                       dict(available_at="2026-12-02T00:00:00Z")):
            with self.assertRaises(ValueError):
                self.observe([bars[-2], dict(bars[-1], **change)])

    def test_equal_hours(self):
        self.now = "2026-11-25T17:00:00-05:00"
        self.sessions = calendar_rows(date(2026, 10, 22), date(2026, 11, 25),
                                      available_at=self.now)
        bars = self.rows(bars=self.receipt["bars"][:-2], observed_at=self.now,
                         stored_at=self.now, available_at=self.now)
        self.assertEqual(self.observe(bars)["observations"][-1]["volume_ratio"], 1)
