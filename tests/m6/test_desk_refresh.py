"""Structural negative controls only. No network, market downloads or real issuers."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from trading_system import desk_refresh as cli, refresh_sources as refresh
from trading_system.core import canonical, decode
from trading_system.desk_inputs import settings
from trading_system.shadow_exchange import store_new, private_read


class SealedRefresh(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.plan = self.root / "original"
        self.base = dict(directory=["vault", "old"], report_through="2026-12-23T12:15:00-05:00",
                         output="runs", review=["review", "a" * 64])
        self.pin = store_new(self.plan, canonical(self.base))
        self.version = settings()["calendar_version"]
        self.start = "2026-12-24T12:59:00-05:00"
        self.finish = "2026-12-24T12:59:30-05:00"
        self.now = "2026-12-24T12:59:31-05:00"
        self.day = "2026-12-23"
        self.report = dict(
            mode="refresh", plan=dict(self.base, directory=["vault", "new"]),
            started_at=self.start, finished_at=self.finish, target_session=self.day,
            directory=dict(source="www.nasdaqtrader.com", attempted=True, status="screened",
                           batch_id="new", sealed_at=self.finish),
            daily={"XX": dict(source=refresh.market_feed.HOST, status="ok", error=None,
                              receipt_id="control", latest_session=self.day, available_at=self.start)})

    def record(self):
        path, pin = cli._record(self.plan, self.pin, self.report)
        return path, decode(private_read(path, pin))

    def bind(self, data, stamp=None):
        return refresh.bind_refresh(self.root, data, ["XX"], self.version, stamp or self.now)

    def test_unordered_directory_replay_preserves_identity_and_gaps(self):
        first = dict(symbol="XX", issues=["STATUS"])
        second = dict(symbol="YY", issues=["MISSING"])
        def compare(rows, errors=("XX", "YY")):
            return cli._screen_key(dict(status="screened", rows=rows, issues=list(errors)), {"XX", "YY"})
        current = compare([first, second])
        self.assertEqual(current, compare([second, first], ("YY", "XX")))
        self.assertNotEqual(current, compare([dict(first, issues=["MISSING"]), second]))
        for bad in ([first], [first, first], [first, first, second]):
            with self.assertRaisesRegex(ValueError, "REFRESH_SCREEN"):
                compare(bad)
        with self.assertRaisesRegex(ValueError, "REFRESH_SCREEN"):
            compare([first, second], ("XX", "XX"))

    def test_article_may_not_move_to_another_company(self):
        links = {"XX": ["entry"], "YY": []}
        rows = [dict(instrument_id=s, news=[dict(article_ref=r) for r in refs])
                for s, refs in links.items()]
        cli._check_links(links, rows)
        rows[0]["news"], rows[1]["news"] = rows[1]["news"], rows[0]["news"]
        with self.assertRaisesRegex(ValueError, "REFRESH_LINKS"):
            cli._check_links(links, rows)

    def test_verification_rejects_an_unbound_receipt(self):
        with self.assertRaisesRegex(ValueError, "REFRESH_PIN"):
            cli.verify_update(self.plan, None)

    def test_new_files_keep_original_scope(self):
        first, data = self.record()
        second, other = self.record()
        self.assertNotEqual(first, second)
        self.assertEqual(data, other)
        self.assertEqual(decode(private_read(self.plan, self.pin)), self.base)
        self.assertEqual(self.bind(data)["origin"], ["original", self.pin])

    def test_reject_crossed_cutoff_or_wrong_time(self):
        _, plan = self.record()
        for key, stamp in (("finished_at", self.now.replace("31", "32")),
                           ("started_at", self.now), ("target_session", "2026-12-24")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.bind(dict(plan, refresh=dict(plan["refresh"], **{key: stamp})))
        for stamp in ("13:00:00", "15:00:31", "16:00:00"):
            with self.subTest(at=stamp), self.assertRaisesRegex(ValueError, "SESSION_CHANGED"):
                self.bind(plan, "2026-12-24T"+stamp+"-05:00")

    def test_existing_half_day_afternoon_input_cannot_label_yesterday_as_today(self):
        self.start = "2026-12-24T15:00:00-05:00"
        self.finish = "2026-12-24T15:00:30-05:00"
        self.now = "2026-12-24T15:00:31-05:00"
        self.report.update(started_at=self.start, finished_at=self.finish)
        self.report["directory"]["sealed_at"] = self.finish
        _, old = self.record()
        with self.assertRaisesRegex(ValueError, "SESSION_CHANGED"):
            self.bind(old)
        self.report["target_session"] = "2026-12-24"
        _, stale = self.record()
        with self.assertRaisesRegex(ValueError, "REFRESH_PENDING"):
            self.bind(stale)
        self.report["daily"]["XX"].update(latest_session="2026-12-24",available_at=self.start)
        _, premature = self.record()
        with self.assertRaisesRegex(ValueError, "REFRESH_PENDING"):
            self.bind(premature)
        self.report["daily"]["XX"].update(status="unknown",attempted=False,
                  error="DAILY_WINDOW_PENDING",cache_issue="TARGET_MISSING",latest_session=self.day)
        _, pending = self.record()
        self.assertEqual(self.bind(pending)["target_session"], "2026-12-24")
        pending["refresh"]["daily"]["XX"]["attempted"] = True
        with self.assertRaisesRegex(ValueError, "REFRESH_PENDING"):
            self.bind(pending)

    def test_no_new_plan_or_source_scope(self):
        _, plan = self.record()
        for changed in (dict(output="other"), dict(directory=["different", "new"]),
                        dict(directory=["vault", "old"]), dict(review=["other", "a" * 64]),
                        dict(report_through=self.now)):
            with self.assertRaises(ValueError):
                self.bind(dict(plan, **changed))
        for change in (dict(daily={}), dict(origin=["original", "b" * 64]), dict(mode="offline")):
            with self.assertRaises(ValueError):
                self.bind(dict(plan, refresh=dict(plan["refresh"], **change)))

    def test_capture_failure_must_not_swap_receipts(self):
        report = deepcopy(self.report)
        report["daily"]["XX"].update(status="unknown", error="NETWORK", receipt_id=None)
        with patch.object(refresh.market_feed, "load_latest", side_effect=AssertionError):
            selected = refresh.selected_daily("XX", self.root, self.now, report)
            self.assertEqual(selected["error"], "NETWORK")
            self.assertEqual(selected["bars"], [])

    def test_changed_cache_rejected(self):
        expected = dict(status="ok", receipt_id="control", available_at=self.start,
                        bars=[dict(date=self.day)])
        with patch.object(refresh.market_feed, "load_latest", return_value=expected) as get:
            def select():
                return refresh.selected_daily("XX", self.root, self.now, self.report)
            self.assertEqual(select(), expected)
            get.assert_called_once_with("XX", "1d", self.root, as_of=self.finish)
            for change in ({"receipt_id": "different"}, {"available_at": self.now},
                           {"bars": []}, {"bars": [dict(date="2026-12-22")]}):
                get.return_value = dict(expected, **change)
                self.assertEqual(select()["error"], "REFRESH_CHANGED")

    def test_offline_never_writes_plan(self):
        self.report["mode"] = "offline"
        with self.assertRaisesRegex(ValueError, "NO_OFFLINE_PUBLICATION"):
            self.record()
        self.assertEqual(list(self.root.iterdir()), [self.plan])

    def test_no_two_collectors_or_unverified_control(self):
        with cli._collector(self.root):
            with self.assertRaises(BlockingIOError):
                with cli._collector(self.root):
                    self.fail("collector overlapped")
        with patch.object(refresh.market_feed, "fetch", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "INPUT_PIN"):
                cli.update_once(self.plan, "a" * 64)
