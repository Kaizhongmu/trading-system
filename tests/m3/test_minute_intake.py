"""Anonymous local vectors only. No source approvals or real observations."""
from datetime import timedelta
from pathlib import Path
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from trading_system.core import canonical, decode, digest, instant
from trading_system.health import Guard
from trading_system.minute_intake import MinuteReceiver, minute_status
from trading_system.shadow_exchange import store_new

START = instant("2026-11-27T14:30:00Z")
MINUTE = timedelta(minutes=1)
END = START + MINUTE


class Intake(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.guard = Guard({})
        self.clock = patch("trading_system.minute_intake._now", return_value=END)
        self.now = self.clock.start()
        self.addCleanup(self.clock.stop)
        st = self.root.stat()
        self.plan = dict(location=digest(canonical([str(self.root), st.st_dev, st.st_ino])),
                         run_id="isolated", reviewer="qa", purpose="LIVE-01/minute-shadow",
                         calendar_version="US-equities-20261222.1", session_date="2026-11-27",
                         calendar_available_at="2026-11-26T14:00:00Z", approved_at="2026-11-26T15:00:00Z",
                         valid_until="2026-11-27T22:00:00Z", code_version="c", data_version="d", feeds={})
        for key, kind in (("A", "equity"), ("B", "equity"), ("I", "market_index"), ("S", "sector_index")):
            self.plan["feeds"][key] = dict(kind=kind, exchange="NASDAQ" if key == "B" else "NYSE",
                                           venue_scope="venue", source_ref="source"+key,
                                           adjustment_version="basis" if kind == "equity" else None,
                                           sector="S" if kind == "equity" else None)
        self.approve()

    def approve(self):
        path = self.root / "approval.json"
        if path.exists():
            path.unlink()
        self.pin = store_new(path, canonical(self.plan))
        self.receiver = MinuteReceiver(self.root, approval_pin=self.pin, guard=self.guard)

    def packets(self, end=END, skip=(), change=None):
        pins = set()
        for key, feed in self.plan["feeds"].items():
            if key in skip:
                continue
            equity = feed["kind"] == "equity"
            at = end.isoformat()
            name = digest(canonical([self.pin, key, at]))
            bar = dict(instrument_id=key, kind=feed["kind"], session_date=self.plan["session_date"],
                       session="regular", bar_start=(end-MINUTE).isoformat(), bar_end=at,
                       received_at=at, available_at=at, source_ref=feed["source_ref"], venue_scope="venue",
                       open=1, high=2, low=1, close=2, volume=1 if equity else None, vwap=None,
                       spread_bps=None, missing_fields=["spread_bps", "vwap"] + ([] if equity else ["volume"]),
                       price_basis="adjusted" if equity else "index_points",
                       adjustment_version=feed["adjustment_version"], currency="USD",
                       corporate_action_as_of=at if equity else None, halt_status="trading")
            env = dict(message_id=name, run_id="isolated", parent_run_id=None, producer="data",
                       consumer="part2", message_type="markets.bar", schema_version="0.1.0",
                       as_of=at, available_at=at, generated_at=at, ingested_at=at, effective_from=at,
                       valid_until=None, time_zone="America/New_York", calendar_version=self.plan["calendar_version"],
                       versions=dict(data="d", code="c", prompt=None, model=None, factor=None,
                                     parameter="LIVE-01", rules="LIVE-01"),
                       input_snapshot_refs=[feed["source_ref"]], status="READY", reason_codes=[], missing_fields=[],
                       quality_ref=None, is_backfill=False, is_shadow=True, review_ref=None,
                       approval_ref=self.pin, depends_on=[])
            if change and key in change:
                change[key](env, bar)
            pin = store_new(self.root / (name+".bar"), canonical(bar)+b"\n")
            env.update(snapshot_hash=pin, payload_ref="local:"+pin)
            pins.add(store_new(self.root / (name+".envelope"), canonical(env)))
        return pins

    def read(self, pins, end=END):
        return self.receiver.receive(end=end.isoformat(), verified_packets=pins)

    def test_no_authority_or_wrong_location(self):
        for pin in (None, "wrong"):
            self.assertEqual(minute_status(self.root, approval_pin=pin)["status"], "NO_APPROVED_MINUTE_SOURCE")
        self.assertEqual(minute_status()["status"], "NO_APPROVED_MINUTE_SOURCE")
        self.assertEqual(minute_status(self.root, approval_pin=self.pin)["status"], "APPROVED_SOURCE_ONLY")
        self.plan["location"] = "other"
        self.approve()
        self.assertEqual(self.read(set())["status"], "NO_APPROVED_MINUTE_SOURCE")
        self.assertEqual(len(list(self.root.iterdir())), 1)

    def test_authentication_roles_permissions_and_venue(self):
        for field, value in (("reviewer", "data"), ("approved_at", END.isoformat()),
                             ("calendar_version", "old"), ("valid_until", END.isoformat())):
            old = self.plan[field]
            self.plan[field] = value
            self.approve()
            self.assertEqual(minute_status(self.root, approval_pin=self.pin)["status"], "NO_APPROVED_MINUTE_SOURCE")
            self.plan[field] = old
        self.approve()
        (self.root/"approval.json").chmod(0o644)
        self.assertEqual(minute_status(self.root, approval_pin=self.pin)["status"], "NO_APPROVED_MINUTE_SOURCE")
        self.plan["feeds"]["B"]["exchange"] = "other"
        self.approve()
        self.assertEqual(self.read(set())["status"], "NO_APPROVED_MINUTE_SOURCE")

    def test_closed_minute_then_next_and_replay(self):
        pins = self.packets()
        self.now.return_value = END + timedelta(seconds=10)
        result = self.read(pins)
        self.assertEqual(result["status"], "MINUTE_ONLY")
        self.assertEqual(result["ofi_mode"], "MISSING")
        self.assertFalse(result["released"])
        self.assertEqual(len(result["bars"]), 4)
        receipt = next(self.root.glob("*.receipt")).read_bytes()
        self.assertEqual(digest(receipt), result["receipt"])
        self.assertEqual(decode(receipt)["stored_at"], self.now.return_value.isoformat())
        self.assertEqual(self.read(pins)["reason_codes"], ["REPLAY"])
        self.now.return_value = END + MINUTE
        self.assertEqual(self.read(self.packets(END+MINUTE), END+MINUTE)["status"], "MINUTE_ONLY")
        self.assertFalse(self.guard.snapshot())

    def test_local_persistence_overrides_early_availability(self):
        self.now.side_effect = [END, END] + [END + timedelta(seconds=10, microseconds=1)] * 2
        result = self.read(self.packets())
        self.assertIn("LATE_MINUTE", result["reason_codes"])
        self.assertNotIn("bars", result)
        self.assertTrue(self.guard.snapshot()["global"])

    def test_first_stock_error_does_not_hide_index_outage(self):
        result = self.read(self.packets(skip=["I"], change={"A": lambda e, b: b.update(low=3)}))
        self.assertIn("MARKET_INDEX_UNAVAILABLE", result["reason_codes"])
        self.assertIn("A", self.guard.snapshot()["instruments"])
        self.assertIn("market_UNAVAILABLE", self.guard.snapshot()["global"])
        self.now.return_value = END + MINUTE
        later = self.read(self.packets(END+MINUTE), END+MINUTE)
        self.assertIn("CIRCUIT_OPEN", later["reason_codes"])
        self.assertNotIn("bars", later)

    def test_isolated_equity_outage(self):
        result = self.read(self.packets(change={"A": lambda e, b: b.update(source_ref="other")}))
        self.assertIn("EQUITY_UNAVAILABLE", result["reason_codes"])
        self.assertIsNone(self.guard.snapshot()["global"])
        self.assertEqual(set(self.guard.snapshot()["instruments"]), {"A"})
        self.assertEqual(result["status"], "PARTIAL_MINUTE")
        self.assertEqual(set(result["bars"]), {"I", "S", "B"})
        self.now.return_value = END + MINUTE
        later = self.read(self.packets(END+MINUTE), END+MINUTE)
        self.assertEqual(set(later["bars"]), {"I", "S", "B"})

    def test_halt_resets_tape_without_tripping_source_outage(self):
        for i, status in enumerate(("halted", "resumed", "trading")):
            end = END + i * MINUTE
            self.now.return_value = end
            pins = self.packets(end, change={"A": lambda e, b: b.update(halt_status=status)})
            arrived = self.read(pins, end)
            self.assertFalse(self.guard.snapshot())
            self.assertIn("B", arrived["bars"])
            self.assertEqual("A" in arrived["bars"], status == "trading")
            self.assertFalse(arrived["released"])

    def test_backfill_version_dependencies_future_message(self):
        result = self.read(self.packets(change={
            "A": lambda e, b: e.update(is_backfill=True),
            "B": lambda e, b: e["versions"].update(data="old"),
            "I": lambda e, b: e.update(depends_on=["unresolved"]),
            "S": lambda e, b: e.update(available_at=(END+MINUTE).isoformat())}))
        self.assertEqual(result["ready"], 0)
        self.assertIn("sector_UNAVAILABLE", self.guard.snapshot()["global"])

    def test_missing_packet_authority(self):
        self.packets()
        self.assertEqual(self.read(set())["ready"], 0)

    def test_replaced_original_and_hardlink(self):
        pins = self.packets()
        paths = list(self.root.glob("*.bar"))
        paths[0].write_bytes(paths[0].read_bytes() + b" ")
        os.link(paths[1], self.root/"other")
        self.assertEqual(self.read(pins)["ready"], 2)

    def test_grid_holiday_future_and_early_close(self):
        for end, now in [(END, START), (END+timedelta(seconds=1), END+MINUTE),
                         (instant("2026-11-27T18:01:00Z"), instant("2026-11-27T18:01:00Z"))]:
            self.now.return_value = now
            self.assertEqual(self.read(set(), end)["status"], "BLOCKED")
        self.now.return_value = END+MINUTE
        self.assertEqual(self.read(set(), END+MINUTE)["reason_codes"], ["MINUTE_GAP"])
        self.assertTrue(self.guard.snapshot()["global"])
        self.plan["session_date"] = "2026-11-26"
        self.plan["approved_at"] = self.plan["calendar_available_at"] = "2026-11-25T15:00:00Z"
        self.approve()
        self.now.return_value = instant("2026-11-26T14:31:00Z")
        self.assertEqual(self.read(set())["status"], "NO_APPROVED_MINUTE_SOURCE")

    def test_expiry_during_local_processing(self):
        expiry = END + timedelta(seconds=8)
        self.now.side_effect = [END, END, END, expiry]
        pins = self.packets(change={"S": lambda e, b: e.update(valid_until=expiry.isoformat())})
        result = self.read(pins)
        self.assertIn("SECTOR_INDEX_UNAVAILABLE", result["reason_codes"])
        self.assertIn("EXPIRED_MINUTE", self.guard.snapshot()["global"])

    def test_storage_failure_and_session_restart_cannot_restore(self):
        pins = self.packets()
        with patch("trading_system.minute_intake.os.fsync", side_effect=OSError):
            self.assertEqual(self.read(pins)["status"], "BLOCKED")
        self.assertTrue(self.guard.snapshot()["global"])
        receiver = MinuteReceiver(self.root, approval_pin=self.pin, guard=Guard({}))
        retry = receiver.receive(end=END.isoformat(), verified_packets=pins)
        self.assertEqual(retry["status"], "BLOCKED")
        self.assertNotIn("bars", retry)

    def test_halt_bad_grid_wrong_venue_and_unknown_role(self):
        pins = self.packets(change={
            "A": lambda e, b: b.update(halt_status="halted"),
            "B": lambda e, b: b.update(bar_start=(START+timedelta(seconds=1)).isoformat()),
            "I": lambda e, b: b.update(venue_scope="elsewhere"),
            "S": lambda e, b: e.update(consumer="agent3")})
        self.assertEqual(self.read(pins)["ready"], 0)
