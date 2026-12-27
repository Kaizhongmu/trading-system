"""A previous receiver wrote the bars, but the slot had not yet been issued."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.runtime import approved_view, desk, minute_bridge as bridge
from trading_system.runtime.book import Book
from trading_system.runtime.engine import Engine
from trading_system.runtime.result import project

from approved_slot_fixture import (
    DAY as APPROVED_DAY,
    SETTINGS as APPROVED_SETTINGS,
    Sample,
    stocks,
    original as slot_inputs,
)
import test_minute_stream as source
from test_minute_stream import base, et, DAY, END, SECOND, MINUTE, SETTINGS


class Recovery(TestCase):
    def legacy(self, symbol, *, restart=True):
        stream = source.Stream()
        self.addCleanup(stream.doCleanups)
        opening = {"global": None, "instruments": {symbol: ["PRESERVED_HOLD"]}} if symbol else {}
        original = base.Producer.configure
        with patch.object(base.Producer, "configure", lambda c: original(c, guard=opening)):
            stream.setUp()
        c = stream.c
        c.book.select(et(DAY, "00:00").isoformat(), **SETTINGS)
        base.fill(c.engine, n=0)
        c.engine.run(through=et(DAY, "09:30").isoformat())
        with patch.object(bridge.intake, "_index_held", return_value=False):
            for t in (END, END + MINUTE):
                result = stream.deliver(t)
                self.assertEqual(result["status"], "PARTIAL_MINUTE" if symbol else "MINUTE_ONLY")
        self.assertIsNone(c.book.read("slot", DAY + "/0"))
        self.assertEqual(c.book.verify()["imports"], 2)
        if restart:
            stream.reopen()
        return c

    def dispatch(self, c):
        t = END + MINUTE
        self.assertIsNone(c.poll(t, 5))
        before = c.book.verify()
        now = (t + 8 * SECOND).isoformat()
        c.engine.run(through=now)
        rec = c.book.read("slot", DAY + "/0")
        result = project(c.book, now, symbol="AAA", day=DAY, slot=0)
        after = c.book.verify()
        for key in ("imports", "inputs"):
            self.assertEqual(before[key], after[key])
        self.assertIsNotNone(rec)
        c.book.close()
        c.open()
        c.engine.run(through=now)
        self.assertEqual(c.book.verify(), after)
        self.assertEqual(project(c.book, now, symbol="AAA", day=DAY, slot=0), result)
        return rec, result, now

    def test_existing_minute_receipt_cannot_let_an_index_hold_into_a_new_slot(self):
        for key in ("BBB", "CCC", "ZZZ"):
            with self.subTest(key=key):
                c = self.legacy(key)
                rec, out, now = self.dispatch(c)
                if key == "ZZZ":
                    self.assertEqual(out["status"], "pending")
                    self.assertIsNotNone(rec["prediction"]["mean_bps"])
                    continue
                self.assertEqual(out["status"], "stopped")
                for side in ("prediction", "frozen"):
                    if rec[side]:
                        self.assertIn("MARKET_MINUTE_GUARD", rec[side]["gaps"])
                        self.assertIsNone(rec[side].get("mean_bps"))
                self.assertEqual(c.book.verify()["pending"], 0)
                self.assertEqual(c.book.latest("incident", now)["scope"], "ALL")
                v = desk.project(c.book, at=now)
                self.assertIsNone(v["series"][0][2])

    def test_lost_or_changed_old_evidence_stops_both_minutes_without_reimport(self):
        for suffix in (".decision", ".receipt", ".batch", ".bar", "approval.json"):
            with self.subTest(suffix=suffix):
                c = self.legacy("ZZZ")
                path = next(c.root.glob("*" + suffix))
                path.write_bytes(path.read_bytes() + b" ")
                rec, out, _ = self.dispatch(c)
                self.assertEqual(out["status"], "stopped")
                self.assertIn("MARKET_MINUTE_EVIDENCE", rec["prediction"]["gaps"])

    def shadow(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve()
        book = Book(home / "fixture", "fixture")
        self.addCleanup(book.close)
        s = Sample(book, event="current")
        self.assertTrue(s.activate()["slot_ready"])
        return s

    def test_intact_and_withdrawn_producer_packets_on_first_use(self):
        for kind in (
            "opening",
            "verified",
            "capture",
            "source",
            "bar",
            "envelope",
            "stream",
            "export",
            "intact",
        ):
            with self.subTest(kind=kind):
                c = self.legacy(None)
                if kind != "intact":
                    if kind == "opening":
                        path = c.verifier / "opening.json"
                    elif kind == "verified":
                        path = next(c.verifier.glob("*.verified"))
                    elif kind in ("stream", "export"):
                        path = next(c.exports.glob("*.jsonl" if kind == "stream" else "*.json"))
                    else:
                        path = next(c.root.glob("*." + kind))
                    path.rename(path.with_suffix(".missing"))
                rec, out, _ = self.dispatch(c)
                if kind == "intact":
                    self.assertEqual(out["status"], "pending")
                else:
                    self.assertEqual(out["status"], "stopped")
                    self.assertIn("MARKET_MINUTE_EVIDENCE", rec["prediction"]["gaps"])

    def test_each_publication_reopens_original_content_and_permissions(self):
        c = self.legacy(None)
        end = END + MINUTE
        at = (end + 8 * SECOND).isoformat()
        restored = c.engine.restored_minutes

        def read():
            return restored.gap(SETTINGS, at, DAY, end)

        self.assertIsNone(read())
        self.assertEqual(len(restored.checked), 6)
        self.assertIsNone(read())
        for channel, suffix in (
            (c.root, ".bar"),
            (c.root, ".envelope"),
            (c.root, ".source"),
            (c.root, ".decision"),
            (c.root, ".receipt"),
            (c.root, ".batch"),
            (c.root, ".capture"),
            (c.verifier, ".verified"),
            (c.exports, ".json"),
            (c.exports, ".jsonl"),
        ):
            with self.subTest(suffix=suffix):
                path = sorted(channel.glob("*" + suffix))[0]
                raw = path.read_bytes()
                path.write_bytes(b" " + raw[1:])
                self.assertEqual(read(), "MARKET_MINUTE_EVIDENCE")
                path.write_bytes(raw)
                path.chmod(0o644)
                self.assertEqual(read(), "MARKET_MINUTE_EVIDENCE")
                path.chmod(0o600)
                self.assertIsNone(read())
        self.assertEqual(c.book.verify()["imports"], 2)

    def test_preload_only_transforms_closed_exports_between_minutes(self):
        from trading_system.runtime.clock import Task
        from trading_system.runtime import minute_producer_source as source

        c = self.legacy(None)
        restored = c.engine.restored_minutes
        due = END + MINUTE + 8 * SECOND
        task = Task(due, "slot", DAY, "0")
        with patch.object(source, "_packet", wraps=source._packet) as build:
            for delta in (1, 9, 40, 52):
                restored.prepare_recovery(task, END + delta * SECOND)
            self.assertEqual(build.call_count, 0)
            restored.prepare_recovery(task, END + 20 * SECOND)
            self.assertEqual(build.call_count, 3)
            self.assertFalse(restored.checked)
            self.assertIsNone(c.book.read("slot", DAY + "/0"))
            restored.prepare_recovery(task, END + 25 * SECOND)
            rec, out, _ = self.dispatch(c)
            self.assertEqual(build.call_count, 6)
        self.assertEqual(out["status"], "pending")
        self.assertIsNotNone(rec["prediction"]["mean_bps"])
        self.assertFalse(restored._conversions)

    def test_preload_never_substitutes_for_source_or_reviewer_at_issue(self):
        from trading_system.runtime.clock import Task

        for what in ("witness", "original", "receipt", "stream", "profile", "bar", "envelope"):
            with self.subTest(what=what):
                c = self.legacy(None)
                r = c.engine.restored_minutes
                task = Task(END + MINUTE + 8 * SECOND, "slot", DAY, "0")
                r.prepare_recovery(task, END + 20 * SECOND)
                self.assertEqual(len(r._conversions), 3)
                if what == "profile":
                    p = c.home / "minute-producer.json"
                    p.rename(p.with_suffix(".held"))
                else:
                    root, pattern = dict(
                        witness=(c.verifier, "*.verified"),
                        original=(c.exports, "*.json"),
                        receipt=(c.root, "*.receipt"),
                        stream=(c.exports, "*.jsonl"),
                        bar=(c.root, "*.bar"),
                        envelope=(c.root, "*.envelope"),
                    )[what]
                    p = sorted(root.glob(pattern))[0]
                    raw = p.read_bytes()
                    if what == "stream":
                        p.write_bytes(b" " + raw[1:])
                    else:
                        p.write_bytes(raw + b" ")
                rec, out, _ = self.dispatch(c)
                self.assertEqual(out["status"], "stopped")
                self.assertIn("MARKET_MINUTE_EVIDENCE", rec["prediction"]["gaps"])
                self.assertFalse(r._conversions)

    def test_capture_without_producer_receipt_cannot_be_treated_as_direct_delivery(self):
        c = self.legacy(None)
        read = c.book.read

        def interrupted(topic, key):
            if topic == "minute_pull":
                return None
            return read(topic, key)

        with patch.object(c.book, "read", side_effect=interrupted):
            rec, out, _ = self.dispatch(c)
        self.assertEqual(out["status"], "stopped")
        self.assertIn("MARKET_MINUTE_EVIDENCE", rec["prediction"]["gaps"])

    def test_issuer_rechecks_independent_witness_even_before_restart(self):
        c = self.legacy(None, restart=False)
        p = next(c.verifier.glob("*.verified"))
        p.write_bytes(p.read_bytes() + b" ")
        rec, out, _ = self.dispatch(c)
        self.assertEqual(out["status"], "stopped")
        self.assertIn("MARKET_MINUTE_EVIDENCE", rec["prediction"]["gaps"])

    def test_approved_slot_also_checks_legacy_guard_without_a_poll_job(self):
        s = self.shadow()
        # Use the original signed partial verdict, with no minute_pull summary.
        stocks._receiver(s.root, s.pin).guard._trip("SC", ("PAUSED",))
        with patch.object(bridge.intake, "_index_held", return_value=False):
            _, _, evaluation = slot_inputs(0, s.event)
            stocks.deliver(
                s.root, s.pin, s.e.feed, APPROVED_SETTINGS, evaluation, expected="PARTIAL_MINUTE"
            )
        s.deliver(0, prices=False)
        book = s.e.b
        s.reopen(book)
        s.e.shadow.prime(s.e, et(APPROVED_DAY, "09:32") + 4 * SECOND)
        rec = s.slot(0)
        self.assertIn("MARKET_MINUTE_GUARD", rec["forecast"]["reason_codes"])
        self.assertNotEqual(rec["forecast"]["kind"], "PREDICTION")
        self.assertIsNone(approved_view.current(book, rec["at"], enabled=True).get("live"))
        self.assertEqual(book.verify()["imports"], 2)

    def test_receipt_withdrawn_after_local_estimate_stops_independent_release(self):
        s = self.shadow()
        s.deliver(0)
        path = sorted(s.root.glob("*.receipt"))[-1]
        ordinary = s.e.slot

        def withdraw(*args, **kwargs):
            out = ordinary(*args, **kwargs)
            self.assertTrue(s.e.restored_minutes.checked)
            path.rename(path.with_suffix(".held"))
            return out

        with patch.object(s.e, "slot", side_effect=withdraw):
            result = s.slot(0)
        self.assertIn("MARKET_MINUTE_EVIDENCE", result["forecast"]["reason_codes"])
        view = approved_view.project(s.e.b, result["at"], day=APPROVED_DAY, symbol="AA", slot=0)
        self.assertEqual((view["status"], view["uses"]), ("stopped", 0))

    def test_prime_does_not_freeze_permission_before_dispatch(self):
        for kind in ("batch", "bar", "envelope"):
            with self.subTest(kind=kind):
                s = self.shadow()
                s.deliver(0)
                s.reopen(s.e.b)
                s.e.shadow.prime(s.e, et(APPROVED_DAY, "09:32") + 4 * SECOND)
                path = next(s.root.glob("*." + kind))
                path.write_bytes(path.read_bytes() + b" ")
                rec = s.slot(0)
                self.assertIn("MARKET_MINUTE_EVIDENCE", rec["forecast"]["reason_codes"])
                self.assertNotEqual(rec["forecast"]["kind"], "PREDICTION")
                self.assertIsNone(approved_view.current(s.e.b, rec["at"], enabled=True).get("live"))

    def test_restart_does_not_use_a_later_interruption_to_reject_an_earlier_issue(self):
        s = self.shadow()
        s.deliver(0)
        at = et(APPROVED_DAY, "09:32:08")
        later = at + SECOND
        s.e.feed.put(
            dict(
                fixture=True,
                kind="minute",
                symbol="AA",
                day=APPROVED_DAY,
                source="notice",
                start=et(APPROVED_DAY, "09:31").isoformat(),
                end=et(APPROVED_DAY, "09:32").isoformat(),
                available_at=later.isoformat(),
                halt_status="halted",
            )
        )
        s.reopen(s.e.b)
        rec = s.slot(0)
        self.assertEqual(rec["forecast"]["kind"], "PREDICTION")
        self.assertIn("live", approved_view.current(s.e.b, at.isoformat(), enabled=True))
        self.assertNotIn("live", approved_view.current(s.e.b, later.isoformat(), enabled=True))
        s.e.b.verify()

    def test_historical_replay_never_opens_live_m3_documents(self):
        with TemporaryDirectory() as d:
            book = Book(Path(d).resolve() / "replay", "replay")
            try:
                engine = Engine(book, DAY, DAY)
                with patch(
                    "trading_system.runtime.minute_resume.minute_source", side_effect=AssertionError
                ):
                    self.assertIsNone(engine.restored_minutes.gap(SETTINGS, END.isoformat(), DAY, END))
            finally:
                book.close()
