"""Offline archive guards and empty session checks. No vendor data or quote fixtures."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
import zipfile

from trading_system import history_sample as history


class HistorySource(unittest.TestCase):
    def test_private_pinned_input(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder).resolve() / "archive"
            path.write_bytes(b"")
            path.chmod(0o600)
            with self.assertRaisesRegex(ValueError, "ARCHIVE_DIGEST"):
                history.load_sample(path, "0" * 64)
            with self.assertRaisesRegex(ValueError, "INVALID_SAMPLE"):
                history.load_sample(path, history.digest(b""))
            path.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "PRIVATE_FILE"):
                history.load_sample(path, history.digest(b""))
            link = path.with_suffix(".link")
            link.symlink_to(path)
            with self.assertRaisesRegex(ValueError, "PRIVATE_SOURCE"):
                history.load_sample(link, "0" * 64)

    def test_reject_bad_member_names(self):
        for name in ("../day.csv", "/day.csv", "day_by_symbol/XXXXX_minute.csv", "x\\y.csv",
                     "minute_by_symbol/../XXXXX_minute.csv"):
            self.assertIsNone(history._NAME.fullmatch(name))

    def test_duplicate_and_oversized_archive(self):
        archive = Mock()
        archive.infolist.return_value = [zipfile.ZipInfo("duplicate")] * 12
        with self.assertRaisesRegex(ValueError, "MEMBERS"):
            history._members(archive)
        members = [zipfile.ZipInfo(name) for name in history._EXTRA] + [
            zipfile.ZipInfo(str(i)) for i in range(8)]
        members[0].file_size = 50 * 1024 * 1024
        archive.infolist.return_value = members
        with self.assertRaisesRegex(ValueError, "EXPANSION"):
            history._members(archive)
        archive.read.assert_not_called()

    def test_missing_window_and_early_close(self):
        sample = history.HistorySample()
        sample._days["XXXXX"] = {}
        sample._minutes["XXXXX"] = {}
        for close, count in (("13:00", 210), ("16:00", 390)):
            window = sample.minutes("XXXXX", sample.first_day, close=close)
            self.assertFalse(window["complete"])
            self.assertFalse(window["bars"])
            self.assertEqual(len(window["missing"]), count)
            self.assertTrue(window["missing"][0].endswith("09:30:00-04:00"))
        with self.assertRaisesRegex(ValueError, "UNKNOWN_SYMBOL"):
            sample.daily("????")
        with self.assertRaisesRegex(ValueError, "OUTSIDE_SAMPLE"):
            sample.minutes("XXXXX", "2000-01-01", close="13:00")
        sample._minutes["XXXXX"][sample.last_day] = {"reg": {}, "post": 780}
        with self.assertRaisesRegex(ValueError, "CALENDAR_CONFLICT"):
            sample.minutes("XXXXX", sample.last_day, close="16:00")
        window = sample.adjusted_minutes("XXXXX", sample.last_day, close="13:00")
        self.assertTrue(window["missing"][-1].endswith("12:59:00-05:00"))
