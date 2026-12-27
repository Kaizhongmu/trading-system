"""Real polling interval, transaction scope and closed quote arithmetic on synthetic inputs."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import decode
from trading_system.runtime import approved_flow as flow, inputs
from trading_system.runtime.book import Book
from trading_system.runtime.clock import Task, et
from trading_system.runtime.engine import Engine
from trading_system.runtime.service import _wait_for_job
from approved_slot_fixture import DAY, Sample, original
from test_application import FIRST, LAST, SETTINGS, fill
from test_approved_flow import ROUTES, flow_packet, trained


class Dispatch(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.b = Book(Path(tmp.name).resolve() / "fixture", "fixture")
        self.addCleanup(self.b.close)

    def test_idle_poll_never_pushes_a_due_issue_back(self):
        due = et(DAY, "09:32:08")
        first = Task(due, "slot", DAY, "0")
        self.assertEqual(_wait_for_job([], due), 0.45)
        self.assertEqual(_wait_for_job([Task(due, "prepare", DAY)], due), 0.45)
        for ms, expect in ((-50, 0), (0, 0), (1, 0.001), (210, 0.21), (900, 0.45)):
            self.assertEqual(_wait_for_job([first], due - timedelta(milliseconds=ms)), expect)

    def test_quote_priority_wakes_before_seven_seconds_only_for_the_armed_pair(self):
        from types import SimpleNamespace

        due = et(DAY, "09:34:08")
        slot = Task(due, "slot", DAY, "1")
        grant = SimpleNamespace(pair={"method": "quote-first/1"})
        shadow = SimpleNamespace(loaded=(DAY, grant))
        for ms, expected in ((9000, 0.45), (3500, 0.08), (1050, 0.05), (400, 0.4), (0, 0)):
            self.assertEqual(_wait_for_job([slot], due - timedelta(milliseconds=ms), shadow), expected)
        grant.pair = None
        self.assertEqual(_wait_for_job([slot], due - timedelta(milliseconds=1050), shadow), 0.45)

    def test_only_identical_bytes_within_the_job_can_share_decoding(self):
        e = Engine(self.b, FIRST, LAST)
        f = e.feed
        end = et(FIRST, "09:32").isoformat()
        seen = et(FIRST, "09:32:03").isoformat()
        later = et(FIRST, "09:32:05").isoformat()
        write = f.put

        def add(row, **kwargs):
            if row["kind"] == "minute":
                row.update(tags=[{"source": ["first"]}], more={}, notes=[])
            return write(row, **kwargs)

        with patch.object(f, "put", side_effect=add):
            fill(e, n=2)

        def bars(at):
            return f.minutes(SETTINGS, at, FIRST, end)["AAA"]

        def check():
            with patch.object(inputs, "decode", wraps=decode) as decoder:
                initial = bars(seen)[-1]
                calls = decoder.call_count
                self.assertGreaterEqual(calls, 6)
                first = initial["close"]
                initial["close"] = 1
                initial["tags"][0]["source"].append("other")
                initial["notes"].append(0)
                initial["more"]["halted"] = True
                copy = bars(seen)[-1]
                self.assertEqual(
                    (copy["close"], copy["tags"], copy["more"], copy["notes"]),
                    (first, [{"source": ["first"]}], {}, []),
                )
                self.assertEqual(calls, decoder.call_count)
                f.put(dict(copy, high=first + 1, close=first + 1, available_at=later))
                self.assertEqual(bars(later)[-1]["close"], first + 1)
                self.assertEqual(bars(seen)[-1]["close"], first)
                self.assertEqual(decoder.call_count, calls + 1)

        with f.slot_reads():
            self.b.once("issue", later, check)
        self.assertIsNone(f._slot_decoder)
        with self.assertRaisesRegex(ValueError, "STOP"):
            with f.slot_reads():

                def fault():
                    self.assertEqual(bars(later)[-1]["notes"], [])
                    raise ValueError("STOP")

                self.b.once("fault", later, fault)
        self.assertFalse(self.b.has("fault"))
        self.assertIsNone(f._slot_decoder)
        self.b.verify()

    def test_full_history_reuses_only_arithmetic_and_reopens_the_proof(self):
        s = Sample(self.b, alter=dict(controls=ROUTES))
        trained(self.b, s)
        row = s.activate()
        i = 1
        s.deliver(i)
        _, sig, ev = original(i, s.event)
        seen = flow_packet(s, i, sig, ev)
        with patch.object(flow, "normalize_seasonal", wraps=flow.normalize_seasonal) as numerical:
            s.e.shadow.prime(s.e, seen)
            self.assertEqual(numerical.call_count, 1)
            rec = s.slot(i)
            self.assertEqual(numerical.call_count, 1)
        self.assertIsNone(s.e.shadow._flow_warm)
        self.assertIsNone(s.e.feed._slot_decoder)
        control = rec["ofi_control"]
        self.assertEqual(control["norm"]["observations"], 252)
        direct = flow._normalize(s.e, row, control["raw"])
        self.assertEqual(control["norm"], direct)
        self.assertAlmostEqual(control["mean_bps"], direct["value"] * 2 / 1.1)
        self.b.verify()

    def test_changed_arithmetic_cannot_overrule_the_originals(self):
        s = Sample(self.b, alter=dict(controls=ROUTES))
        row = s.activate()
        s.deliver(1)
        _, sig, ev = original(1, s.event)
        seen = flow_packet(s, 1, sig, ev)
        s.e.shadow.prime(s.e, seen)
        memo = s.e.shadow._flow_warm[1]
        memo["result"].update(value=99, observations=252)
        with patch.object(flow, "normalize_seasonal", wraps=flow.normalize_seasonal) as numerical:
            control = s.slot(1)["ofi_control"]
            self.assertEqual(numerical.call_count, 1)
        self.assertEqual(control["norm"]["observations"], 0)
        self.assertIsNone(control["norm"]["value"])
        self.assertEqual(control["norm"], flow._normalize(s.e, row, control["raw"]))
        self.b.verify()
