"""Archive tests on generated edge values only. Run with the same optional Arrow stack as replay."""
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pyarrow as pa

from trading_system import depth_archive as reader


OPEN = "2021-07-01T09:30:00-04:00"
STAMP = pa.timestamp("us", tz="UTC")
WINDOW = 4680


def fixture():
    start = datetime(2021, 7, 1, 9, 30, tzinfo=timezone.utc)
    data = {k: [1.] * WINDOW for k in reader._NUMERIC}
    data.update(ts=pa.array([start + timedelta(seconds=5*i) for i in range(1, WINDOW+1)], type=STAMP),
                halted=[False] * WINDOW, depth5_truncated=[False] * WINDOW,
                midquote=[100.] * WINDOW)
    data["depth0_bid"][383] = 2.
    return pa.table(data)


def with_value(tape, field, i, new):
    c = tape[field]
    data = c.to_pylist()
    data[i] = new
    return tape.set_column(tape.schema.get_field_index(field), field, pa.array(data, type=c.type))


def decode(tape, cutoff=""):
    return reader._extract(tape, dict(data_end=cutoff, sha256="test"), dict(open_at=OPEN))


class FastRead(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = fixture()

    def same(self, tape, cutoff=""):
        actual = decode(tape, cutoff)
        with patch.object(reader, "_complete", return_value=None):
            self.assertEqual(actual, decode(tape, cutoff))
        return actual

    def test_common_day_and_multiple_chunks(self):
        for t in (self.t, pa.concat_tables([self.t.slice(0,350), self.t.slice(350)])):
            self.assertIsNotNone(reader._complete(t, OPEN, ""))
            r = self.same(t)
            self.assertEqual([k for k,v in r["flags"].items() if v], [384])
            self.assertIs(type(r["flags"][408]), bool)
            self.assertTrue(r["complete"])

    def test_wall_clock_not_timezone_conversion(self):
        # Source clock is NY wall time despite the UTC tag.
        self.assertIsNotNone(reader._complete(self.t,"2021-07-01T13:30:00Z",""))
        self.assertIsNone(reader._complete(self.t,"2021-07-01T09:30:00Z",""))
        a = self.t["ts"][1000].as_py()
        for dt in (timedelta(seconds=5), timedelta(microseconds=-1)):
            bad = with_value(self.t,"ts",1000,a+dt)
            self.assertIsNone(reader._complete(bad, OPEN, ""))
            r = self.same(bad)
            self.assertEqual((r["reason"],len(r["mid"])), ("TIME_DISCONTINUITY",1000))
        pos = self.t.schema.get_field_index("ts")
        nanos = self.t.set_column(pos, "ts", self.t["ts"].cast(pa.timestamp("ns", tz="UTC")))
        self.assertIsNone(reader._complete(nanos, OPEN, ""))
        self.same(nanos)

    def test_decimal_and_spread_boundaries(self):
        for name,value,reason in [
            ("midquote",119.,None), ("midquote",119.999_999_999_99,None),
            ("midquote",120.,"ABRUPT_MIDPOINT"), ("midquote",80.,"ABRUPT_MIDPOINT"),
            ("spread",10000.,"EXTREME_SPREAD"), ("spread",-1.,"UNVERIFIED_SPREAD")]:
            tape = with_value(self.t,name,4679,value)
            self.assertIsNone(reader._complete(tape, OPEN, ""))
            self.assertEqual(self.same(tape)["reason"],reason)
        self.assertIsNotNone(reader._complete(with_value(self.t,"midquote",4679,118.), OPEN, ""))

    def test_stop_on_first_flaw_and_keep_prior_slot(self):
        for name,x,reason in [
            ("halted",True,"HALT_OR_UNKNOWN"), ("halted",None,"HALT_OR_UNKNOWN"),
            ("depth5_truncated",True,"DEPTH_TRUNCATED"), ("depth0_ask",None,"UNVERIFIED_DEPTH"),
            ("depth5_bid",float("nan"),"UNVERIFIED_DEPTH"), ("midquote",float("inf"),"INVALID_MIDPOINT"),
            ("midquote",0.,"INVALID_MIDPOINT")]:
            bad = with_value(self.t,name,384,x)
            self.assertIsNone(reader._complete(bad, OPEN, ""))
            r = self.same(bad)
            self.assertEqual((r["flags"],len(r["mid"]),r["reason"]), ({384:True},384,reason))

    def test_source_cut_and_short_tape(self):
        for tape,cut,reason in [(self.t,"10:02:00","SOURCE_TRUNCATED"),
                                (self.t.slice(0,384),"","SHORT_TAPE")]:
            self.assertIsNone(reader._complete(tape, OPEN, cut))
            r = self.same(tape,cut)
            self.assertEqual((r["flags"],len(r["mid"]),r["reason"]), ({384:True},384,reason))


if __name__ == "__main__":
    unittest.main()
