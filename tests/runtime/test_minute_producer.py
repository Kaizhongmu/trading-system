"""Isolated local exports, independent expected packets, and a disposable M3 approval."""
from datetime import timedelta
from math import log
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tests.m3 import test_minute_intake as vectors
from test_application import FIRST, LAST, SETTINGS, fill
from trading_system.core import canonical, decode, digest, instant
from trading_system.runtime import desk, minute_bridge as bridge, minute_producer as producer
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et
from trading_system.runtime.connections import MinutePoll
from trading_system.runtime.result import project
from trading_system.runtime.engine import Engine
from trading_system.shadow_exchange import store_new
from trading_system.slots import MINUTE

END = vectors.END
SECOND = timedelta(seconds=1)
KEYS = ("AAA", "BBB", "CCC")


def location(path):
    stat = path.stat()
    return digest(canonical([str(path), stat.st_dev, stat.st_ino]))


def prefix(end):
    return end.strftime("%Y%m%dT%H%MZ")


def message(pin, key, end):
    return digest(canonical([pin, key, end.isoformat()]))


class Producer(TestCase):
    def setUp(self):
        self.m3 = vectors.Intake()
        self.addCleanup(self.m3.doCleanups)
        self.m3.setUp()
        self.root = self.m3.root
        feeds = self.m3.plan["feeds"]
        self.m3.plan["feeds"] = dict(zip(KEYS, (feeds["A"], feeds["I"], feeds["S"])))
        feeds["A"].update(sector="CCC", adjustment_version="fixture-1")
        self.m3.approve()
        self.pin = self.m3.pin
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.exports, self.verifier = self.home / "exports", self.home / "verification"
        for path in (self.exports, self.verifier):
            path.mkdir(mode=0o700)
        self.start = dict(
            approval=self.pin,
            fixture=True,
            reviewer="fixture-observer",
            verified_at=(END - 2 * MINUTE).isoformat(),
            guard={},
            exports=location(self.exports),
            verification=location(self.verifier),
        )
        self.open()
        self.addCleanup(lambda: self.book.close())

    def open(self):
        self.book = Book(self.home / "book", "fixture")
        self.engine = Engine(self.book, FIRST, LAST)
        self.producer = producer.Producer(self.home)
        self.poller = MinutePoll(self.home, producer=True)

    def configure(self, **changes):
        opening = store_new(self.verifier / "opening.json", canonical(dict(self.start, **changes)))
        self.profile = dict(
            exports=str(self.exports), verification=str(self.verifier), opening_pin=opening
        )
        store_new(self.home / "minute-producer.json", canonical({FIRST: self.profile}))
        store_new(
            self.home / "minutes.json",
            canonical({FIRST: dict(root=str(self.root), approval_pin=self.pin)}),
        )

    def publish(self, end=END, skip=(), **changes):
        for i, key in enumerate(KEYS):
            if key in skip:
                continue
            feed = self.m3.plan["feeds"][key]
            price = 75 + i + ((end - END) // MINUTE) * 0.02
            row = dict(
                symbol=key,
                fixture=True,
                kind=feed["kind"],
                source_ref=feed["source_ref"],
                exchange=feed["exchange"],
                venue_scope=feed["venue_scope"],
                currency="USD",
                price_basis="index_points" if i else "adjusted",
                adjustment_version=feed["adjustment_version"],
                corporate_action_as_of=None if i else end.isoformat(),
                start=(end - MINUTE).isoformat(),
                end=end.isoformat(),
                published_at=(end + SECOND / 4).isoformat(),
                is_final=True,
                is_backfill=False,
                halt_status="trading",
                open=price - 0.003,
                low=price - 0.005,
                high=price + 0.007,
                close=price,
                volume=None if i else 100,
                vwap=price if not i else None,
            )
            row.update(changes.get(key, {}))
            store_new(self.exports / (prefix(end) + "." + key + ".json"), canonical(row) + b"\n")

    def observe(self, end=END, **changes):
        """Independent fixture expectations. Never trust a digest from a producer output."""
        frozen = (self.root / (prefix(end) + ".capture")).read_bytes()
        record = decode(frozen)
        expected = {}
        for key in KEYS:
            original = (self.exports / (prefix(end) + "." + key + ".json")).read_bytes()
            self.assertEqual(record["sources"][key], digest(original))
            source = decode(original)
            generated = record["generated_at"]
            bar = {
                k: source[k]
                for k in (
                    "kind",
                    "open",
                    "high",
                    "low",
                    "close",
                    "volume",
                    "vwap",
                    "source_ref",
                    "venue_scope",
                    "price_basis",
                    "currency",
                    "adjustment_version",
                    "corporate_action_as_of",
                    "halt_status",
                )
            }
            bar.update(
                instrument_id=key,
                session_date=FIRST,
                session="regular",
                spread_bps=None,
                received_at=record["received"][key],
                available_at=generated,
                bar_start=(end - MINUTE).isoformat(),
                bar_end=end.isoformat(),
                missing_fields=["spread_bps"] if key == "AAA" else ["spread_bps", "volume", "vwap"],
            )
            snap = digest(canonical(bar))
            env = dict(
                message_id=message(self.pin, key, end),
                run_id="isolated",
                parent_run_id=None,
                producer="data",
                consumer="part2",
                message_type="markets.bar",
                schema_version="0.1.0",
                as_of=end.isoformat(),
                available_at=generated,
                generated_at=generated,
                ingested_at=generated,
                effective_from=generated,
                valid_until=self.m3.plan["valid_until"],
                time_zone="America/New_York",
                calendar_version=self.m3.plan["calendar_version"],
                versions=dict(
                    data="d",
                    code="c",
                    prompt=None,
                    model=None,
                    factor=None,
                    parameter="LIVE-01",
                    rules="LIVE-01",
                ),
                input_snapshot_refs=[source["source_ref"]],
                status="READY",
                reason_codes=[],
                missing_fields=[],
                quality_ref=None,
                is_backfill=False,
                is_shadow=True,
                review_ref=None,
                approval_ref=self.pin,
                depends_on=[],
                snapshot_hash=snap,
                payload_ref="local:" + snap,
            )
            expected[key] = digest(canonical(env))
        proof = dict(
            approval=self.pin,
            end=end.isoformat(),
            reviewer=self.start["reviewer"],
            capture=digest(frozen),
            verified_at=(end + 2 * SECOND).isoformat(),
            envelopes=expected,
        )
        proof.update(changes)
        store_new(self.verifier / (prefix(end) + ".verified"), canonical(proof))

    def tick(self, end=END, delay=1, **kw):
        at = end + delay * SECOND
        self.m3.now.return_value = at
        return self.producer.tick(
            self.engine, at, SETTINGS, root=self.root, approval_pin=kw.get("pin", self.pin)
        )

    def poll(self, end=END, delay=1):
        at = end + delay * SECOND
        self.m3.now.return_value = at
        with patch("trading_system.runtime.connections.stamp", return_value=at.isoformat()):
            return self.poller.tick(self.engine, at, SETTINGS)

    def stage(self, end=END, **changes):
        self.publish(end, **changes)
        state = self.tick(end)
        self.assertEqual(state["reason_codes"], ["MINUTE_VERIFICATION_PENDING"], state)
        self.assertEqual(state["status"], "WAITING")

    def deliver(self, end=END, **changes):
        self.stage(end, **changes)
        self.observe(end)
        return self.tick(end, 3)

    def test_export_to_prediction_mature_label_and_page_after_restart(self):
        self.configure()
        self.book.select(et(FIRST, "00:00").isoformat(), **SETTINGS)
        fill(self.engine, n=0)
        self.engine.run(through=et(FIRST, "09:30").isoformat())
        for i in range(8):
            end = END + i * MINUTE
            self.publish(end)
            self.assertIsNone(self.poll(end))
            self.observe(end)
            result = self.poll(end, 3)
            self.assertIsNone(self.poll(end, 4))
            self.assertEqual((result["status"], result["rows"]), ("MINUTE_ONLY", 3), result)
            self.assertFalse(result["released"])
            self.assertNotIn("bars", result)
            self.assertEqual(result["producer"]["elapsed_ms"], 3000)
            at = (end + 8 * SECOND).isoformat()
            self.engine.run(through=at)
            if i == 1:
                self.assertEqual(self.book.verify()["labels"], 0)
                slot = self.book.read("slot", FIRST + "/0")
                page = desk.project(self.book, at=at, day=FIRST, slot=0)
                self.assertEqual(page["live"]["prediction"], slot["prediction"])
                self.assertEqual(slot["prediction"]["card_version"], page["card"]["version"])
                self.assertEqual(slot["prediction"]["status"], "RESEARCH_DRIFT")
                self.assertEqual(slot["features"]["raw"]["volume"], 200)
                self.assertIsNone(slot["prediction"]["cost_bps"])
                pending = project(self.book, at, symbol="AAA", day=FIRST, slot=0)
                self.assertEqual(pending["status"], "pending")
                self.assertIsNone(pending["points"][0]["actual_bps"])
                self.assertEqual(pending["prediction_ref"], slot["prediction"]["digest"])
                self.book.close()
                self.open()
                self.assertIsNone(self.poll(end, 9))
        key, _, label = next(self.book.rows("slot", at, labeled=True))
        self.assertEqual(key, FIRST + "/0")
        self.assertAlmostEqual(label["actual_bps"], 10000 * log(75.14 / 75.02), places=9)
        self.assertEqual(self.book.verify()["imports"], 8)
        self.assertEqual(len(self.book.history("minute_pull", at, 20)), 8)
        result = project(self.book, at, symbol="AAA", day=FIRST, slot=0)
        self.assertEqual(result["status"], "mature")
        (point,) = result["points"]
        self.assertAlmostEqual(point["actual_bps"], label["actual_bps"], places=9)
        self.assertAlmostEqual(
            point["model"]["error_bps"], label["actual_bps"] - slot["prediction"]["mean_bps"]
        )
        self.assertEqual(result["model_version"], slot["prediction"]["model_version"])
        self.assertEqual(result["prediction_ref"], pending["prediction_ref"])
        self.assertEqual({row["symbol"] for row in result["input_bars"]}, set(KEYS))
        self.assertEqual(len({row["receipt"] for row in result["input_bars"]}), 1)
        self.assertEqual(project(self.book, pending["as_of"], symbol="AAA", day=FIRST, slot=0), pending)
        self.book.close()
        self.open()
        self.assertEqual(project(self.book, at, symbol="AAA", day=FIRST, slot=0), result)
        self.assertEqual(self.book.read("slot", FIRST + "/0"), slot)

    def test_channel_and_inbox_authority_required(self):
        self.assertEqual(self.tick()["status"], "NO_APPROVED_MINUTE_SOURCE")
        self.configure()
        self.assertEqual(self.tick(pin="0" * 64)["reason_codes"], ["APPROVAL_PIN"])
        path = self.verifier / "opening.json"
        path.write_bytes(path.read_bytes() + b" ")
        self.assertEqual(self.tick()["reason_codes"], ["PRODUCER_OPENING_PIN"])
        self.assertEqual(self.book.verify()["inputs"], 0)

    def test_independent_witness_and_waiting_do_not_rewrite_first_capture(self):
        self.configure()
        self.stage()
        frozen = {p.name: p.stat().st_mtime_ns for p in self.root.iterdir()}
        self.assertEqual(self.tick(delay=1.5)["status"], "WAITING")
        self.book.close()
        self.open()
        self.assertEqual(self.tick(delay=1.8)["status"], "WAITING")
        self.assertEqual(frozen, {p.name: p.stat().st_mtime_ns for p in self.root.iterdir()})
        self.observe()
        result = self.tick(delay=3)
        self.assertEqual(result["rows"], 3, result)
        saved = self.book.verify()
        self.book.close()
        self.open()
        self.assertTrue(self.tick(delay=20)["duplicate"])
        self.assertEqual(self.book.verify(), saved)
        minutes = self.engine.feed.minutes(
            SETTINGS, (END + 4 * SECOND).isoformat(), FIRST, END.isoformat()
        )
        for key in KEYS:
            (row,) = minutes[key]
            self.assertEqual(instant(row["received_at"]), END + SECOND)
            self.assertEqual(instant(row["available_at"]), END + 3 * SECOND)
            self.assertEqual(
                row["envelope"],
                digest((self.root / (message(self.pin, key, END) + ".envelope")).read_bytes()),
            )
        self.assertIsNone(minutes["BBB"][0]["volume"])
        self.assertEqual(self.deliver(END + MINUTE)["rows"], 3)

    def test_external_witness_only_and_clock_bounds(self):
        self.configure()
        self.stage()
        self.observe(envelopes={k: "0" * 64 for k in KEYS})
        self.assertEqual(self.tick(delay=3)["reason_codes"], ["UNVERIFIED_PACKET"])
        self.assertFalse(list(self.root.glob("*.batch")))
        self.assertEqual(self.book.verify()["inputs"], 0)

    def test_missing_index_and_late_arrival_do_not_fill_the_gap(self):
        self.configure()
        self.publish(skip=("BBB",))
        self.assertEqual(self.tick()["reason_codes"], ["MINUTE_EXPORT_MISSING"])
        self.assertEqual(
            self.tick(delay=10)["reason_codes"], ["MINUTE_EXPORT_MISSING", "MINUTE_DEADLINE"]
        )
        self.publish(skip=("AAA", "CCC"))
        self.assertEqual(self.tick(delay=10.001)["reason_codes"], ["LATE_MINUTE"])
        self.publish(END + MINUTE)
        self.assertEqual(self.tick(END + MINUTE)["reason_codes"], ["MINUTE_GAP"])
        self.assertFalse(list(self.root.glob("*.bar")))
        self.assertEqual(self.book.verify()["inputs"], 0)

    def test_damaged_payload_after_verification_is_rejected(self):
        self.configure()
        self.stage()
        self.observe()
        bar = self.root / (message(self.pin, "AAA", END) + ".bar")
        bar.write_bytes(bar.read_bytes() + b"\n")
        self.assertEqual(self.tick(delay=3)["reason_codes"], ["PRODUCER_CHANGED"])
        self.assertEqual(self.book.verify()["inputs"], 0)

    def test_closed_three_way_selection_and_expiry(self):
        self.configure()
        self.assertEqual(self.tick(END - MINUTE)["status"], "APPROVED_SOURCE_ONLY")
        self.assertEqual(self.tick(instant("2026-11-27T18:01:00Z"))["status"], "APPROVED_SOURCE_ONLY")
        self.stage()
        self.observe(verified_at=(END + 4 * SECOND).isoformat())
        self.assertEqual(self.tick(delay=3)["reason_codes"], ["VERIFICATION_CLOCK"])
        self.assertEqual(self.tick(delay=10.001)["reason_codes"], ["LATE_MINUTE"])
        self.assertEqual(self.book.verify()["inputs"], 0)

    def test_preopen_authorization_must_outlive_the_first_close(self):
        self.m3.plan["valid_until"] = END.isoformat()
        self.m3.approve()
        self.pin = self.m3.pin
        self.configure(approval=self.pin)
        self.assertIsNone(self.poll(END - MINUTE, 0))
        self.assertEqual(self.poller.notice["reason_codes"], ["MINUTE_EXPIRY"])
        self.assertEqual(self.book.verify()["imports"], 0)

    def test_opening_guard_cannot_be_cleared_by_restart(self):
        self.configure(guard={"global": ["OFFLINE"], "instruments": {}})
        self.assertIsNone(self.poll(END - MINUTE, 0))
        self.assertEqual(self.poller.notice["reason_codes"], ["OPENING_HOLD"])
        self.assertNotIn("OFFLINE", str(self.poller.notice))
        self.assertEqual(self.deliver()["reason_codes"], ["GLOBAL_GUARD"])
        self.book.close()
        self.open()
        self.assertEqual(self.tick(delay=4)["reason_codes"], ["GLOBAL_GUARD"])
        self.assertEqual(self.book.verify()["inputs"], 0)

    def test_incomplete_receiver_output_never_resealed(self):
        self.configure()
        self.stage()
        self.observe()
        with patch.object(bridge, "_save", side_effect=OSError):
            self.assertEqual(self.tick(delay=3)["reason_codes"], ["DECISION_STORAGE"])
        self.book.close()
        self.open()
        self.assertEqual(self.tick(delay=4)["reason_codes"], ["INCOMPLETE_MINUTE_DECISION"])
        self.assertEqual(self.book.verify()["inputs"], 0)

    def test_exports_must_match_the_approved_roles_and_closed_clock(self):
        self.configure()
        self.publish()
        for key, changes, reason in (
            ("AAA", dict(price_basis="raw"), "EXPORT_SCOPE"),
            ("AAA", dict(is_final=1), "EXPORT_SCOPE"),
            ("AAA", dict(is_backfill=True), "EXPORT_SCOPE"),
            ("AAA", dict(fixture=False), "EXPORT_SCOPE"),
            ("AAA", dict(venue_scope="other"), "EXPORT_SCOPE"),
            ("AAA", dict(adjustment_version="retroactive"), "EXPORT_SCOPE"),
            ("BBB", dict(kind="etf"), "EXPORT_SCOPE"),
            ("CCC", dict(symbol="BBB"), "EXPORT_SCOPE"),
            ("CCC", dict(price_basis="adjusted"), "EXPORT_SCOPE"),
            ("AAA", dict(volume=None), "EXPORT_VOLUME"),
            ("BBB", dict(volume=0.5), "EXPORT_VOLUME"),
            ("AAA", dict(high=5), "OHLC"),
            ("AAA", dict(corporate_action_as_of=(END + SECOND).isoformat()), "EXPORT_ADJUSTMENT"),
            ("BBB", dict(end=(END + MINUTE).isoformat()), "EXPORT_CLOCK"),
            ("CCC", dict(published_at=(END + 2 * SECOND).isoformat()), "EXPORT_CLOCK"),
        ):
            path = self.exports / (prefix(END) + "." + key + ".json")
            original = path.read_bytes()
            with self.subTest(key=key, changes=changes):
                path.write_bytes(canonical(dict(decode(original), **changes)))
                self.assertEqual(self.tick()["reason_codes"], [reason])
                self.assertFalse(list(self.root.glob("*.bar")))
            path.write_bytes(original)
        self.assertEqual(self.book.verify()["inputs"], 0)

    def test_source_unavailable_blocks_and_does_not_reissue(self):
        self.configure()
        self.book.select(et(FIRST, "00:00").isoformat(), **SETTINGS)
        fill(self.engine, n=0)
        self.engine.run(through=et(FIRST, "09:30").isoformat())
        self.publish()
        self.assertIsNone(self.poll())
        self.observe()
        self.assertEqual(self.poll(delay=3)["rows"], 3)
        end = END + MINUTE
        self.publish(end, skip=("CCC",))
        self.assertIsNone(self.poll(end))
        at = (end + 8 * SECOND).isoformat()
        self.engine.run(through=at)
        stopped = project(self.book, at, symbol="AAA", day=FIRST, slot=0)
        self.assertEqual(stopped["status"], "stopped")
        self.assertNotIn("points", stopped)
        final = self.poll(end, 10)
        self.assertEqual(final["reason_codes"], ["MINUTE_EXPORT_MISSING", "MINUTE_DEADLINE"])
        self.book.close()
        self.open()
        self.publish(end, skip=("AAA", "BBB"))
        self.assertIsNone(self.poll(end, 11))
        self.assertEqual(self.book.verify()["imports"], 1)
        self.assertEqual(len(self.book.history("minute_pull", (end + 11 * SECOND).isoformat(), 20)), 2)
        self.assertEqual(project(self.book, at, symbol="AAA", day=FIRST, slot=0), stopped)

    def test_verification_timeout_and_clock_reversal(self):
        self.configure()
        self.stage()
        self.assertEqual(
            self.tick(delay=10)["reason_codes"], ["MINUTE_VERIFICATION_PENDING", "MINUTE_DEADLINE"]
        )
        self.observe()
        self.assertEqual(self.tick(delay=11)["reason_codes"], ["LATE_MINUTE"])
        self.assertFalse(list(self.root.glob("*.batch")))
        self.assertEqual(self.book.verify()["inputs"], 0)

    def test_cannot_resume_with_a_missing_preceding_witness(self):
        self.configure()
        self.assertEqual(self.deliver()["rows"], 3)
        self.book.close()
        self.open()
        (self.verifier / (prefix(END) + ".verified")).rename(self.verifier / "lost")
        self.publish(END + MINUTE)
        self.assertEqual(self.tick(END + MINUTE)["reason_codes"], ["MINUTE_VERIFICATION_LOST"])
        self.assertEqual(self.book.verify()["imports"], 1)

    def test_data_change_between_observation_and_receipt(self):
        self.configure()
        self.stage()
        self.observe()
        path = self.exports / (prefix(END) + ".AAA.json")
        path.write_bytes(path.read_bytes() + b" ")
        self.assertEqual(self.tick(delay=3)["reason_codes"], ["EXPORT_CHANGED"])
        self.assertEqual(self.book.verify()["inputs"], 0)

    def test_replay_and_wrong_environment_never_create_packets(self):
        self.configure(fixture=False)
        self.publish()
        self.assertEqual(self.tick()["reason_codes"], ["PRODUCER_OPENING"])
        replay = Book(self.home / "replay", "replay")
        self.addCleanup(replay.close)
        result = self.producer.tick(
            Engine(replay, FIRST, LAST), END, SETTINGS, root=self.root, approval_pin=self.pin
        )
        self.assertEqual(result["reason_codes"], ["COPY_SEALED_OBSERVATIONS"])
        self.assertFalse(list(self.root.glob("*.source")))

    def test_clock_reversal_or_delayed_first_capture_cannot_generate_a_packet(self):
        self.configure()
        self.publish()
        with patch("trading_system.minute_intake._now", side_effect=[END + SECOND, END, END + SECOND]):
            self.assertEqual(self.tick()["reason_codes"], ["PRODUCER_CLOCK"])
        times = [END + SECOND] * 5 + [END + 11 * SECOND] * 2
        with patch("trading_system.minute_intake._now", side_effect=times):
            self.assertEqual(self.tick()["reason_codes"], ["LATE_MINUTE"])
        self.assertFalse(list(self.root.glob("*.bar")))
        self.assertEqual(self.book.verify()["inputs"], 0)

    def test_arrival_after_prediction_cutoff_keeps_the_original_stop(self):
        self.configure()
        self.book.select(et(FIRST, "00:00").isoformat(), **SETTINGS)
        fill(self.engine, n=0)
        self.engine.run(through=et(FIRST, "09:30").isoformat())
        self.publish()
        self.assertIsNone(self.poll())
        self.observe()
        self.assertEqual(self.poll(delay=3)["rows"], 3)
        end = END + MINUTE
        self.publish(end)
        self.assertIsNone(self.poll(end))
        cutoff = (end + 8 * SECOND).isoformat()
        self.engine.run(through=cutoff)
        original = self.book.read("slot", FIRST + "/0")
        self.assertIsNone(original["prediction"]["mean_bps"])
        self.observe(end, verified_at=(end + 8.5 * SECOND).isoformat())
        self.assertEqual(self.poll(end, 9)["rows"], 3)
        self.assertEqual(
            self.engine.feed.minutes(SETTINGS, cutoff, FIRST, end.isoformat())["AAA"][-1]["end"],
            END.isoformat(),
        )
        for i in (2, 3):
            later = END + i * MINUTE
            self.publish(later)
            self.assertIsNone(self.poll(later))
            self.observe(later)
            self.assertEqual(self.poll(later, 3)["rows"], 3)
        self.engine.run(through=(later + 8 * SECOND).isoformat())
        self.assertEqual(self.book.read("slot", FIRST + "/0"), original)
        # Later observations can be computed, but a previous stop still
        # needs independent clearance before another forecast can issue.
        next_slot = self.book.read("slot", FIRST + "/1")
        self.assertFalse(next_slot["features"]["gaps"])
        self.assertIn("HOLD_ALL", next_slot["prediction"]["gaps"])
        self.assertIsNone(next_slot["prediction"]["mean_bps"])
