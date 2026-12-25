"""Synthetic boundary tests only. No receipt, score, or publication."""
from __future__ import annotations

import unittest

from trading_system.core import canonical
from trading_system.daily_revision import compare


OPTIONS = dict(symbol="X", previous="2026-12-24", target="2026-12-28")


def line(day, **changes):
    row = dict(symbol="X", symbol_id=1, timestamp=f"2026-12-{day}T05:00:00Z",
               open=2, high=4, low=1, close=3, volume=2, vwap=2, trade_count=1,
               is_gap=False, gap_fill_method=0)
    return canonical({**row, **changes})


def series(*rows):
    return b"\n".join(rows) + b"\n"


OLD = series(line(22), line(23), line(24))
NEW = series(line(23), line(24, volume=3), line(28))


class Revision(unittest.TestCase):
    def test_rolling_and_unchanged(self):
        self.assertEqual(compare(OLD, NEW, **OPTIONS), dict(
            changed=[dict(date=OPTIONS["previous"], fields=["volume"])],
            previous_fields=["volume"], overlap=2, volume_only=True, previous_ohlcv_volume_only=True))
        result = compare(OLD, series(line(24, volume=2.0), line(28), line(29)), **OPTIONS)
        self.assertEqual(result, dict(changed=[], previous_fields=[], overlap=1,
                                      volume_only=False, previous_ohlcv_volume_only=False))

    def test_every_field_and_every_overlap(self):
        revised = series(line(23, trade_count=2), line(24, vwap=3, volume=3, trade_count=2), line(28))
        result = compare(OLD, revised, **OPTIONS)
        self.assertEqual(result["previous_fields"], ["trade_count", "volume", "vwap"])
        self.assertEqual(result["changed"], [
            dict(date="2026-12-23", fields=["trade_count"]),
            dict(date=OPTIONS["previous"], fields=result["previous_fields"])])
        self.assertFalse(result["volume_only"])
        self.assertTrue(result["previous_ohlcv_volume_only"])
        for row in (line(23, volume=3), line(23, close=2)):
            mixed = compare(OLD, series(row, line(24, volume=3), line(28)), **OPTIONS)
            self.assertFalse(mixed["previous_ohlcv_volume_only"])
        stamp = line(24, timestamp="2026-12-24T00:00:00-05:00")
        self.assertEqual(compare(OLD, series(stamp, line(28)), **OPTIONS)["previous_fields"],
                         ["timestamp"])

    def test_decimal_exactness(self):
        exact = line(24).replace(b'"close":3', b'"close":3.00000000000000000000000000001')
        result = compare(OLD, series(exact, line(28)), **OPTIONS)
        self.assertEqual(result["previous_fields"], ["close"])
        self.assertFalse(result["previous_ohlcv_volume_only"])

    def test_reject_shape_and_types(self):
        bad = [b"", b"[]", b"{}", b"null", b"\xff", b'{"open":2,' + line(24)[1:],
               line(24, unexpected=None), line(24, symbol_id=True), line(24, symbol_id=1.0),
               line(24, is_gap=0), line(24, gap_fill_method=False), line(24, gap_fill_method=0.0),
               line(24, trade_count=True), line(24, trade_count=1.0), line(24, trade_count=0),
               line(24, volume=0), line(24, low=True), line(24, vwap="2"), line(24, high=2),
               line(24, symbol="Y"), line(24, timestamp="2026-12-24T04:00:00Z")]
        bad.extend(line(24).replace(b'"volume":2', b'"volume":' + x)
                   for x in (b"NaN", b"Infinity", b"1e400", b"2.00000000000000000000001"))
        for invalid in bad:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                compare(OLD, series(invalid, line(28)), **OPTIONS)

    def test_reject_calendar_or_identity_changes_outside_overlap(self):
        for old, new in (
            (OLD, series(line(28))), (OLD, series(line(24))), (series(line(23)), NEW),
            (series(line(22), line(24)), NEW), (series(line(24), line(24)), NEW),
            (series(line(24), line(23)), NEW), (series(line(24, symbol_id=2)), NEW),
            (series(line(23, symbol_id=2), line(24)), NEW),
            (OLD, series(line(24), line(28, symbol_id=2))),
            (OLD, series(line(24), line(25), line(28))), (OLD, NEW + series(line(30))),
        ):
            with self.assertRaises(ValueError):
                compare(old, new, **OPTIONS)
        with self.assertRaises(ValueError):
            compare(OLD, NEW + series(line(29)), symbol="X", previous=OPTIONS["previous"],
                    target="2026-12-29")

    def test_spring_clock_and_invalid_raw(self):
        before = line(24, timestamp="2026-03-06T05:00:00Z")
        after = line(24, timestamp="2026-03-09T04:00:00Z")
        options = dict(symbol="X", previous="2026-03-06", target="2026-03-09")
        self.assertEqual(compare(before, series(before, after), **options)["overlap"], 1)
        with self.assertRaises(ValueError):
            compare(before, series(before, after.replace(b"T04:", b"T05:")), **options)
        for raw in (None, b"", OLD.decode(), bytearray(OLD), series(line(23, vwap=False), line(24))):
            with self.assertRaises(ValueError):
                compare(raw, NEW, **OPTIONS)

    def test_year_window_crosses_new_year_and_both_dst_changes(self):
        from datetime import datetime, timezone
        from trading_system.core import ET
        from trading_system.trading_clock import _OPEN

        def session(day):
            midnight = datetime(day.year, day.month, day.day, tzinfo=ET)
            return line(24, timestamp=midnight.astimezone(timezone.utc).isoformat())

        days = [d for d in _OPEN if d.year in (2025, 2026)]
        rows = [session(day) for day in days[:366]]
        result = compare(series(*rows[:-1]), series(*rows), symbol="X",
                         previous=days[364].isoformat(), target=days[365].isoformat())
        self.assertEqual(result["overlap"], 365)
        self.assertEqual(result["changed"], [])
