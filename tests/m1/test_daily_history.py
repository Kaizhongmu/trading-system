"""Transport doubles and generated numerical boundary cases only."""
from datetime import date, datetime, time
import fcntl
from pathlib import Path
import ssl
import tempfile
import unittest
from unittest.mock import patch

from trading_system import daily_history as h
from trading_system.core import ET, canonical
from trading_system.trading_clock import calendar_rows

AT = "2026-12-22T20:00:00-05:00"
AFTER = "2026-12-22T20:00:30-05:00"
RANGE = dict(start="2026-12-21", end="2026-12-22")


def row(day, **changes):
    stamp = datetime.combine(date.fromisoformat(day), time(), ET).isoformat()
    return canonical(dict(dict(timestamp=stamp, symbol="X", symbol_id=1, is_gap=False,
                               gap_fill_method=0, open=1, low=1, high=2, close=2, volume=1),
                          **changes))


def sample(**changes):
    return row(RANGE["start"]) + b"\n" + row(RANGE["end"], **changes)


class HistoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for key, value in (("timestamp", AT), ("monotonic_ns", 10), ("_request", (None, sample()))):
            scope = patch.object(h, key, return_value=value)
            setattr(self, key, scope.start())
            self.addCleanup(scope.stop)

    def fetch(self, code="X", **changes):
        return h.fetch_history(code, self.root, **dict(RANGE, **changes))

    def test_one_route_and_pinned_replay(self):
        r = self.fetch()
        self.assertEqual(r["status"], "ok", r)
        self._request.assert_called_once_with("/api/v1/bars/stocks/us/X/1d?start=2026-12-21&end=2026-12-22")
        rid = r["receipt_id"]
        self.assertEqual(h.load_history(self.root, rid), r)
        self.assertFalse(r["eligible"] or r["adjusted"])
        self.assertIsNone(r["published_at"])
        for at in ("2026-12-22T19:59:59-05:00", AFTER):
            self.assertEqual(h.load_history(self.root, rid, as_of=at)["status"], "error")
        for path in self.root.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            old = path.read_bytes()
            path.write_bytes(old + b" ")
            self.assertEqual(h.load_history(self.root, rid)["status"], "error")
            path.write_bytes(old)

    def test_nonsliding_history(self):
        start = "2026-01-01"
        calendar = calendar_rows(date(2026, 1, 1), date(2026, 12, 22), available_at=AT)
        wire = b"\n".join(row(s["session_date"]) for s in calendar if s["open_at"])
        self._request.return_value = (None, wire)
        r = self.fetch(start=start)
        self.assertGreater(len(r["bars"]), 100)
        self.assertEqual(r["bars"][0]["date"], "2026-01-02")
        self.assertEqual(h.load_history(self.root, r["receipt_id"]), r)

    def test_early_rejection(self):
        for change in (dict(code="../X"), dict(code="X?start"), dict(start="2024-01-01"),
                       dict(start="2026-12-23"), dict(end="2026-12-23"),
                       dict(exchange="UNKNOWN"), dict(start="2026-12-20", end="2026-12-20")):
            self.assertEqual(self.fetch(**change)["status"], "error")
        self.root.chmod(0o755)
        self.assertEqual(self.fetch()["status"], "error")
        self._request.assert_not_called()

    def test_cooldown_after_http_error_and_no_redirect(self):
        self._request.return_value = ("HTTP_302", None)
        failed = self.fetch()
        self.assertEqual(failed["error"], "HTTP_302")
        self.assertEqual(h.load_history(self.root, failed["receipt_id"]), failed)
        self.timestamp.return_value = AFTER
        self.assertEqual(self.fetch("Y")["error"], "RANGE_COOLDOWN")
        self.monotonic_ns.return_value += 30_000_000_000
        self.timestamp.return_value = AT
        self.assertEqual(self.fetch("Y")["error"], "RANGE_COOLDOWN")
        self._request.assert_called_once()
        self.timestamp.return_value = AFTER
        self._request.side_effect = ssl.SSLCertVerificationError()
        self.assertEqual(self.fetch()["error"], "TLS_CERTIFICATE")
        self.assertEqual(self.fetch()["error"], "RANGE_COOLDOWN")
        self.assertEqual(self._request.call_count, 2)

    def test_lock_and_abandoned_request(self):
        with h._directory(self.root) as fd:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.fetch()["error"], "RANGE_BUSY")
        self._request.assert_not_called()
        with patch.object(h, "_request", side_effect=KeyboardInterrupt()):
            with self.assertRaises(KeyboardInterrupt):
                self.fetch()
        self.assertEqual(self.fetch()["error"], "UNFINISHED_REQUEST")
        self._request.assert_not_called()

    def test_different_clock_scope_requires_a_whole_local_interval(self):
        self.assertEqual(self.fetch()["status"], "ok")
        self.timestamp.return_value = AFTER
        with patch.object(h, "_CLOCK", "system-other"), patch.object(h, "_IMPORTED_NS", 50):
            self.monotonic_ns.return_value = 30_000_000_049
            self.assertEqual(self.fetch()["error"], "RANGE_COOLDOWN")
            self._request.assert_called_once()
            self.monotonic_ns.return_value += 1
            self.assertEqual(self.fetch()["status"], "ok")
            self.assertEqual(self._request.call_count, 2)

    def test_half_day_desk_guard_and_archive_change(self):
        self.timestamp.return_value = "2026-12-24T14:00:00-05:00"
        self.assertEqual(self.fetch(end="2026-12-24")["error"], "NOT_CLOSED")
        self._request.assert_not_called()
        self.timestamp.return_value = AT
        self.fetch()
        next(self.root.glob("*.req")).write_bytes(b"{}")
        self.assertEqual(self.fetch()["error"], "HISTORY_LEDGER")
        self._request.assert_called_once()

    def test_no_filling_or_cross_symbol(self):
        cases = [sample(symbol_id=2), sample(is_gap=True), sample(gap_fill_method=1),
                 sample(volume=0), sample(close=9), sample(symbol="Y"), row(RANGE["start"]),
                 row(RANGE["start"]) + b"\n" + row(RANGE["start"])]
        for wire in cases:
            with tempfile.TemporaryDirectory() as root:
                self._request.return_value = (None, wire)
                r = h.fetch_history("X", Path(root).resolve(), **RANGE)
                self.assertEqual(r["error"], "INVALID_DATA")
                self.assertEqual(next(Path(root).glob("*.raw")).read_bytes(), wire)
                self.assertFalse(h.load_history(Path(root).resolve(), r["receipt_id"])["bars"])

    def test_prior_raw_must_be_exclusive_complete_and_bound_before_another_call(self):
        self.assertEqual(self.fetch()["status"], "ok")
        self.timestamp.return_value = AFTER
        self.monotonic_ns.return_value += 30_000_000_000
        first = next(self.root.glob("*.raw"))
        raw = first.read_bytes()
        other = self.root / "orphan.raw"
        other.write_bytes(raw)
        self.assertEqual(self.fetch()["error"], "HISTORY_LEDGER")
        other.unlink()
        first.chmod(0o644)
        self.assertEqual(self.fetch()["error"], "HISTORY_LEDGER")
        first.chmod(0o600)
        first.write_bytes(raw + b" ")
        self.assertEqual(self.fetch()["error"], "HISTORY_LEDGER")
        first.unlink()
        self.assertEqual(self.fetch()["error"], "HISTORY_LEDGER")
        self._request.assert_called_once()
        first.write_bytes(raw)
        first.chmod(0o600)
        self.assertEqual(self.fetch()["status"], "ok")
        self.assertEqual(self._request.call_count, 2)


class TransportTests(unittest.TestCase):
    def test_https_no_redirect(self):
        with patch.object(h.http.client, "HTTPSConnection") as tls:
            tls.return_value.getresponse.return_value.status = 307
            self.assertEqual(h._request("/test"), ("HTTP_307", None))
            self.assertEqual(tls.call_args.args, ("getmarkethistory.com",))
            context = tls.call_args.kwargs["context"]
            self.assertTrue(context.check_hostname)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            tls.return_value.request.assert_called_once_with("GET", "/test")
            tls.return_value.close.assert_called_once()
