"""Offline integration on generated numeric boundaries. No vendor records."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from trading_system import daily_history as h, market_feed
from trading_system.core import canonical, digest
from trading_system.history_panel import audit_history_panel


CUT = "2026-02-03T22:00:00Z"
PAST = "2026-02-03T21:59:59Z"
CODES = {"X": "NASDAQ", "SPY": "NYSE", "Y": "NYSE"}
DAYS = ("2026-01-29", "2026-01-30", "2026-02-02", "2026-02-03")


def material(code, days, **last):
    lines = []
    for day in days:
        data = dict(timestamp=day+"T05:00:00Z", symbol=code, symbol_id=1, is_gap=False,
                    gap_fill_method=0, open=2, high=4, low=1, close=3, volume=5)
        if day == days[-1]:
            data.update(last)
        lines.append(canonical(data))
    return b"\n".join(lines)


class PanelTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.long = Path(root.name).resolve() / "long"
        self.short = self.long.with_name("short")
        for path in (self.long, self.short):
            path.mkdir(mode=0o700)
        self.hids, self.dids = {}, {}
        for n, code in enumerate(CODES):
            stamp = f"2026-02-03T21:0{n}:00Z"
            with patch.object(h, "timestamp", return_value=stamp), \
                    patch.object(h, "monotonic_ns", return_value=n*60_000_000_000), \
                    patch.object(h, "_request", return_value=(None, material(code, DAYS))):
                r = h.fetch_history(code, self.long, start=DAYS[0], end=DAYS[-1],
                                    exchange=CODES[code])
            self.assertEqual(r["status"], "ok", r)
            self.hids[code] = r["receipt_id"]
            self.daily(code, DAYS[1:], 1)

    def daily(self, code, days, seq, **changes):
        raw = material(code, days, **changes)
        stamp = PAST if seq == 1 else CUT
        record = canonical(dict(symbol=code, source=market_feed.HOST, interval="1d",
                                sha256=digest(raw), observed_at=stamp, stored_at=stamp,
                                available_at=stamp, request_seconds=0.1))
        key = f"{code}-{seq}"
        rid = key + "-" + digest(record)
        with market_feed._directory(self.short) as fd:
            market_feed._save(fd, key+".raw", raw)
            market_feed._save(fd, rid+".json", record)
        self.dids[code] = rid

    def audit(self, **changes):
        config = dict(history_ids=self.hids, daily_ids=self.dids, sectors={"X": "Y"},
                      exchange=CODES, as_of=CUT, market="SPY", calendar_available_at=PAST)
        return audit_history_panel(self.long, self.short, **dict(config, **changes))

    def test_overlap_weekend_and_revision(self):
        clean = self.audit()
        self.assertEqual(clean["common"]["mask"], "1222")
        self.assertFalse(clean["point_in_time"] or clean["eligible"] or clean["adjusted"])
        self.assertEqual(clean["symbols"]["X"]["matched"], 3)
        self.daily("X", DAYS[1:], 2, open=3, high=5, low=2, close=4, volume=6)
        result = self.audit()
        self.assertEqual(result["symbols"]["X"]["differences"],
                         {DAYS[-1]: ["open", "high", "low", "close", "volume"]})
        self.assertEqual(result["common"]["mask"], "1221")
        self.assertEqual(result["symbols"]["SPY"]["issues"], [])

    def test_gaps_not_filled(self):
        self.daily("SPY", (DAYS[1], DAYS[3]), 2)
        r = self.audit()
        self.assertEqual(r["common"]["mask"], "1212")
        self.assertEqual(r["symbols"]["SPY"]["gaps"], [DAYS[2]])
        self.assertEqual(self.audit(history_ids=dict(self.hids, Y=None))["common"]["mask"], "0000")
        self.assertEqual(self.audit(daily_ids=dict(self.dids, Y=None))["common"]["mask"], "1111")

    def test_identity_and_dates(self):
        self.daily("Y", DAYS[2:-1], 2, symbol_id=2)
        report = self.audit()["symbols"]["Y"]
        self.assertIn("INSTRUMENT_CHANGED", report["issues"])
        self.assertIn("END_MISMATCH", report["issues"])
        self.assertEqual(report["matched"], 0)
        other = self.audit(history_ids=dict(self.hids, X=self.hids["Y"]))
        self.assertEqual(other["common"]["history_count"], 0)

    def test_replay_at_exact_cutoff_does_not_select_newer(self):
        old = self.dids.copy()
        self.daily("X", DAYS[1:], 2, volume=99)
        self.assertEqual(self.audit(daily_ids=old)["common"]["matched_count"], 0)
        self.assertEqual(self.audit(daily_ids=old, daily_as_of=PAST)["common"]["matched_count"], 3)
        self.assertEqual(self.audit(daily_as_of=PAST)["common"]["matched_count"], 0)

    def test_corrupt_raw_affects_only_one_security(self):
        key = self.hids["X"].split("-")[1]
        (self.long / (key+".raw")).write_bytes(b"{}")
        result = self.audit()
        self.assertIsNone(result["symbols"]["X"]["history"])
        self.assertEqual(result["symbols"]["SPY"]["matched"], 3)
        self.assertEqual(result["common"]["matched_count"], 0)

    def test_invalid_scope_or_clocks(self):
        for changes in (dict(history_ids={}), dict(exchange={"X":"NYSE"}), dict(market="X"),
                        dict(sectors={"X":"X"}), dict(as_of="2099-01-01T00:00:00Z"),
                        dict(daily_as_of="2026-02-03T22:00:01Z"),
                        dict(calendar_available_at="2026-02-03T22:00:01Z")):
            with self.assertRaises(ValueError):
                self.audit(**changes)

    def test_independent_comparator_cannot_be_dropped_from_the_mask(self):
        for bad in (["SPY"], ["X"], ["Y"], ["Z", "Z"]):
            with self.assertRaisesRegex(ValueError, "PANEL_COMPARATOR"):
                self.audit(comparators=bad)
        with self.assertRaisesRegex(ValueError, "INCOMPLETE_SCOPE"):
            self.audit(comparators=["Z"])
        r = self.audit(comparators=["Z"], exchange=dict(CODES, Z="NYSE"),
                       history_ids=dict(self.hids, Z=None), daily_ids=dict(self.dids, Z=None))
        self.assertEqual(r["common"]["history_count"], 0)
        self.assertEqual(r["common"]["matched_count"], 0)
        self.assertEqual(r["symbols"]["Z"]["issues"], ["HISTORY_MISSING", "DAILY_MISSING"])
