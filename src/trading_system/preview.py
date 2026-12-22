"""Read-only loopback preview. Run with python -m trading_system.preview."""
from __future__ import annotations

from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer

from . import live_view, views
from .core import ET, canonical

_WEB = Path(__file__).resolve().parents[2] / "web"
_STATIC = {"/" + filename: filename for filename in (
    "index.html", "daily.html", "base.css", "daily.css", "shell.js",
    "research.js", "rank.js", "daily.js",
    "live.html", "live.js", "live_guard.js", "live.css",
)}
_STATIC["/"] = "index.html"
_MIME = {".html": "text/html", ".css": "text/css", ".js": "text/javascript"}
_PAGES = {"/snapshot/" + name: name for name in ("page_1", "page_2", "real_time")}


def _snapshot(page, provider):
    """Accept only trusted in-process packet inputs. The browser supplies no parameters."""
    if provider is not None:
        try:
            args = provider(page)
            if type(args) is dict and set(args) == {"view", "packets", "manifest", "verified_digest"}:
                now = datetime.now(ET).isoformat()
                result = (live_view.project(as_of=now, **args) if page == "real_time"
                          else views.project(page=page, as_of=now, **args))
                return canonical(result)
        except Exception:
            # A failed read cannot keep a previous result visible or expose private inputs.
            pass
    return canonical(live_view.unavailable() if page == "real_time" else views.unavailable(page))


class _Preview(ThreadingHTTPServer):
    def server_bind(self):
        # Do not resolve a hostname. Only the assigned IPv4 loopback origin is valid.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address
        self.authority = f"{self.server_name}:{self.server_port}"

    def handle_error(self, request, client_address):
        # No tracebacks containing request data or internal paths.
        pass


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _reply(self, code, mime="text/plain", body=b""):
        self.close_connection = True
        self.send_response_only(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        # The standard handler reflects request details in unsupported-method errors.
        self._reply(code)

    def do_GET(self):
        host = self.server.authority
        if (self.request_version not in ("HTTP/1.0", "HTTP/1.1")
                or self.headers.get_all("Host") != [host]
                or self.headers.get_all("Origin") not in (None, ["http://" + host])
                or self.headers.get_all("Sec-Fetch-Site") not in (None, ["none"], ["same-origin"])):
            return self._reply(403)
        # Compare the original request target as well, before any slash normalization.
        if self.requestline.split()[1] != self.path:
            return self._reply(404)
        if self.path in _PAGES:
            body = _snapshot(_PAGES[self.path], self.server.provider)
            return self._reply(200, "application/json", body)
        if self.path not in _STATIC:
            return self._reply(404)
        path = _WEB / _STATIC[self.path]
        try:
            if _WEB.is_symlink() or path.is_symlink() or not path.is_file():
                return self._reply(404)
            content = path.read_bytes()
        except OSError:
            return self._reply(404)
        self._reply(200, _MIME[path.suffix], content)


def make_server(provider=None):
    """Return an unstarted loopback server. The default has no data source.

    A trusted, thread-safe provider(page) may return views.project keyword
    arguments view, packets, manifest and verified_digest. The server owns
    the page and observation time. No projection is retained between requests.
    """
    server = _Preview(("127.0.0.1", 0), _Handler)
    server.provider = provider
    return server


if __name__ == "__main__":
    with make_server() as preview:
        print(f"http://{preview.authority}/", flush=True)
        try:
            preview.serve_forever()
        except KeyboardInterrupt:
            pass
