"""Offline interface and evidence boundaries. No quotes or vendor payloads."""
from pathlib import Path
import ssl
import tempfile
import unittest
from unittest.mock import patch

from trading_system import market_feed as feed


class MarketFeed(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_guard_before_io(self):
        with patch.object(feed, "_request") as get:
            for invalid in ("", "../", "1?", " abc", "ABCDEFGH", None):
                self.assertEqual(feed.fetch(invalid, "1d", self.root)["error"], "INVALID_SYMBOL")
            for interval in ("1m", "1h"):
                result = feed.fetch("XXXXX", interval, self.root)
                self.assertEqual(result["status"], "error")
                self.assertFalse(result["bars"])
            self.root.chmod(0o755)
            self.assertEqual(feed.fetch("XXXXX", "1d", self.root)["error"], "STORAGE")
            self.root.chmod(0o700)
            link = self.root / "link"
            link.symlink_to(self.root)
            self.assertEqual(feed.fetch("XXXXX", "1d", link)["error"], "STORAGE")
            get.assert_not_called()

    def test_no_fallback(self):
        with patch.object(feed, "_request", side_effect=ssl.SSLCertVerificationError()):
            self.assertEqual(feed.fetch("XXXXX", "1d", self.root)["error"], "TLS_CERTIFICATE")
        with patch.object(feed, "_request", return_value=("HTTP_429", None)) as get:
            self.assertEqual(feed.fetch("XXXXX", "1d", self.root)["error"], "HTTP_429")
            get.assert_called_once()
        self.assertFalse(list(self.root.iterdir()))

    def test_bad_payload_preserved_without_receipt(self):
        with patch.object(feed, "_request", return_value=(None, b"{}")):
            self.assertEqual(feed.fetch("XXXXX", "1d", self.root)["error"], "INVALID_DATA")
        raw, = self.root.iterdir()
        self.assertEqual(raw.stat().st_mode & 0o777, 0o600)
        self.assertEqual(raw.read_bytes(), b"{}")
        self.assertEqual(feed.load_latest("XXXXX", "1d", self.root)["error"], "NO_RECEIPT")

    def test_replay_clock_and_digest(self):
        self.assertEqual(feed.load_latest("XXXXX", "1d", self.root,
                                          as_of="2000-01-01T00:00:00Z")["error"], "NO_RECEIPT")
        for cutoff in ("", "2000-01-01", "9999-01-01T00:00:00Z"):
            result = feed.load_latest("XXXXX", "1d", self.root, as_of=cutoff)
            self.assertEqual(result["error"], "INVALID_AS_OF")
        name = "XXXXX-1-" + "0" * 64 + ".json"
        with feed._directory(self.root) as fd:
            feed._save(fd, name, b"{}")
            with self.assertRaises(FileExistsError):
                feed._save(fd, name, b"")
        self.assertEqual(feed.load_latest("XXXXX", "1d", self.root)["error"], "INVALID_ARCHIVE")
