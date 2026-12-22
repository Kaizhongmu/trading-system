"""Offline failure boundaries only. No live identifiers, feeds or price samples."""
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from trading_system import symbol_status as status


class SymbolStatus(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name).resolve()

    def test_private_permissions_and_symlink(self):
        with patch.object(status, "_download") as request:
            self.root.chmod(0o755)
            with self.assertRaises(ValueError):
                status.capture(self.root)
            self.root.chmod(0o700)
            link = self.root / "redirect"
            link.symlink_to(self.root)
            with self.assertRaises(ValueError):
                status.capture(link)
            request.assert_not_called()

    def test_batch_and_rate(self):
        with patch.object(status, "_download", return_value=b"") as request:
            batch = status.capture(self.root)
            self.assertEqual(request.call_count, 3)
            with self.assertRaisesRegex(ValueError, "RSS_RATE"):
                status.capture(self.root)
            self.assertEqual(request.call_count, 5)
        result = status.review(self.root, batch, {"XXXXX": False})
        self.assertEqual(result["issues"], ["DIRECTORY_SCHEMA"])
        file = self.root / (batch + ".json")
        file.write_bytes(b"{}")
        result = status.review(self.root, batch, {"XXXXX": False})
        self.assertEqual(result["issues"], ["MANIFEST_DIGEST"])

    def test_unknown_inputs(self):
        for expected in ({}, {"../": True}, {"XXXXX": 1}):
            self.assertEqual(status.review(self.root, "", expected)["issues"], ["EXPECTED_TYPES"])
        for cutoff in ("2030-01-01", "9999-01-01T00:00:00Z"):
            self.assertEqual(status.review(self.root, "", {"XXXXX": True}, as_of=cutoff)["status"],
                             "unknown")

    def test_flags_and_missing_financial_field(self):
        fields = {"Test Issue": "Y", "ETF": "N", "Financial Status": "D", "Market Category": ""}
        rows = {"listed": {"XXXXX": fields}}
        screened = status._screen("XXXXX", True, rows, [], None)
        self.assertEqual(screened["status"], "blocked")
        self.assertEqual(screened["issues"],
                         ["TEST_OR_UNKNOWN", "TYPE_MISMATCH", "FINANCIAL_FLAG", "UNKNOWN_VENUE"])
        rows["other"] = rows["listed"]
        self.assertEqual(status._screen("XXXXX", True, rows, [], None)["status"], "unknown")
        self.assertEqual(status._screen("XXXXX", True, {}, [], None)["status"], "unknown")

    def test_halt_order_and_quote_only(self):
        now = datetime.now(status.ET).replace(microsecond=0)
        if now.hour == 0:
            now += timedelta(hours=1)
        halt = now - timedelta(minutes=1)
        event = dict(HaltDate=halt.strftime("%m/%d/%Y"), HaltTime=halt.strftime("%H:%M:%S"),
                     ReasonCode="?", ResumptionDate=now.strftime("%m/%d/%Y"),
                     ResumptionQuoteTime=now.strftime("%H:%M:%S"), ResumptionTradeTime="")
        self.assertEqual(status._halt_issue([event], now), "NO_TRADE_RESUMPTION")
        event["ResumptionTradeTime"] = event["HaltTime"]
        with self.assertRaisesRegex(ValueError, "RESUMPTION_ORDER"):
            status._halt_issue([event], now)
        event["ResumptionTradeTime"] = event["ResumptionQuoteTime"]
        self.assertEqual(status._halt_issue([event], now), "RESUMPTION_UNCONFIRMED")

    def test_unsafe_xml(self):
        for raw in (b"<!DOCTYPE rss><rss/>", b"<rss/>", b"<rss>\0</rss>"):
            with self.assertRaises(ValueError):
                status._halts(raw, None)
