"""Isolated contract tests. Never open an operational journal."""
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from trading_system.core import canonical, digest
from trading_system.shadow_journal import Journal

DAY = "2026-12-21"
STAMP = DAY + "T14:36:00Z"


def message(key="a", fault=False):
    if fault:
        payload = dict(incident_id=key, scope="all", affected_refs=["source"],
                       reason_codes=["GAP"], detected_at=STAMP, notified_at=None,
                       last_valid_at=None, state="gap", latency_ms=None, was_tripped=False,
                       recovery_ref=None, mu_approval_ref=None)
    else:
        payload = dict(instrument_id="test", target_session=DAY, slot_minutes=6,
                       slot_end=STAMP, kind="NO_PREDICTION", reason_codes=["GAP"],
                       observed_at=STAMP, affected_scope="INSTRUMENT", quality_ref="q")
    env = dict(message_id=key, run_id="run", parent_run_id=None, producer="unit",
               consumer="qa", message_type="communicate.fault" if fault else "predictions.forecast",
               schema_version="0.1.0", payload_ref=key, snapshot_hash=digest(canonical(payload)),
               as_of=STAMP, available_at=STAMP, generated_at=STAMP, ingested_at=STAMP,
               effective_from=STAMP, valid_until=None, time_zone="America/New_York",
               calendar_version="test", versions=dict(data="d", code="c", prompt=None,
               model=None, factor=None, parameter="p", rules="r"), input_snapshot_refs=[],
               status="BLOCKED" if fault else "NO_PREDICTION", reason_codes=["GAP"],
               missing_fields=[], quality_ref="q", is_backfill=False, is_shadow=True,
               review_ref=None, approval_ref=None, depends_on=[])
    return env, payload


class TestJournal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "private"
        self.j = Journal(self.root)
        self.path = self.root / "journal.sqlite3"

    def test_concurrent_retry_and_conflict(self):
        pair = message()
        with ThreadPoolExecutor(4) as pool:
            replies = list(pool.map(lambda _: Journal(self.root).record(*pair), range(8)))
        self.assertEqual(sum(not x["duplicate"] for x in replies), 1)
        self.assertEqual({x["digest"] for x in replies}, {self.j.verify()["head"]})
        e, p = pair
        with self.assertRaisesRegex(ValueError, "MESSAGE_CONFLICT"):
            self.j.record(dict(e, run_id="other"), p)
        p = dict(p, slot_end=DAY+"T09:36:00-05:00")
        with self.assertRaisesRegex(ValueError, "SLOT_CONFLICT"):
            self.j.record(dict(e, message_id="new", snapshot_hash=digest(canonical(p))), p)
        self.assertEqual(self.j.verify()["record_count"], 1)

    def test_contract(self):
        e, p = message()
        for change in (dict(is_shadow=False), dict(snapshot_hash="0"*64),
                       dict(message_type="communicate.task"), dict(schema_version="1")):
            with self.assertRaises(ValueError):
                self.j.record(dict(e, **change), p)
        self.assertEqual(self.j.verify()["record_count"], 0)

    def test_grid(self):
        self.j.record(*message())
        self.j.record(*message("b", True))
        audit = Journal(self.root).reconcile(DAY, [("test", STAMP), ("other", STAMP)])
        self.assertEqual((audit["run_count"], audit["record_count"]), (1, 2))
        self.assertEqual(audit["withheld"][0][0], "test")
        self.assertEqual(audit["missing"][0][0], "other")
        self.assertIn("FAULT_RECORDED", audit["gaps"])
        self.assertFalse(audit["backup_verified"])
        self.assertEqual(audit["effective_sessions"], 0)
        with self.assertRaises(ValueError):
            self.j.reconcile(DAY, [])

    def test_crash_and_tamper(self):
        saved = self.j.record(*message())
        subprocess.run([sys.executable, "-B", "-c", """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute("BEGIN IMMEDIATE")
db.execute("INSERT INTO receipts(message,body,hash) VALUES('x',zeroblob(5000000),'x')")
os._exit(0)
""", str(self.path)], check=True)
        self.assertEqual(Journal(self.root).verify()["head"], saved["digest"])
        db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        for query in ("UPDATE receipts SET hash='bad'", "DELETE FROM receipts",
                      "INSERT OR REPLACE INTO receipts SELECT * FROM receipts"):
            with self.assertRaises(sqlite3.IntegrityError), db:
                db.execute(query)
        with db:
            db.execute("INSERT INTO receipts(message,body,hash) VALUES('x',x'00','bad')")
        with self.assertRaisesRegex(ValueError, "JOURNAL_CHAIN"):
            self.j.verify()

    def test_permissions_and_links(self):
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        alias = self.root.with_name("alias")
        alias.symlink_to(self.root)
        with self.assertRaises(ValueError):
            Journal(alias)
        self.root.chmod(0o755)
        with self.assertRaises(ValueError):
            self.j.verify()
        self.root.chmod(0o700)
        os.link(self.path, self.root.with_name("linked"))
        with self.assertRaises(ValueError):
            self.j.record(*message())
