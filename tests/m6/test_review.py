"""Test the actual read-only local command, using empty or deliberately invalid inputs."""
import json
import subprocess
import sys
import unittest

from trading_system.core import canonical, digest
from trading_system.review import inspect


def _run(command, raw):
    return subprocess.run([sys.executable, "-B", "-m", "trading_system.review", command],
                          input=raw, capture_output=True)


class Review(unittest.TestCase):
    def test_real_registry_status_is_not_shadow_progress(self):
        p = _run("status", b"")
        self.assertEqual(p.returncode, 0)
        data = json.loads(p.stdout)
        self.assertFalse(data["released"] or data["production_changed"])
        result = data["summary"]
        self.assertFalse(result["production_enabled"])
        self.assertEqual(len(result["reserved"]), 5)
        self.assertEqual(result["version"], "validation-v1")
        self.assertEqual(result["validation_start"], 73)
        self.assertEqual((result["pending"], result["conflicts"]), ([], []))
        self.assertEqual(result["production_values"], 0)
        self.assertEqual(result["scope"], "validation_start_only")
        self.assertEqual(result["approved_at"], "2026-12-22T10:52:57-05:00")
        self.assertEqual(set(result["decisions"]), {*result["reserved"], "S65", "S66"})
        self.assertEqual(result["m0"]["version"], "0.1.0")
        self.assertEqual(result["m0"]["validation_start"], 67)
        self.assertEqual(result["m0"]["pending"], ["S65", "S66"])
        self.assertEqual(result["m0"]["conflicts"], ["S27", "S70", "S71", "S72"])
        for key in ("real_shadow_enabled", "release_allowed", "validation_complete"):
            self.assertIs(result[key], False)
        self.assertEqual(result["shadow_evidence"], "NOT_SUPPLIED")

    def test_errors_do_not_echo_payload_or_trace(self):
        for cmd in ("backup", "restore", "faults", "schedule", "usage", "shadow", "safety", "change"):
            p = _run(cmd, b'{"marker":"opaque", "records":"x"}')
            self.assertEqual(p.returncode, 1)
            self.assertEqual(p.stdout, b"")
            self.assertEqual(p.stderr, {"backup":b"BACKUP_FAILED\n",
                                         "restore":b"RESTORE_FAILED\n"}.get(cmd, b"CHECK_FAILED\n"))

    def test_absent_copy_reports_failure_and_no_authority(self):
        p = _run("backup", canonical(dict(as_of=None, records={}, verified_digests={})))
        self.assertEqual(p.returncode, 1)
        state = json.loads(p.stdout)["summary"]
        self.assertEqual(state["alarm"], "BACKUP_FAILED")
        self.assertFalse(state["transfer_allowed"] or state["deletion_allowed"])

    def test_no_trial_no_safety_verdict(self):
        pin = digest(canonical(["PART2", [], None]))
        summary = inspect("safety", canonical(dict(part="PART2", daily=[], candidate=None,
                                                   verified_digest=pin)))["summary"]
        self.assertIsNone(summary["T16"]["would_alert"])
        self.assertIsNone(summary["T16"]["coverage_pct"])
        self.assertEqual(summary["T17"]["ofi_only"]["measured"], 0)
        self.assertFalse(summary["trial_supplied"])

    def test_usage_empty_is_unknown(self):
        raw = canonical(dict(receipts=[], verified_digest=digest(canonical([[]]))))
        summary = inspect("usage", raw)["summary"]
        self.assertEqual(summary["attempts"], 0)
        self.assertIsNone(summary["milestone"]["cpu_core_hours"])
        self.assertIsNone(summary["milestone"]["usage_percent"])
        self.assertEqual(summary["limits_pending_scope"], "production")
        self.assertEqual(summary["validation"], dict(
            night_limit_pct=5, milestone_limit_pct=25, nights={}, milestone="unknown",
            combined="unknown", weekly_basis_verified=False, resumed=False))
