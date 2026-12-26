"""Failure and recovery signals for a private loopback service."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.runtime.__main__ import failure
from trading_system.runtime.service import contact


class Control(TestCase):
    @patch("trading_system.runtime.service.HTTPConnection")
    def test_status_does_not_confuse_denied_interrupted_and_offline(self, client):
        conn = client.return_value
        for error, reason in (
            (PermissionError, "LOCAL_SERVICE_ACCESS_DENIED"),
            (TimeoutError, "LOCAL_SERVICE_TIMEOUT"),
            (ConnectionResetError, "LOCAL_SERVICE_INTERRUPTED"),
        ):
            conn.request.side_effect = error
            with self.assertRaisesRegex(ValueError, reason):
                contact(1234)
        conn.request.side_effect = ConnectionRefusedError
        self.assertIsNone(contact(1234))
        self.assertEqual(conn.close.call_count, 4)

    @patch("trading_system.runtime.service.HTTPConnection")
    def test_wrong_workspace_and_invalid_response_cannot_receive_stop_request(self, client):
        conn = client.return_value
        reply = conn.getresponse.return_value
        reply.status = 200
        body = dict(service="trading-research", workspace="first", token="4" * 64, status="ready")
        reply.read.return_value = json.dumps(body).encode()
        self.assertNotIn("token", contact(1234, workspace="first"))
        with self.assertRaisesRegex(ValueError, "DIFFERENT_WORKSPACE"):
            contact(1234, True, workspace="other")
        for invalid in (b"html", b"null", b"{}", json.dumps(dict(body, token=None)).encode()):
            reply.read.return_value = invalid
            with self.assertRaisesRegex(ValueError, "PORT_OCCUPIED"):
                contact(1234, True, workspace="first")
        self.assertEqual({v.args[0] for v in conn.request.call_args_list}, {"GET"})

    @patch("trading_system.runtime.service.HTTPConnection")
    def test_start_checks_the_same_page_and_instance_even_with_a_healthy_port(self, client):
        conn = client.return_value
        reply = conn.getresponse.return_value
        reply.status = 200
        live = dict(service="trading-research", workspace="w", token="4" * 64, mode="local")
        page = dict(
            as_of="2026-03-02T11:20:00Z",
            token=live["token"],
            service={"workspace": "w"},
            mode="local",
            research={},
        )
        status = json.dumps(live).encode()
        for desk in (
            ConnectionResetError,
            b"{}",
            b"invalid",
            json.dumps(dict(page, token="wrong")).encode(),
            json.dumps(dict(page, run="other")).encode(),
            json.dumps(dict(page, service={"workspace": "w", "current_view": True})).encode(),
        ):
            reply.read.side_effect = [status, desk]
            with self.assertRaisesRegex(ValueError, "DESK_UNAVAILABLE"):
                contact(1234, workspace="w", ready=True)
        reply.read.side_effect = [status, json.dumps(page).encode()]
        actual = contact(1234, workspace="w", ready=True)
        self.assertEqual(actual["desk_read_at"], page["as_of"])
        self.assertNotIn("token", actual)
        self.assertNotIn("research", actual)
        self.assertEqual(conn.request.call_args.args, ("GET", "/api/desk?"))
        # An unreadable page must not prevent a graceful, authenticated restart.
        reply.read.side_effect = [status, b'{"stopping":true}']
        self.assertEqual(contact(1234, True, workspace="w")["workspace"], "w")

    @patch("trading_system.runtime.service.HTTPConnection")
    def test_launch_uses_real_current_view_and_updates_the_phase_without_a_report(self, client):
        conn = client.return_value
        reply = conn.getresponse.return_value
        reply.status = 200
        live = dict(
            service="trading-research",
            workspace="w",
            token="4" * 64,
            mode="local",
            current_view=True,
            status="starting",
            job=None,
        )
        page = dict(
            as_of="2026-11-27T09:32:08-05:00",
            token=live["token"],
            mode="local",
            view="current",
            service=dict(workspace="w", status="ready", job="intake", current_view=True),
            research={},
            report=None,
        )
        for bad in (
            dict(page, view="history"),
            dict(page, service={"workspace": "w"}),
            {k: v for k, v in page.items() if k != "report"},
            dict(page, run="other"),
            dict(page, report={"run": "old"}),
            dict(page, service=None),
            None,
            dict(page, research=None),
            dict(page, token="0" * 64),
            dict(page, service={"workspace": "other"}),
        ):
            reply.read.side_effect = [json.dumps(x).encode() for x in (live, bad)]
            with self.assertRaisesRegex(ValueError, "DESK_UNAVAILABLE"):
                contact(1234, workspace="w", ready=True)
        reply.read.side_effect = [json.dumps(x).encode() for x in (live, page)]
        actual = contact(1234, workspace="w", ready=True)
        self.assertEqual(conn.request.call_args.args, ("GET", "/api/desk?view=current"))
        self.assertEqual((actual["status"], actual["job"]), ("ready", "intake"))
        self.assertNotIn("token", actual)
        self.assertEqual(actual["desk_read_at"], page["as_of"])

    def test_file_paths_and_private_values_never_appear_in_guidance(self):
        for exc in (
            PermissionError("/private/example"),
            KeyError("private"),
            ValueError("private info"),
            FileExistsError("/private/data"),
            TypeError("private"),
        ):
            self.assertNotIn("private", json.dumps(failure(exc)))
        self.assertIn("封存", failure(ValueError("CODE_CHANGED_NEW_RUN_REQUIRED"))["message"])

    def test_entry_rejects_bad_port_unknown_run_wrong_total_and_restore_overwrite(self):
        with TemporaryDirectory() as d:
            local = Path(d, "local")
            local.mkdir(mode=0o700)
            for args, code in (
                (["status", "--port", "23"], "PORT"),
                (["resume", "--run", "absent"], "RUN_NOT_FOUND"),
                (["verify", "--run", "absent"], "UNKNOWN_RUN"),
                (
                    [
                        "select",
                        "--symbol",
                        "AAA",
                        "--sector",
                        "BBB",
                        "--market",
                        "CCC",
                        "--weights",
                        "1",
                        "2",
                        "3",
                        "4",
                        "5",
                        "6",
                    ],
                    "WEIGHTS",
                ),
                (["restore", "--location", d], "RESTORE_NEW_ROOT_ONLY"),
            ):
                result = subprocess.run(
                    [sys.executable, "-B", "-m", "trading_system.runtime", *args, "--root", d],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(result.returncode, 2, (code, result.stderr))
                self.assertFalse(result.stdout)
                self.assertNotIn(d, result.stderr)
                self.assertEqual(json.loads(result.stderr)["code"], code)
