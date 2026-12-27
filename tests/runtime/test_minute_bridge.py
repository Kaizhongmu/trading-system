"""Synthetic M3 messages in disposable, fixture-only workspaces."""
from datetime import timedelta
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tests.m3 import test_minute_intake as vectors
from trading_system.core import canonical, decode, digest, instant
from trading_system.runtime import minute_bridge as bridge, signal
from trading_system.runtime.book import Book, selection
from trading_system.runtime.connections import MinutePoll
from trading_system.runtime.engine import Engine
from trading_system.runtime.inputs import Feed
from trading_system.shadow_exchange import store_new
from trading_system.slots import MINUTE
from trading_system.trading_clock import calendar_rows

END = vectors.END
SECOND = timedelta(seconds=1)
DAY = END.date().isoformat()
SETTINGS = selection("A", "I", "S")


class MinuteBridge(TestCase):
    def setUp(self):
        self.m3 = vectors.Intake()
        self.addCleanup(self.m3.doCleanups)
        self.m3.setUp()
        self.root = self.m3.root
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.open_book()

    def open_book(self):
        self.book = Book(self.home / "fixture", "fixture")
        self.addCleanup(self.book.close)
        self.feed = Feed(self.book)

    def push(self, end=END, *, delay=1, **options):
        pins = self.m3.packets(end, **options)
        self.m3.now.return_value = end + delay * SECOND
        return bridge.receive(self.m3.receiver, end=end.isoformat(), verified_packets=pins, fixture=True)

    def pull(self, at=END + 3 * SECOND, settings=SETTINGS):
        return bridge.pull(
            self.feed, self.root, at=at.isoformat(), settings=settings, approval_pin=self.m3.pin
        )

    def path(self, suffix, end=END):
        return self.root / (end.strftime("%Y%m%dT%H%MZ") + "." + suffix)

    def rows(self, at=END + 3 * SECOND, end=END):
        return self.feed.minutes(SETTINGS, at.isoformat(), DAY, end.isoformat())

    def test_opt_in_selection_and_approval(self):
        at = END.isoformat()
        for root, pin in ((None, None), (self.root, None), (self.root, "0" * 64)):
            report = bridge.pull(self.feed, root, at=at, settings=SETTINGS, approval_pin=pin)
            self.assertEqual(report["status"], "NO_APPROVED_MINUTE_SOURCE")
            self.assertFalse(report["released"])
        self.assertEqual(self.pull(END - SECOND)["status"], "APPROVED_SOURCE_ONLY")
        self.assertEqual(self.pull(instant("2026-11-27T18:01:00Z"))["status"], "APPROVED_SOURCE_ONLY")
        self.assertEqual(
            self.pull(instant("2026-11-28T14:31:00Z"))["status"], "NO_APPROVED_MINUTE_SOURCE"
        )
        self.push()
        for wrong in (selection("A", "S", "I"), selection("C", "I", "S"), selection("A", "I", "B")):
            self.assertEqual(self.pull(settings=wrong)["reason_codes"], ["MINUTE_SELECTION"])
        (self.root / "approval.json").chmod(0o644)
        self.assertEqual(self.pull()["status"], "NO_APPROVED_MINUTE_SOURCE")
        self.assertEqual(self.book.verify()["inputs"], 0)

    def test_receiver_receipt_alone_does_not_permit_use(self):
        self.assertEqual(self.m3.read(self.m3.packets())["status"], "MINUTE_ONLY")
        self.assertTrue(self.path("receipt").exists())
        self.assertEqual(self.pull()["status"], "WAITING")
        self.assertEqual(self.pull(END + 11 * SECOND)["reason_codes"], ["LATE_MINUTE"])
        self.assertEqual(self.book.verify()["inputs"], 0)

    def test_index_in_restored_instruments_blocks_the_entire_approved_plan(self):
        feeds = self.m3.plan["feeds"]
        feeds["OTHER"] = dict(feeds["S"])
        feeds["B"]["sector"] = "OTHER"
        self.m3.approve()
        self.m3.guard._trip("OTHER", ("HELD",))
        result = self.push()
        self.assertEqual(result["status"], "BLOCKED")
        self.assertNotIn("bars", result)
        self.assertIn("INDEX_GUARD", self.m3.guard.snapshot()["global"])
        self.assertEqual(self.pull()["reason_codes"], ["GLOBAL_GUARD"])
        self.assertEqual(self.book.verify()["imports"], 0)

    def test_legacy_partial_decision_cannot_restore_index_bars_on_restart(self):
        # Emulate an older verdict where only the named index was held.
        self.m3.guard._trip("I", ("HELD",))
        with patch.object(bridge.intake, "_index_held", return_value=False):
            self.assertEqual(self.push()["status"], "PARTIAL_MINUTE")
        self.book.close()
        self.open_book()
        self.assertEqual(self.pull()["reason_codes"], ["GLOBAL_GUARD"])
        self.assertEqual(self.book.verify()["inputs"], 0)

    def test_independent_pins_and_guard_are_required(self):
        self.m3.packets()
        result = bridge.receive(
            self.m3.receiver, end=END.isoformat(), verified_packets=set(), fixture=True
        )
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(self.pull()["reason_codes"], ["GLOBAL_GUARD"])
        self.assertEqual(self.book.verify()["inputs"], 0)

    def test_healthy_trio_and_observation_times_survive_restart(self):
        original = self.push()
        self.assertEqual(self.pull(END)["status"], "WAITING")
        result = self.pull()
        self.assertEqual((result["status"], result["rows"]), ("MINUTE_ONLY", 3))
        self.assertFalse(result["released"])
        self.assertEqual(result["ofi_mode"], "MISSING")
        self.assertNotIn("bars", result)
        self.assertFalse(any(self.rows(END + 2 * SECOND).values()))
        rows = self.rows()
        self.assertIsNone(rows["I"][0]["volume"])
        self.assertIn("volume", rows["I"][0]["upstream_missing"])
        self.assertEqual(rows["A"][0]["adjustment"], "adjusted")
        self.assertEqual(rows["S"][0]["instrument_kind"], "sector_index")
        for key, (row,) in rows.items():
            self.assertTrue(row["fixture"])
            self.assertEqual(row["receipt"], original["receipt"])
            self.assertEqual(row["bar_hash"], original["bars"][key]["expected_hash"])
            self.assertEqual(instant(row["upstream_at"]), END)
            self.assertEqual(instant(row["stored_at"]), END + SECOND)
            self.assertEqual(instant(row["checked_at"]), END + SECOND)
            self.assertEqual(instant(row["available_at"]), END + 3 * SECOND)
        ledger = self.book.verify()
        self.book.close()
        self.open_book()
        self.assertEqual(self.book.verify(), ledger)
        again = self.pull(END + 20 * SECOND)
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["rows"], 0)
        self.assertEqual(self.book.verify(), ledger)
        self.assertEqual(self.rows(), rows)
        self.push(END + MINUTE)
        self.assertEqual(self.pull(END + MINUTE + 3 * SECOND)["rows"], 3)
        self.assertEqual(self.book.verify()["imports"], 2)

    def test_conflict_is_enforced_only_when_the_second_receipt_is_available(self):
        self.push()
        cutoff = END + 3 * SECOND
        later = cutoff + timedelta(microseconds=1)
        self.feed.put(
            dict(
                fixture=True,
                kind="minute",
                symbol="A",
                day=DAY,
                source="notice",
                start=(END - MINUTE).isoformat(),
                end=END.isoformat(),
                available_at=later.isoformat(),
                halt_status="halted",
            )
        )
        self.assertEqual(self.pull(cutoff)["rows"], 3)
        self.assertTrue(self.pull(cutoff)["duplicate"])
        self.assertEqual(self.pull(later)["reason_codes"], ["MINUTE_CONFLICT"])
        self.assertEqual(self.rows(later)["A"][-1]["halt_status"], "halted")
        self.assertEqual(self.book.verify()["inputs"], 4)

    def test_no_backfill_no_future_packet_or_directory_scan(self):
        self.push()
        self.push(END + MINUTE)
        with patch.object(bridge, "_read", wraps=bridge._read) as read, patch.object(
            os, "listdir", side_effect=AssertionError("directory scan")
        ):
            self.assertEqual(self.pull(END + MINUTE + 2 * SECOND)["reason_codes"], ["MINUTE_GAP"])
            self.assertEqual(read.call_count, 0)
            self.assertEqual(self.pull(END + 10 * SECOND)["rows"], 3)
            self.assertTrue(all("1432Z" not in call.args[1] for call in read.call_args_list))
        self.assertEqual(self.book.verify()["inputs"], 3)

    def test_late_completion_and_expired_messages_never_count(self):
        self.push(delay=10.000001)
        self.assertEqual(self.pull(END + 10 * SECOND)["rows"], 0)
        self.assertEqual(
            self.pull(END + 10 * SECOND + timedelta(microseconds=1))["reason_codes"], ["LATE_MINUTE"]
        )
        self.assertEqual(self.book.verify()["inputs"], 0)

    def test_expiry_between_intake_and_application(self):
        self.push(change={"I": lambda env, bar: env.update(valid_until=(END + 3 * SECOND).isoformat())})
        self.assertEqual(self.pull()["reason_codes"], ["EXPIRED_MESSAGE"])
        self.assertEqual(self.book.verify()["inputs"], 0)

    def test_bridge_finishes_late_or_clock_reverses(self):
        self.push()
        for clocks, reason in (
            ([3, 4, 5, 11], "LATE_MINUTE"),
            ([3, 4, 5, 4], "COMPLETE_CLOCK"),
            ([4, 3], "CLOCK_REVERSED"),
            ([2], "CLOCK_REVERSED"),
        ):
            with patch.object(bridge, "_observed", side_effect=[END + p * SECOND for p in clocks]):
                self.assertEqual(self.pull()["reason_codes"], [reason])
            self.assertEqual(self.book.verify()["inputs"], 0)
        with patch.object(bridge, "_observed", side_effect=[END + p * SECOND for p in (3, 4, 5, 6)]):
            self.assertEqual(instant(self.pull()["as_of"]), END + 6 * SECOND)
        self.assertFalse(any(self.rows(END + 4 * SECOND).values()))
        self.assertEqual(instant(self.rows(END + 6 * SECOND)["A"][0]["available_at"]), END + 5 * SECOND)

    def test_current_or_previous_halt_while_importing_or_rereading(self):
        for prior in (False, True):
            for repeat in (False, True):
                for micros in (4000000, 4000001, 6000000, 6000001):
                    with self.subTest(previous=prior, duplicate=repeat, micros=micros):
                        c = MinuteBridge()
                        c.setUp()
                        try:
                            c.push()
                            end = END + MINUTE if prior else END
                            if prior:
                                self.assertEqual(c.pull()["rows"], 3)
                                c.push(end)
                            if repeat:
                                self.assertEqual(c.pull(end + 2 * SECOND)["rows"], 3)
                            c.feed.put(
                                dict(
                                    fixture=True,
                                    kind="minute",
                                    symbol="A",
                                    day=DAY,
                                    source="notice",
                                    start=(END - MINUTE).isoformat(),
                                    end=END.isoformat(),
                                    available_at=(end + timedelta(microseconds=micros)).isoformat(),
                                    halt_status="halted",
                                )
                            )
                            clocks = [end + offset * SECOND for offset in (3, 4, 5, 6)]
                            with patch.object(bridge, "_observed", side_effect=clocks):
                                result = c.pull(clocks[0])
                            expected = next(
                                (t for t in clocks if t >= end + timedelta(microseconds=micros)),
                                clocks[-1],
                            )
                            self.assertEqual(instant(result["as_of"]), expected)
                            blocked = micros <= 6000000
                            self.assertEqual(
                                result["reason_codes"], ["MINUTE_CONFLICT"] if blocked else []
                            )
                            self.assertEqual(result["duplicate"], repeat and not blocked)
                            self.assertEqual(result["rows"], 0 if blocked or repeat else 3)
                            n = int(prior) + int(repeat or not blocked)
                            totals = c.book.verify()
                            self.assertEqual((totals["inputs"], totals["imports"]), (1 + 3 * n, n))
                        finally:
                            c.doCleanups()

    def test_incomplete_decision_never_releases_a_batch(self):
        save = bridge._save

        def interrupted(fd, name, raw):
            save(fd, name, raw)
            # A late failure can occur even when all bytes are already visible.
            raise OSError

        with patch.object(bridge, "_save", side_effect=interrupted):
            self.assertEqual(self.push()["reason_codes"], ["DECISION_STORAGE"])
        self.assertTrue(self.path("decision").exists())
        self.assertTrue(self.m3.guard.snapshot()["global"])
        self.assertEqual(self.pull()["status"], "WAITING")
        self.assertEqual(self.book.verify()["inputs"], 0)

    def test_partial_failure_is_scoped(self):
        self.assertEqual(self.push(skip=("B",))["status"], "PARTIAL_MINUTE")
        self.assertEqual(self.pull(settings=selection("B", "I", "S"))["reason_codes"], ["EQUITY_GUARD"])
        self.assertEqual(self.pull()["status"], "PARTIAL_MINUTE")
        self.assertEqual(self.book.verify()["inputs"], 3)

    def test_missing_index_stops_all(self):
        self.push(skip=("I",))
        self.assertEqual(self.pull()["reason_codes"], ["GLOBAL_GUARD"])
        self.assertEqual(self.book.verify()["inputs"], 0)

    def test_tamper_rejection_and_loss_of_old_evidence(self):
        self.push()
        for suffix in ("batch", "receipt", "decision"):
            path = self.path(suffix)
            original = path.read_bytes()
            item = decode(original)
            item.update(extra=True)
            path.write_bytes(canonical(item))
            self.assertEqual(self.pull()["status"], "WAITING" if suffix == "decision" else "BLOCKED")
            path.write_bytes(original)
        message_id = digest(canonical([self.m3.pin, "S", END.isoformat()]))
        for suffix in ("bar", "envelope"):
            path = self.root / (message_id + "." + suffix)
            original = path.read_bytes()
            path.write_bytes(original + b" ")
            self.assertEqual(self.pull()["status"], "BLOCKED")
            path.write_bytes(original)
        self.assertEqual(self.pull()["rows"], 3)
        self.path("receipt").unlink()
        self.assertEqual(self.pull()["reason_codes"], ["MINUTE_EVIDENCE_LOST"])
        self.assertEqual(self.book.verify()["inputs"], 3)

    def test_link_and_malformed_basis(self):
        self.push(change={"A": lambda env, bar: bar.update(adjustment_version="other")})
        self.assertEqual(self.pull()["reason_codes"], ["EQUITY_GUARD"])
        os.link(self.path("receipt"), self.root / "mirror")
        self.assertEqual(self.pull()["status"], "BLOCKED")
        self.assertEqual(self.book.verify()["inputs"], 0)

    def test_one_bad_volume_rolls_back_whole_trio(self):
        self.push(
            change={"S": lambda env, bar: bar.update(volume=1.5, missing_fields=["spread_bps", "vwap"])}
        )
        self.assertEqual(self.pull()["reason_codes"], ["OHLCV"])
        self.assertEqual(self.book.verify()["inputs"], 0)
        self.assertEqual(self.book.verify()["imports"], 0)

    def test_no_fixture_to_local_or_replay_import(self):
        self.push()
        self.m3.now.return_value = END + 3 * SECOND
        for mode in ("local", "replay"):
            other = Book(self.home / mode, mode)
            self.addCleanup(other.close)
            report = bridge.pull(
                Feed(other),
                self.root,
                at=(END + 3 * SECOND).isoformat(),
                settings=SETTINGS,
                approval_pin=self.m3.pin,
            )
            self.assertEqual(report["status"], "BLOCKED")
            self.assertEqual(
                report["reason_codes"], ["MIXED_DATA" if mode == "local" else "COPY_SEALED_OBSERVATIONS"]
            )
            self.assertEqual(other.verify()["inputs"], 0)

    def test_halt_and_resume_keep_only_interruption_markers(self):
        for i, state in enumerate(("trading", "halted", "resumed", "trading")):
            end = END + i * MINUTE
            self.push(end, change={"A": lambda env, bar: bar.update(halt_status=state)})
            result = self.pull(end + 3 * SECOND)
            self.assertEqual(result["status"], "MINUTE_ONLY" if state == "trading" else "HALTED")
            self.assertEqual(result["rows"], 3)
        rows = self.rows(end + 3 * SECOND, end)["A"]
        for row in rows[1:3]:
            self.assertNotIn("close", row)
            self.assertIsNone(self.feed.price("A", DAY, row["available_at"], end=row["end"]))
        self.assertEqual(rows[-1]["halt_status"], "trading")

    def test_index_without_volume_reaches_part_two(self):
        for end in (END, END + MINUTE):
            self.push(end, change={"S": lambda env, bar: bar.update(halt_status="not_applicable")})
            self.assertEqual(self.pull(end + 2 * SECOND)["rows"], 3)
        at = end + 8 * SECOND
        (session,) = calendar_rows(END.date(), END.date(), available_at="2025-01-01T00:00:00Z")
        card = dict(
            version="fixture",
            target=DAY,
            symbol="A",
            mu_id=2,
            sigma_day=100,
            shares=[1 / 105] * 105,
            beta_market=1,
            beta_sector=0,
            gaps=[],
        )
        record = signal.features(
            minutes=self.rows(at, end),
            at=at.isoformat(),
            settings=SETTINGS,
            session=session,
            model=None,
            card=card,
        )
        self.assertEqual(record["gaps"], [])
        self.assertEqual(record["raw"]["volume"], 2)
        last = self.feed.price("S", DAY, at.isoformat(), end=end.isoformat())
        self.assertEqual(last["halt_status"], "not_applicable")
        self.assertEqual(last["price_basis"], "index_points")
        self.assertEqual(record["ofi_mode"], "MISSING")

    def profile(self):
        store_new(
            self.home / "minutes.json",
            canonical({DAY: dict(root=str(self.root), approval_pin=self.m3.pin)}),
        )

    def test_poll_logs_missing_profile_once_including_after_restart(self):
        engine = Engine(self.book, DAY, DAY)
        poll = MinutePoll(self.home)
        with patch("trading_system.runtime.connections.stamp", return_value=END.isoformat()):
            report = poll.tick(engine, END, SETTINGS)
            self.assertEqual(report["status"], "NO_APPROVED_MINUTE_SOURCE")
            self.assertIsNone(poll.tick(engine, END + SECOND, SETTINGS))
            self.assertEqual(len(self.book.history("minute_pull", END.isoformat(), 10)), 1)
            self.book.close()
            self.open_book()
            restarted = Engine(self.book, DAY, DAY)
            # A newly present source cannot make the earlier gap into a success.
            self.profile()
            self.push()
            self.assertIsNone(MinutePoll(self.home).tick(restarted, END + 2 * SECOND, SETTINGS))
        self.assertEqual(len(self.book.history("minute_pull", END.isoformat(), 10)), 1)
        self.assertEqual(self.book.verify()["inputs"], 0)

    def test_poll_waits_for_witness_then_uses_frozen_selection(self):
        self.profile()
        engine = Engine(self.book, DAY, DAY)
        poll = MinutePoll(self.home)
        at = (END - 2 * MINUTE).isoformat()
        self.book.once("daily", at, lambda: self.book.send("daily", DAY, dict(settings=SETTINGS)))
        changed = selection("B", "I", "S")
        self.assertIsNone(poll.tick(engine, END, changed))
        self.assertEqual(self.book.verify()["inputs"], 0)
        self.push()
        with patch(
            "trading_system.runtime.connections.stamp", return_value=(END + 3 * SECOND).isoformat()
        ):
            self.assertEqual(poll.tick(engine, END + 2 * SECOND, changed)["rows"], 3)
            self.assertIsNone(poll.tick(engine, END + 3 * SECOND, changed))
            self.assertIsNone(MinutePoll(self.home).tick(engine, END + 4 * SECOND, changed))
        self.assertTrue(self.rows()["A"])
        self.assertIsNone(self.feed.price("B", DAY, (END + 4 * SECOND).isoformat(), end=END.isoformat()))
        self.assertEqual(self.book.verify()["inputs"], 3)
        reports = self.book.history("minute_pull", (END + 4 * SECOND).isoformat(), 10)
        self.assertEqual(len(reports), 1)
        self.assertFalse(reports[0]["duplicate"])
        self.assertNotIn("bars", reports[0])

    def test_poll_deadline_without_decision_is_a_gap(self):
        self.profile()
        engine = Engine(self.book, DAY, DAY)
        poll = MinutePoll(self.home)
        self.assertIsNone(poll.tick(engine, END + 9 * SECOND, SETTINGS))
        with patch(
            "trading_system.runtime.connections.stamp", return_value=(END + 10 * SECOND).isoformat()
        ):
            result = poll.tick(engine, END + 10 * SECOND, SETTINGS)
            self.assertEqual(result["reason_codes"], ["MINUTE_DEADLINE"])
            self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(self.book.verify()["inputs"], 0)
