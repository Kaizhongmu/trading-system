"""Only synthetic split-adjusted rows. Neither vendor bytes nor network calls."""
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
import zipfile

from trading_system.core import ET, canonical, digest
from trading_system.split_sample import read_sample

_HEADER = b"timestamp,open,high,low,close,volume\r\n"
_ROW = b"2000-01-03 09:30:00,2,3,1,2.0000000000000001,0.15\r\n"


class SplitReader(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.archive = self.root / "XXXXX.zip"
        self.receipt = self.root / "XXXXX.json"
        self.meta = dict(ticker="XXXXX", kind="etf", permission="private_evaluation",
                         adjustment="split_adjusted", started_at="2000-01-03T15:00:00Z",
                         received_at="2000-01-03T15:00:01Z", stored_at="2000-01-03T15:00:02Z",
                         source="https://x01.frd-data.com/frd_sample_etf_XXXXX.zip",
                         source_page="https://firstratedata.com/free-intraday-data",
                         terms="https://firstratedata.com/about/license")
        self.write()

    def write(self, one=_ROW, five=_ROW, note="_readme_documentation.txt", content=b"test"):
        with zipfile.ZipFile(self.archive, "w", zipfile.ZIP_DEFLATED) as archive:
            for frame in ("1hour", "30min", "1day"):
                archive.writestr(f"XXXXX_{frame}_sample.csv", b"ignored")
            archive.writestr("XXXXX_1min_sample.csv", _HEADER + one)
            archive.writestr("XXXXX_5min_sample.csv", _HEADER + five)
            archive.writestr(note, content)
        self.archive.chmod(0o600)
        self.refresh()

    def refresh(self, **updates):
        data = dict(self.meta, sha256=digest(self.archive.read_bytes()))
        data.update(updates)
        self.receipt.write_bytes(canonical(data))
        self.receipt.chmod(0o600)
        self.pin = digest(self.receipt.read_bytes())

    def read(self):
        return read_sample(self.root, "XXXXX", self.pin)

    def reject(self):
        with self.assertRaisesRegex(ValueError, "^INVALID_SPLIT_SAMPLE$"):
            self.read()

    def test_fraction_gap_and_previous_date(self):
        self.write(_ROW.replace(b"03 09:30", b"02 23:58") + _ROW + _ROW.replace(b":30:", b":32:"))
        result = self.read()
        self.assertEqual(len(result["members"]), 6)
        self.assertEqual(result["coverage"]["1min"], dict(rows=3, outside_wall=1,
                         first_at="2000-01-02T23:58:00-05:00", last_at="2000-01-03T09:32:00-05:00"))
        stamp, bar = next(iter(result["5min"].items()))
        self.assertIs(stamp.tzinfo, ET)
        self.assertEqual(bar["volume"], Decimal("0.15"))
        self.assertEqual(bar["close"], Decimal("2.0000000000000001"))

    def test_identity_and_clocks(self):
        for change in (dict(kind="stock"), dict(source=self.meta["source"] + "?x"),
                       dict(extra=True), dict(permission="public"), dict(adjustment="raw"),
                       dict(stored_at="2999-01-03T15:00:00Z"), dict(ticker="YYYYY"),
                       dict(started_at="2000-01-03T15:00:01.000001Z"),
                       dict(stored_at="2000-01-03T15:00:00.999999Z"),
                       dict(received_at="2000-01-03T15:00:00")):
            with self.subTest(change=change):
                self.refresh(**change)
                self.reject()

    def test_pin_and_archive(self):
        self.receipt.write_bytes(self.receipt.read_bytes() + b" ")
        self.reject()
        self.refresh()
        self.archive.write_bytes(self.archive.read_bytes() + b" ")
        self.reject()
        self.refresh()
        self.reject()
        self.write(note="../bad")
        self.reject()
        self.write(content=b"a" * 10000)
        self.reject()

    def test_private_only(self):
        self.archive.chmod(0o644)
        self.reject()
        self.archive.chmod(0o600)
        moved = self.receipt.rename(self.root / "other")
        self.receipt.symlink_to(moved)
        self.reject()

    def test_rows(self):
        for bad in (b"", _ROW * 2, _ROW.replace(b"0.15", b"nan"), _ROW.replace(b"0.15", b"0"),
                    _ROW.replace(b",3,", b",1,"), _ROW.replace(b":00,", b":01,"),
                    _ROW.replace(b"09:30", b"10:00"), _ROW.replace(b",2,", b",+2,"),
                    _ROW.replace(b"2000-01-03 09:30", b"1999-10-31 01:30"),
                    _ROW.replace(b"2000-01-03 09:30", b"1999-04-04 02:30")):
            with self.subTest(bad=bad):
                self.write(one=bad)
                self.reject()
        self.write(five=_ROW.replace(b"09:30", b"09:31"))
        self.reject()
