"""Anonymous arithmetic only. Real archives do not participate in these tests."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import zipfile

from trading_system import ordinal_replay as replay
from trading_system.core import digest
from trading_system.observations import log_bps


def tape(i, length):
    return [dict(open=100+(j*i % 3), close=101+((j+1)*(i+1) % 17)) for j in range(length)]


class Ordinal(TestCase):
    def test_calendar_and_counts(self):
        calendar = replay._calendar()
        self.assertEqual((len(calendar), sum(calendar.values())), (704, 273480))
        self.assertNotIn("2018-12-05", calendar)
        self.assertEqual(calendar["2018-12-24"], 210)
        self.assertEqual(list(calendar)[::703], ["2017-01-03", "2019-10-18"])
        for a, b, n in ((254,643,69060), (645,704,10680), (392,643,44586)):
            self.assertEqual(sum((length-36)//2+1 for length in list(calendar.values())[a-1:b]), n)

    def test_bounded_read_and_rejection(self):
        calendar = {"2017-01-03":2}
        lines = [b"01/03/2017,0930,3,4,2,3,0\r\n", b"01/03/2017,0931,3,4,2,4,0\r\n"]
        raw = replay._HEADER+b"".join(lines)
        expected = {"2017-01-03":[dict(open=3.,close=3.),dict(open=3.,close=4.)]}
        with TemporaryDirectory() as temp, patch.object(replay, "_calendar", return_value=calendar):
            path = Path(temp).resolve()/"sample.zip"
            def archive(extra=False):
                with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as z:
                    z.writestr("S&P 500 Index/SPX.txt", raw)
                    if extra:
                        z.writestr("other", b"")
                path.chmod(0o600)
                return digest(path.read_bytes())
            self.assertEqual(replay._load(path, archive()), expected)
            with self.assertRaises(ValueError):
                replay._load(path, "0"*64)
            with self.assertRaises(ValueError):
                replay._load(path, archive(True))
        for bad in (raw[:-1], raw+lines[0], raw.replace(b"0931",b"0930"), raw.replace(b"03/2017",b"04/2017"),
                    raw.replace(b",3,4",b",5,4"), raw.replace(b",0\r",b",1\r"), raw.replace(b",2,",b",nan,")):
            with self.assertRaises(ValueError):
                replay._read_rows(BytesIO(bad), calendar)

    def test_prefix_horizon_and_inputs(self):
        for length, count in ((390,178), (210,88)):
            raw = tape(5,length)
            records = replay._freeze(raw, None)
            examples, _ = replay._reveal("day", raw, records, train=True, score=False)
            self.assertEqual((len(records), len(examples)), (count+14, count))
            self.assertEqual((examples[0][1], examples[-1][1]), (30, length-6))
            f = examples[0][3]
            for x, start in zip(f, (raw[28]["open"],raw[24]["close"],raw[14]["close"],raw[0]["open"])):
                self.assertEqual(x, log_bps(start,raw[29]["close"]))
            self.assertEqual(examples[0][-1], log_bps(raw[29]["close"],raw[35]["close"]))
            raw[-1]["close"] += 10
            self.assertEqual(replay._freeze(raw,None), records)
            changed, _ = replay._reveal("day",raw,records,train=True,score=False)
            self.assertEqual(examples[:-1], changed[:-1])
            self.assertNotEqual(examples[-1][-1], changed[-1][-1])
            with self.assertRaises(ValueError):
                replay._reveal("day", raw[:-1], records, train=True, score=False)

    def test_full_calendar_short_arithmetic_tapes(self):
        # One synthetic feature vector per date to exercise all 392 actual refits quickly.
        days = list(replay._calendar())
        def run(alter):
            tapes = {d:tape(j,36) for j,d in enumerate(days) if j != 643}
            if alter is not None:
                tapes[days[alter]][-1]["close"] += 7
            written = {}
            def save(name,data):
                if name.endswith(".forecast.json"):
                    self.assertNotIn("actual_bps", data["records"][-1])
                if name.endswith(".review.json"):
                    self.assertIn(name[:10]+".forecast.json", written)
                    self.assertEqual(data["results"][-1]["horizon_end"],36)
                written[name] = digest(replay.canonical(data))
                return written[name]
            return replay._run(tapes, save)
        report, changed, frozen, first = run(None), run(253), run(644), run(0)
        self.assertEqual(report["embargo_days"], [days[252], days[643]])
        self.assertEqual(report["warmup_days"], days[:252])
        self.assertEqual(report["scope"], "INDEX_PRICE_ONLY")
        self.assertEqual(report["day_credit"], 0)
        self.assertEqual(len(report["days"]),390)
        self.assertEqual(len(report["frozen_evaluation"]["days"]),60)
        for i,r in enumerate(report["days"]):
            self.assertEqual((r["first_day"], r["through"],r["fit_rows"]), (days[i],days[i+251],252))
        for row in report["frozen_evaluation"]["days"]:
            self.assertEqual((row["first_day"],row["through"]), (days[391],days[642]))
            self.assertEqual((row["version"],row["updated_version"]), (report["final_version"],None))
            self.assertEqual(row["added_rows"],0)
        # Initial row #1 is outside the window by prediction #255.
        self.assertEqual(report["final_version"], changed["final_version"])
        self.assertNotEqual(report["initial_version"], first["initial_version"])
        self.assertEqual(report["days"][1]["version"],first["days"][1]["version"])
        self.assertEqual(report["initial_version"],changed["initial_version"])
        self.assertEqual(report["days"][0]["forecast_sha256"], changed["days"][0]["forecast_sha256"])
        self.assertEqual(report["days"][1]["version"],changed["days"][1]["version"])
        self.assertNotEqual(report["days"][2]["version"],changed["days"][2]["version"])
        self.assertEqual(report["days"], frozen["days"])
        self.assertEqual(report["final_version"], frozen["final_version"])
        self.assertNotEqual(report["frozen_evaluation"]["metrics"],frozen["frozen_evaluation"]["metrics"])

    def test_prefix_recovery(self):
        with TemporaryDirectory() as temp, patch.object(replay,"_load",return_value={}), patch.object(
                replay,"_run",side_effect=lambda tapes,save:dict(initial=save("initial.json",{"n":1}))):
            root = Path(temp).resolve()
            out = root/"output"
            out.mkdir(mode=0o700)
            args = root/"sample.zip","0"*64,out
            base = replay.replay(*args)
            self.assertEqual(base,replay.replay(*args,verify=True))
            (out/"summary.json").rename(root/"last")
            with self.assertRaises(ValueError):
                replay.replay(*args,verify=True)
            self.assertFalse((out/"summary.json").exists())
            self.assertEqual(base,replay.replay(*args))
            (out/"initial.json").rename(root/"saved")
            with self.assertRaises(ValueError):
                replay.replay(*args)
            self.assertFalse((out/"initial.json").exists())
            (root/"saved").rename(out/"initial.json")
            (out/"initial.json").write_bytes(b"{}")
            with self.assertRaises(ValueError):
                replay.replay(*args)
