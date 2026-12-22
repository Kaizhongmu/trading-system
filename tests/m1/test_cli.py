"""Check the real skill invocation in a clean interpreter without third-party modules."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest


class OfflineCommands(unittest.TestCase):
    def run_child(self, args, raw=b""):
        root = Path(__file__).resolve().parents[2]
        return subprocess.run([sys.executable, "-B", "-S", *args], cwd=root,
                              env=dict(os.environ, PYTHONPATH=str(root / "src")),
                              input=raw, capture_output=True, check=False)

    def test_cli_plans_without_schema_dependency(self):
        k = {"publisher": "p", "origin": "a", "state_ref": "s", "title": "t"}
        values = {"match": {"targets": [k], "screen_ref": "f", "cards": []},
                  "plan": {"requests": [dict(k, channel="c", target_ref="r")]}}
        for name, data in values.items():
            command = ["-m", "trading_system", name]
            ok = self.run_child(command, json.dumps(data).encode())
            self.assertEqual(ok.returncode, 0)
            self.assertFalse(json.loads(ok.stdout)["delivered"])
            for raw in (b"", b'{"unknown":"sensitive-marker"}'):
                error = self.run_child(command, raw)
                self.assertNotEqual(error.returncode, 0)
                self.assertEqual(error.stdout, b"")
                self.assertNotIn(b"sensitive-marker", error.stderr)

    def test_contracts_never_bypass_validation(self):
        result = self.run_child(["-c", """
from trading_system.core import validate
try:
    validate("news.article", {})
except ValueError as exc:
    print(str(exc))
"""])
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), b"VALIDATOR_REQUIRED")
