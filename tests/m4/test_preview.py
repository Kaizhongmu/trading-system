"""Exercise the actual HTTP handler over in-memory bytes, without listening."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from http.client import HTTPResponse
from io import BytesIO, StringIO
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from trading_system import preview
from trading_system.core import ET
from trading_system.views import unavailable


class _Wire:
    def __init__(self, data):
        self.input = data
        self.output = bytearray()

    def makefile(self, mode, *args):
        return BytesIO(self.input)

    def sendall(self, data):
        self.output.extend(data)


def request(target, *, host="127.0.0.1:4321", method="GET", extra="", provider=None):
    server = SimpleNamespace(authority="127.0.0.1:4321", provider=provider)
    wire = _Wire(f"{method} {target} HTTP/1.1\r\nHost: {host}\r\n{extra}\r\n".encode())
    preview._Handler(wire, ("127.0.0.1", 0), server)
    reply = HTTPResponse(_Wire(wire.output))
    reply.begin()
    return reply.status, reply.headers, reply.read()


class Preview(TestCase):
    def test_root_and_read_only_files(self):
        for path in ("/", "/index.html", "/daily.html", "/base.css", "/daily.css",
                     "/shell.js", "/research.js", "/rank.js", "/daily.js",
                     "/live.html", "/live.js", "/live_guard.js", "/live.css"):
            status, headers, data = request(path)
            self.assertEqual(status, 200, path)
            self.assertTrue(data)
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(headers["Cross-Origin-Resource-Policy"], "same-origin")
            self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_snapshots_start_unavailable(self):
        for page in ("page_1", "page_2"):
            status, headers, data = request("/snapshot/" + page, extra="Sec-Fetch-Site: same-origin\r\n")
            self.assertEqual(status, 200)
            self.assertEqual(headers.get_content_type(), "application/json")
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(json.loads(data), unavailable(page))

    def test_only_stop_projection_can_reach_live_tab(self):
        for target in ("/live_panel.js", "/live_metrics.js", "/snapshot/real_time?stock=x"):
            self.assertEqual(request(target)[0], 404)
        with patch.object(preview.views, "project") as research:
            for provider in (None, lambda _: {"page": "real_time"},
                             lambda _: dict.fromkeys(("view", "packets", "manifest", "verified_digest"))):
                status, _, data = request("/snapshot/real_time", provider=provider)
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(data), preview.live_view.unavailable())
            research.assert_not_called()

    def test_exact_paths_and_no_error_echo(self):
        output = StringIO()
        with redirect_stderr(output), redirect_stdout(output):
            for target in ("/../", "/%2e%2e/", "//index.html", "/web/", "/snapshot/",
                           "/snapshot/page_1?marker", "/index.html/marker", "/README.md"):
                status, _, data = request(target)
                self.assertEqual((status, data), (404, b""))
            for method in ("POST", "HEAD", "OPTIONS", "PUT", "DELETE", "MARKER"):
                status, _, data = request("/index.html", method=method)
                self.assertGreaterEqual(status, 400)
                self.assertEqual(data, b"")
        self.assertEqual(output.getvalue(), "")

    def test_reject_foreign_hosts_and_origins_before_data_access(self):
        reads = []
        for controls in (dict(host="localhost:4321"), dict(host="127.0.0.1:4322"),
                         dict(extra="Origin: null\r\n"), dict(extra="Host: 127.0.0.1:4321\r\n"),
                         dict(extra="Origin: https://example.org\r\n"),
                         dict(extra="Sec-Fetch-Site: cross-site\r\n"),
                         dict(extra="Sec-Fetch-Site: same-site\r\n")):
            status, _, data = request("/snapshot/page_1", provider=reads.append, **controls)
            self.assertEqual((status, data), (403, b""))
        self.assertFalse(reads)

    def test_no_client_clock_or_prebuilt_snapshot(self):
        with patch.object(preview.views, "project") as project:
            for extra in ({"as_of": "x"}, {"page": "page_1"}, unavailable("page_2")):
                args = dict.fromkeys(("view", "packets", "manifest", "verified_digest"))
                data = request("/snapshot/page_2", provider=lambda _: {**args, **extra})[2]
                self.assertEqual(json.loads(data), unavailable("page_2"))
            project.assert_not_called()

    def test_fresh_server_time_and_no_private_errors(self):
        args = dict.fromkeys(("view", "packets", "manifest", "verified_digest"))
        output = StringIO()
        before = datetime.now(ET)
        with patch.object(preview.views, "project", side_effect=ValueError("marker")) as project:
            with redirect_stderr(output), redirect_stdout(output):
                for _ in range(2):
                    data = request("/snapshot/page_1", provider=lambda _: args)[2]
                    self.assertEqual(json.loads(data), unavailable("page_1"))
            self.assertEqual(project.call_count, 2)
            for call in project.call_args_list:
                self.assertEqual(call.kwargs["page"], "page_1")
                now = datetime.fromisoformat(call.kwargs["as_of"])
                self.assertLessEqual(before, now)
                self.assertLessEqual(now, datetime.now(ET))
        self.assertEqual(output.getvalue(), "")
