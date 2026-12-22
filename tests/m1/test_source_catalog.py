"""Offline provider-discovery checks. Never use a ticker list or call an external service."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from trading_system import source_catalog as api
from trading_system.core import canonical, decode, digest

AT = "2026-02-06T21:01:00Z"
START = "2026-02-05T21:00:00Z"
UPDATE = "2026-02-06T10:30:00Z"
BEFORE = "2026-02-06T20:59:00Z"
NEXT = "2026-02-07T12:00:00Z"
BASE = dict(kind="source_run", recorded_at=START,
            data=dict(params=dict(market="X", sectors={}, comparators=["Y"], daily_ids=dict(X="a", Y="b"),
                                  history_ids=dict(X="c", Y="d"))))


def body(name):
    minute = dict(timeframe="1m", first="2025-11-10T17:00:00Z", last=START,
                  updated=UPDATE, venue="US consolidated tape", feed="consolidated")
    daily = dict(minute, timeframe="1d", first="2025-11-10T05:00:00Z",
                 last="2026-02-05T05:00:00Z", derived_from="1m")
    return dict(dataset="stocks/us", ticker=name, currency="USD", billing="Discovery is free",
                contract=dict(asset_class="us_equity"), freshness=dict(next_refresh=NEXT),
                bars=dict(timeframes=[minute, daily], route="/ignore-this"))


class Catalog(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()/"batch"
        clock = patch.object(api, "timestamp", return_value=AT)
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        notice = patch.object(api, "_NOTICE", digest(b"Discovery is free"))
        notice.start()
        self.addCleanup(notice.stop)
        self.read_one = api._read_one
        fake = patch.object(api, "_read_one", side_effect=lambda name: (200, canonical(body(name))))
        self.provider = fake.start()
        self.addCleanup(fake.stop)

    def capture(self):
        with patch.object(api.live_book, "read", return_value=[BASE]):
            return api.capture(self.folder, book=self.folder.parent, anchor={})

    def test_availability_never_produces_a_bar(self):
        pin = self.capture()
        report = api.verify(self.folder, pin=pin, source=BASE)
        self.assertEqual([c.args for c in self.provider.call_args_list], [("X",), ("Y",)])
        self.assertEqual(report["counts"]["catalog"], 2)
        self.assertEqual((report["received_bars"], report["day_credit"]), (0, 0))
        self.assertIs(report["realtime"], False)
        self.assertIsNone(report["published_at"])
        info = report["rows"]["X"]["detail"]
        self.assertEqual((info["last_daily"], info["expected_daily"], info["lag_sessions"]),
                         ("2026-02-05", "2026-02-06", 1))
        self.assertEqual(info["next_refresh_estimate"], NEXT)
        self.assertFalse(info["estimate_elapsed"])
        with self.assertRaises(FileExistsError):
            self.capture()
        self.assertEqual(self.provider.call_count, 2)

    def test_preclose_is_not_late_and_holidays_are_not_sessions(self):
        self.clock.return_value = BEFORE
        pin = self.capture()
        self.clock.return_value = NEXT
        row = api.verify(self.folder, pin=pin, source=BASE)["rows"]["X"]
        self.assertEqual(row["detail"]["lag_sessions"], 0)
        weekend = api._detail(body("X"), "X", "2026-02-08T21:30:00Z")
        self.assertEqual(weekend["lag_sessions"], 1)
        self.assertIs(weekend["estimate_elapsed"], True)

    def test_reject_ineligible_scope_before_any_request(self):
        for symbol in ("..", "X?adjust=all", "X/Y", ""):
            source = deepcopy(BASE)
            source["data"]["params"]["market"] = symbol
            for name in ("daily_ids", "history_ids"):
                source["data"]["params"][name][symbol] = "c"
            with patch.object(api.live_book, "read", return_value=[source]), \
                    self.assertRaisesRegex(ValueError, "DISCOVERY_SCOPE"):
                api.capture(self.folder, book=self.folder.parent, anchor={})
        self.provider.assert_not_called()

    def test_limit_stops_remaining_scope_no_retry(self):
        self.provider.side_effect = lambda _: (429, b"busy")
        report = api.verify(self.folder, source=BASE, pin=self.capture())
        self.assertEqual(report["counts"]["failed"], 1)
        self.assertEqual(report["counts"]["not_requested"], 1)
        self.assertEqual(self.provider.call_count, 1)

    def test_invalid_feed_is_not_replaced(self):
        self.provider.side_effect = lambda _: (200, canonical(body("Y")))
        report = api.verify(self.folder, source=BASE, pin=self.capture())
        self.assertEqual(report["counts"]["invalid"], 1)
        self.assertEqual(self.provider.call_count, 1)

    def test_bad_payload_and_future_or_ambiguous_timestamps(self):
        for keys, value in [(("billing",), "paid"), (("currency",), "EUR"),
                            (("dataset",), "other"), (("contract","asset_class"), "bond"),
                            (("bars", "timeframes", 1, "last"), "2026-02-07T05:00:00Z"),
                            (("bars", "timeframes", 1, "first"), "2025-11-10T17:00:00Z"),
                            (("bars", "timeframes", 0, "updated"), NEXT),
                            (("bars", "timeframes", 0, "last"), "2026-02-05T19:00:00Z"),
                            (("bars", "timeframes", 1, "last"), "2026-02-05T06:00:00Z"),
                            (("bars", "timeframes", 1, "derived_from"), "1s"),
                            (("bars", "timeframes", 0, "feed"), "iex")]:
            p = body("X")
            obj = p
            for k in keys[:-1]:
                obj = obj[k]
            obj[keys[-1]] = value
            with self.subTest(keys=keys):
                self.assertIsNone(api._parse(canonical(p), "X", AT))
        ambiguous = body("X")
        slots = ambiguous["bars"]["timeframes"]
        slots.append(slots[0])
        self.assertIsNone(api._parse(canonical(ambiguous), "X", AT))

    def test_external_pin_and_originals_are_required(self):
        pin = self.capture()
        for source, key in [(dict(BASE, extra=True), pin), (BASE, None), (BASE, "b"*64)]:
            with self.assertRaises(ValueError):
                api.verify(self.folder, pin=key, source=source)
        (self.folder/"01.raw").write_bytes(b"edited")
        with self.assertRaises(ValueError):
            api.verify(self.folder, pin=pin, source=BASE)

    def test_fixed_anonymous_endpoint_does_not_redirect(self):
        connection = patch.object(api.http.client, "HTTPSConnection")
        original = self.provider
        with connection as https:
            response = https.return_value.getresponse.return_value
            response.status = 302
            response.read.return_value = b"elsewhere"
            self.assertEqual(self.read_one("X"), (302, b"elsewhere"))
            https.assert_called_once_with("getmarkethistory.com", timeout=15)
            https.return_value.request.assert_called_once_with(
                "GET", "/api/v1/stocks/us/X", headers={"Accept": "application/json"})
            https.return_value.close.assert_called_once()
        original.assert_not_called()

    def test_unknown_scope_no_access(self):
        with patch.object(api.live_book, "read", return_value=[]), \
                self.assertRaisesRegex(ValueError, "DISCOVERY_NO_SOURCE"):
            api.capture(self.folder, book=self.folder.parent, anchor={})
        self.provider.assert_not_called()

    def test_cache_matches_only_at_the_observation_cutoff(self):
        pin = self.capture()
        prices = self.folder.parent/"cache"
        prices.mkdir(mode=0o700)
        def compare(dates):
            def load(symbol, interval, folder, as_of):
                self.assertEqual((interval, folder, as_of), ("1d", prices, AT))
                return dict(symbol=symbol, status="ok", adjusted=False, adjustment="raw",
                            bars=[dict(date=dates[symbol])], available_at=UPDATE,
                            receipt_id="id", source=api.market_feed.HOST)
            with patch.object(api.market_feed, "load_latest", side_effect=load):
                return api.reconcile(self.folder, pin=pin, source=BASE, prices=prices)
        item = compare(dict(X="2026-02-04", Y="2026-02-06"))
        self.assertEqual(item["compared"], dict(same_date=0, unavailable=0, catalog_behind=1,
                                                   cache_behind=1))
        same = compare(dict(X="2026-02-05", Y="2026-02-05"))
        self.assertEqual(same["compared"]["same_date"], 2)
        self.assertEqual(same["received_bars"], 0)
        self.assertEqual(same["day_credit"], 0)

    def test_changed_tariff_stops_before_second_request(self):
        item = dict(body("X"), billing="Only the first Discovery is free")
        self.provider.side_effect = lambda _: (200, canonical(item))
        report = api.verify(self.folder, source=BASE, pin=self.capture())
        self.assertEqual(report["counts"]["invalid"], 1)
        self.assertEqual(report["counts"]["not_requested"], 1)
        self.assertEqual(self.provider.call_count, 1)

    def test_wall_and_monotonic_clocks_checked_before_next_request(self):
        first = self.folder
        for n, (wall, ticks, calls) in enumerate([
                (["2026-02-01T10:00:00Z"], [], 0), ([AT, BEFORE], [1, 2], 1),
                ([AT, AT, BEFORE], [1, 2], 1), ([AT, AT], [2, 1], 1),
                ([AT, AT, AT, AT, BEFORE], [1, 1, 2, 2], 2)]):
            self.folder = first.with_name(f"clock-{n}")
            self.clock.side_effect = wall
            self.provider.reset_mock()
            with self.subTest(n=n), patch.object(api.time, "monotonic", side_effect=ticks), \
                    self.assertRaisesRegex(ValueError, "DISCOVERY_CLOCK"):
                self.capture()
            self.assertEqual(self.provider.call_count, calls)
            self.assertEqual(len(list(self.folder.glob("*.req"))), calls)
            self.assertFalse((self.folder/"batch.json").exists())
            for i in range(1, calls+1):
                self.assertTrue((self.folder/f"{i:02}.json").exists())

    def test_invalid_request_pin_even_inside_new_batch(self):
        self.capture()
        entry = self.folder/"01.json"
        batch = self.folder/"batch.json"
        value = decode(entry.read_bytes())
        entry.write_bytes(canonical(dict(value, request_pin=None)))
        record = decode(batch.read_bytes())
        record["pins"][0] = digest(entry.read_bytes())
        batch.write_bytes(canonical(record))
        with self.assertRaisesRegex(ValueError, "DISCOVERY_PIN"):
            api.verify(self.folder, pin=digest(batch.read_bytes()), source=BASE)
