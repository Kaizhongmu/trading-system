"""Offline only. All source calls are intercepted."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from trading_system import refresh_sources as refresh


def bars(*dates):
    return dict(status="ok", bars=[dict(date=d) for d in dates], receipt_id="test")


class Refresh(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "vault").mkdir(mode=0o700)
        self.path = self.root / "input"
        self.path.write_bytes(b"unchanged")
        self.args = self.path, "a" * 64
        self.plan = dict(candidates="records", report_through="2026-12-23T13:00:00-05:00")
        self.data = dict(plan=self.plan, prices=self.root / "prices", output=self.root / "runs",
                         review=dict(valid_until="2026-12-27T09:00:00-05:00"),
                         params=refresh.desk_inputs.settings(), groups={"XX": "test"}, funds=["ZZ"],
                         screen=dict(status="unknown", issues=["NO_DIRECTORY_CHECK"], rows=[]))
        self.clock = self.mock(refresh, "_now", "2026-12-24T12:59:59-05:00")
        self.real_load = refresh.desk_inputs.load_plan
        self.load = self.mock(refresh.desk_inputs, "load_plan", self.data)
        self.latest = self.mock(refresh.market_feed, "load_latest", bars("2026-12-23"))
        self.fetch = self.mock(refresh.market_feed, "fetch", bars("2026-12-23"))
        self.capture = self.mock(refresh.symbol_status, "capture", "b" * 64)
        self.review = self.mock(refresh.symbol_status, "review",
                                dict(status="screened", issues=[], rows=[]))

    def mock(self, module, name, value):
        p = patch.object(module, name, return_value=value)
        self.addCleanup(p.stop)
        return p.start()

    def test_half_day_and_holidays(self):
        for stamp, session in [("2026-12-24T17:59:59Z", "2026-12-23"),
                               ("2026-12-24T18:00:00Z", "2026-12-24"),
                               ("2026-12-24T20:59:59Z", "2026-12-24"),
                               ("2026-12-24T21:00:00Z", "2026-12-24"),
                               ("2026-12-26T17:00:00Z", "2026-12-24"),
                               ("2026-07-06T19:59:59Z", "2026-07-02")]:
            self.clock.return_value = stamp
            self.assertEqual(refresh.check_once(*self.args)["target_session"], session)
        self.capture.assert_not_called()
        self.fetch.assert_not_called()

    def test_half_day_source_pending_is_distinct_from_session_and_network(self):
        for stamp in ("2026-12-24T18:00:00Z", "2026-12-24T20:59:59.999999Z"):
            self.clock.return_value = stamp
            result = refresh.refresh_once(*self.args, directory="vault")
            self.assertEqual(result["target_session"], "2026-12-24")
            self.assertIn("DAILY_INCOMPLETE", result["issues"])
            row = result["daily"]["XX"]
            self.assertEqual((row["cache_issue"],row["error"],row["attempted"]),
                             ("TARGET_MISSING","DAILY_WINDOW_PENDING",False))
        self.latest.return_value = dict(status="error",error="INVALID_ARCHIVE",bars=[])
        result = refresh.check_once(*self.args)
        self.assertEqual(result["daily"]["ZZ"]["error"],"INVALID_ARCHIVE")
        self.fetch.assert_not_called()

    def test_existing_and_legacy(self):
        result = refresh.refresh_once(*self.args, directory="vault")
        self.assertFalse(result["issues"])
        self.fetch.assert_not_called()
        self.capture.assert_called_once_with(self.root / "vault")
        self.assertEqual(result["plan"]["directory"], ["vault", "b" * 64])
        self.assertNotIn("directory", self.plan)
        self.assertEqual(self.review.call_args.args[2], {"XX": False, "ZZ": True})
        self.plan["directory"] = ["vault", "c" * 64]
        copy = refresh.refresh_once(*self.args)["plan"]
        self.assertEqual(copy["report_through"], self.plan["report_through"])
        self.assertNotEqual(copy["directory"], self.plan["directory"])
        self.assertEqual(self.path.read_bytes(), b"unchanged")

    def test_only_missing_and_no_fallback(self):
        self.latest.side_effect = [bars("2026-12-21", "2026-12-23"), bars("2026-12-23")]
        self.fetch.return_value = dict(status="error", error="NETWORK", bars=[])
        result = refresh.refresh_once(*self.args, directory="vault")
        self.fetch.assert_called_once_with("XX", "1d", self.data["prices"])
        row = result["daily"]["XX"]
        self.assertEqual((row["status"], row["cache_issue"], row["error"], row["receipt_id"]),
                         ("unknown", "DAILY_GAP", "NETWORK", None))
        self.assertIn("DAILY_INCOMPLETE", result["issues"])

    def test_stale_response_and_rate_limit(self):
        self.clock.return_value = "2026-12-24T16:00:00-05:00"
        self.plan["directory"] = ["vault", "c" * 64]
        self.capture.side_effect = ValueError("RSS_RATE")
        result = refresh.refresh_once(*self.args)
        self.assertEqual(self.fetch.call_count, 2)
        self.assertEqual(result["daily"]["ZZ"]["error"], "TARGET_MISSING")
        self.assertEqual(result["directory"]["issues"], ["RSS_RATE"])
        self.capture.assert_called_once()
        self.review.assert_not_called()
        self.assertNotIn("directory", result["plan"])
        self.assertIn("directory", self.plan)

    def test_suspended_source(self):
        self.latest.return_value = dict(status="error", error="NO_RECEIPT", bars=[])
        self.fetch.return_value = dict(status="error", error="HTTP_429", bars=[])
        self.capture.side_effect = TimeoutError()
        result = refresh.refresh_once(*self.args, directory="vault")
        self.fetch.assert_called_once()
        self.assertEqual(result["daily"]["ZZ"]["error"], "SOURCE_SUSPENDED")
        self.assertEqual(result["directory"]["issues"], ["TIMEOUT"])

    def test_rejected_before_io(self):
        for name in (None, "../bad", "/tmp"):
            with self.assertRaises(ValueError):
                refresh.refresh_once(*self.args, directory=name)
        self.plan["directory"] = ["vault", "c" * 64]
        with self.assertRaisesRegex(ValueError, "DIRECTORY_CHANGE"):
            refresh.refresh_once(*self.args, directory="other")
        self.load.side_effect = ValueError("PLAN_PIN")
        with self.assertRaisesRegex(ValueError, "PLAN_PIN"):
            refresh.refresh_once(*self.args)
        self.load.assert_called_with(*self.args, self.clock.return_value)
        self.latest.assert_not_called()
        self.capture.assert_not_called()
        self.fetch.assert_not_called()

    def test_no_overwrite_of_corrupt_archive(self):
        self.latest.return_value = dict(status="error", error="INVALID_ARCHIVE", bars=[])
        result = refresh.refresh_once(*self.args, directory="vault")
        self.fetch.assert_not_called()
        self.assertEqual(result["daily"]["XX"]["error"], "INVALID_ARCHIVE")

    def test_stop_before_request_if_the_close_intervenes(self):
        self.latest.return_value = dict(status="error",error="NO_RECEIPT",bars=[])
        for close in ("2026-12-24T13:00:00-05:00", "2026-12-23T16:00:00-05:00"):
            before = close[:11] + ("12" if "T13:" in close else "15") + ":59:59.999999-05:00"
            for sent in (0, 1):
                self.fetch.reset_mock()
                self.clock.side_effect = [before] * (1+sent) + [close] * 8
                with self.assertRaisesRegex(ValueError, "SESSION_CHANGED"):
                    refresh.refresh_once(*self.args, directory="vault")
                self.assertEqual(self.fetch.call_count, sent)
        self.capture.assert_not_called()

    def test_clock_boundary(self):
        self.clock.side_effect = [self.clock.return_value, "2026-12-24T13:00:00-05:00"]
        self.assertIn("SESSION_CHANGED", refresh.check_once(*self.args)["issues"])
        self.clock.side_effect = [self.clock.return_value, self.data["review"]["valid_until"]]
        with self.assertRaisesRegex(ValueError, "STALE_RESEARCH"):
            refresh.refresh_once(*self.args, directory="vault")
        self.capture.assert_not_called()

    def test_real_plan_pin_gate(self):
        self.path.chmod(0o600)
        self.load.side_effect = self.real_load
        with self.assertRaises(ValueError):
            refresh.refresh_once(*self.args, directory="vault")
        self.capture.assert_not_called()
        self.fetch.assert_not_called()
