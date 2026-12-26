"""Closed-session prices reach the outcome queue without changing earlier reviews."""
from datetime import datetime, timedelta
from math import log
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from trading_system import market_feed
from trading_system.core import canonical, instant
from trading_system.runtime import service, workspace, result
from trading_system.runtime.book import Book
from trading_system.runtime.engine import Engine
from trading_system.runtime.clock import et, calendar
from trading_system.runtime.daily_refresh import close_window, complete_refresh, request_close
from trading_system.runtime.inputs import names
import test_company_handoff as case
from test_refresh import CFG


def raw_close(engine, when):
    engine.feed.put(
        dict(
            kind="daily",
            fixture=True,
            symbol="UNIT",
            day=case.day,
            open=90.0,
            high=92.0,
            low=88.0,
            close=89.0,
            volume=780,
            source="fixture_raw",
            adjustment="raw",
            available_at=when.isoformat(),
        )
    )


class ReceivedClose(TestCase):
    def test_announced_action_blocks_raw_cross_day_facts_and_estimates_only(self):
        from unittest.mock import patch
        from test_application import FIRST, LAST, SETTINGS, fill
        from trading_system.runtime.market_view import snapshot

        for adjusted, action_day in [(False, FIRST), (False, "prev"), (True, FIRST)]:
            with self.subTest(adjusted=adjusted, action=action_day), TemporaryDirectory() as tmp:
                book = Book(Path(tmp).resolve() / "fixture", "fixture")
                try:
                    book.select(et(FIRST, "00:00").isoformat(), **SETTINGS)
                    e = Engine(book, FIRST, LAST)
                    prev = e.dates[FIRST]["previous_session"]
                    action = prev if action_day == "prev" else action_day
                    put = e.feed.put

                    def inject(x):
                        if x["kind"] == "daily":
                            if not adjusted:
                                x["adjustment"] = "raw"
                                x.pop("adjustment_version")
                            if x["day"] == action and x["symbol"] == "AAA":
                                x["corporate_action"] = True
                        return put(x)

                    with patch.object(e.feed, "put", side_effect=inject):
                        fill(e, n=2)
                    stamp = et(LAST, "16:10").isoformat()
                    e.run(through=stamp)
                    x = result.project(book, stamp, symbol="AAA", day=FIRST)
                    m = snapshot(book, SETTINGS, et(FIRST, "13:01").isoformat())["instruments"][0]
                    fact = x["closing"]["days"][-1]
                    self.assertIsNotNone(fact["close_position"])
                    if adjusted:
                        self.assertIn("return_1", m)
                        self.assertIsNotNone(fact["return_bps"])
                        self.assertIsNotNone(book.read("daily", LAST)["card"]["mu_id"])
                    else:
                        self.assertEqual(m["action_days"], [action])
                        self.assertNotIn("return_1", m)
                        for k in ("gap_bps", "return_bps", "ma_distance_sigma", "volume_ratio"):
                            self.assertIsNone(fact[k])
                        self.assertIn("RAW_CORPORATE_ACTION", book.read("daily", LAST)["gaps"])
                        self.assertFalse(book.read("daily", LAST)["issued"])
                        if action == FIRST:
                            self.assertEqual(x["status"], "mature")
                            self.assertIsNotNone(x["points"][1]["actual_bps"])
                            self.assertIsNone(x["points"][0]["actual_bps"])
                        else:
                            self.assertEqual(x["status"], "stopped")
                finally:
                    book.close()

    def test_unissued_streak_returns_no_inference(self):
        from test_application import FIRST, LAST, SETTINGS

        with TemporaryDirectory() as tmp:
            book = Book(Path(tmp).resolve() / "fixture", "fixture")
            self.addCleanup(book.close)
            book.select(et(FIRST, "00:00").isoformat(), **SETTINGS)
            e = Engine(book, FIRST, LAST)
            at = et(LAST, "16:01").isoformat()
            for day, high in zip([e.dates[FIRST]["previous_session"], FIRST, LAST], [12, 13, 14]):
                e.feed.put(
                    dict(
                        kind="daily",
                        fixture=True,
                        symbol="AAA",
                        day=day,
                        source="fixture",
                        available_at=at,
                        open=high - 1,
                        low=high - 2,
                        high=high,
                        close=high,
                        volume=125,
                        adjustment="adjusted",
                        adjustment_version="one",
                    )
                )
            e.run(through=at)
            x = result.project(book, at, symbol="AAA", day=LAST)
            self.assertEqual(x["status"], "stopped")
            self.assertEqual(x["closing"]["inferences"], [])
            for row in x["closing"]["days"]:
                self.assertGreater(row["return_bps"], 0)
                self.assertEqual(row["close_position"], 1)

    def test_unissued_session_has_post_close_facts_only_after_first_valid_receipt(self):
        from test_application import FIRST, LAST, SETTINGS

        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "fixture"
            book = Book(root, "fixture")
            self.addCleanup(book.close)
            book.select(et(FIRST, "00:00").isoformat(), **SETTINGS)
            e = Engine(book, FIRST, LAST)
            stamp = lambda t: et(LAST, t).isoformat()

            def read(t, slot=None):
                return result.project(book, stamp(t), symbol="AAA", day=LAST, slot=slot)

            def price(day, when, source="fixture", close=11):
                e.feed.put(
                    dict(
                        kind="daily",
                        fixture=True,
                        day=day,
                        symbol="AAA",
                        source=source,
                        adjustment="raw",
                        available_at=stamp(when),
                        open=10,
                        high=14,
                        low=8,
                        close=close,
                        volume=100,
                    )
                )

            price(FIRST, "16:01", "unrelated", close=8)
            price(LAST, "16:03", close=12)
            price(FIRST, "16:04", close=9)
            price(LAST, "16:05", close=13)
            e.run(through=stamp("16:06"))
            self.assertEqual(read("11:45")["close_reason"], "BEFORE_WINDOW_END")
            self.assertEqual(read("16:02")["close_reason"], "DAILY_CLOSE_MISSING")
            self.assertNotIn("closing", read("16:06", 0))
            self.assertNotIn("closing", read("16:02"))
            current = read("16:03")
            self.assertEqual(current["status"], "stopped")
            self.assertNotIn("points", current)
            self.assertNotIn("prices", current)
            self.assertEqual(current["closing"], read("16:06")["closing"])
            row = current["closing"]["days"][-1]
            self.assertAlmostEqual(row["close_position"], 4 / 6)
            self.assertAlmostEqual(row["open_position"], 2 / 6)
            self.assertIsNone(row["return_bps"])
            self.assertIsNone(row["gap_bps"])
            self.assertIsNone(row["volume_ratio"])
            self.assertIsNone(row["ma_distance_sigma"])
            self.assertEqual(current["closing"]["inputs"][LAST]["close"], 12)
            self.assertIsNone(book.recorded("daily", LAST, stamp("16:06")))
            e.feed.put(
                dict(
                    kind="minute",
                    symbol="AAA",
                    source="notice",
                    day=LAST,
                    fixture=True,
                    start=stamp("11:02"),
                    end=stamp("11:03"),
                    available_at=stamp("16:07"),
                    halt_status="halted",
                )
            )
            self.assertEqual(read("16:08")["close_reason"], "DAY_INTERRUPTED")
            self.assertNotIn("closing", read("16:08"))
            self.assertEqual(current, read("16:03"))
            with self.assertRaisesRegex(ValueError, "WRONG_SELECTION"):
                result.project(book, stamp("16:06"), symbol="DDD", day=LAST)

    def test_partial_execution_selects_its_version_only_at_the_last_matching_close(self):
        from trading_system.runtime import outcomes
        from test_application import FIRST, LAST, SETTINGS, fill

        with TemporaryDirectory() as tmp:
            book = Book(Path(tmp).resolve() / "fixture", "fixture")
            self.addCleanup(book.close)

            def stamp(t):
                return et(FIRST, t).isoformat()

            book.select(stamp("00:00"), **SETTINGS)
            e = Engine(book, FIRST, LAST)
            fill(e, n=8)
            event = dict(
                available_at=stamp("09:31"),
                first_published_at=stamp("09:30"),
                symbols=["AAA"],
                event_id="late-price",
                first_day=FIRST,
            )
            e.run(through=stamp("09:30:59"))
            book.once(
                "register",
                event["available_at"],
                lambda: outcomes.register_events(
                    book, e.feed, SETTINGS, e.dates, [event], event["available_at"]
                ),
            )
            key, origin, _ = next(book.rows("event_origin", stamp("09:31")))
            trade = dict(
                at=stamp("09:31:01"),
                available_at=stamp("09:31:02"),
                event_id=event["event_id"],
                symbols=["AAA", "BBB", "CCC"],
                adjusted=[70.0, 72.0, 74.0],
                verified_ref="receipt",
                first_executable=True,
                adjustment="adjusted",
                adjustment_version="fixture-2",
                interruptions=[],
            )
            for t in ("13:11:13.123456", "13:11:14"):
                e.feed.put(dict(kind="event_trade", fixture=True, available_at=stamp(t), record=trade))
            previous = e.dates[FIRST]["previous_session"]
            expected = []
            for s in trade["symbols"]:
                for d in (previous, FIRST):
                    row = e.feed.price(s, d, stamp("13:01"))
                    matched = dict(
                        row,
                        available_at=stamp("13:12:45" if s == "CCC" and d == FIRST else "13:12:04"),
                        adjustment_version="fixture-2",
                        close=row["close"] + 0.03,
                    )
                    e.feed.put(matched)
                    if d == FIRST:
                        expected.append(matched["close"])
            trades = [d for d, s in e.dates.items() if s["open_at"]]
            item = book.read("event_window", key + "/0")
            before = stamp("13:12:44.999999")
            e.run(through=before)
            self.assertIsNone(book.recorded("event_window", key + "/0", before))
            self.assertEqual(
                outcomes._event_label(e.feed, e.dates, trades, item, origin, before)[1],
                "ADJUSTED_LABEL_MISSING",
            )
            at = stamp("13:12:45")
            e.run(through=at)
            actual = book.recorded("event_window", key + "/0", at)
            parts = {}
            label, gap = outcomes._event_label(e.feed, e.dates, trades, item, origin, at, evidence=parts)
            self.assertIsNone(gap)
            self.assertEqual(actual, label)
            self.assertEqual(instant(actual["available_at"]), instant(at))
            self.assertIsNone(actual["on_bps"])
            self.assertEqual([v["version"] for v in parts["legs"]], ["fixture-2"] * 3)
            self.assertEqual(instant(parts["trade_received"]), instant(stamp("13:11:13.123456")))
            y, m, s = [10000 * log(end / start) for start, end in zip(trade["adjusted"], expected)]
            self.assertAlmostEqual(
                actual["id_bps"], y - origin["beta"]["market"] * m - origin["beta"]["sector"] * s
            )
            e.feed.put(
                dict(
                    kind="event_trade",
                    fixture=True,
                    available_at=stamp("13:13"),
                    record=dict(trade, verified_ref="second"),
                )
            )
            self.assertEqual(
                outcomes._event_label(e.feed, e.dates, trades, item, origin, stamp("13:13"))[1],
                "PARTIAL_TRADE_MISSING",
            )
            self.assertEqual(book.recorded("event_window", key + "/0", stamp("13:13")), actual)
            book.verify()

    def test_first_compatible_prices_survive_raw_refreshes_and_revisions(self):
        day = case.day
        arrived = et(day, "16:17:43.321")
        later = et(day, "23:59:30")
        for raw_clock in ("16:00:17.100", "16:35:19.555"):
            with self.subTest(raw_clock=raw_clock), TemporaryDirectory() as temp:
                e = case.prepared(Path(temp).resolve(), amplitude=True)
                b = e.b
                try:
                    b.select(case.lab.clock("17:00"), **case.new)
                    case.scheduled(e, case.new)
                    raw_close(e, et(day, raw_clock))
                    case.add_closes(e, available=arrived.isoformat())
                    # The revised print can enter tomorrow's inputs, never today's target.
                    case.add_closes(e, available=et(day, "17:40").isoformat(), offset=1)
                    e.run(through=later.isoformat())

                    def shown(t):
                        return result.project(b, t.isoformat(), symbol="UNIT", day=day)

                    self.assertIsNone(shown(et(day, "09:42"))["reason"])
                    self.assertFalse(shown(et(day, "09:42"))["window_ended"])
                    earlier = shown(arrived - timedelta(microseconds=1))
                    self.assertEqual(earlier["status"], "pending")
                    self.assertEqual(
                        earlier["reason"],
                        "LABEL_BASIS_MISMATCH"
                        if raw_clock.startswith("16:00")
                        else "DAILY_CLOSE_MISSING",
                    )
                    self.assertIsNone(earlier["prices"])
                    self.assertIsNone(earlier["closing"])
                    self.assertEqual(earlier["event_results"][0]["reason"], "ADJUSTED_LABEL_MISSING")
                    for t in (arrived, later):
                        data = shown(t)
                        self.assertEqual(data["status"], "mature")
                        self.assertEqual(instant(data["label_at"]), arrived)
                        self.assertEqual(data["prices"]["session"]["adjustment"], "adjusted")
                        self.assertEqual(data["prices"]["session"]["close"], 110.9)
                        closing = data["closing"]
                        self.assertEqual(closing["at"], data["label_cutoff"])
                        values = closing["inputs"][day]
                        self.assertEqual(values["close"], 110.9)
                        self.assertEqual(values["source"], data["prices"]["session"]["source"])
                        self.assertEqual(values["previous_close"], data["prices"]["previous"]["close"])
                        obs = closing["days"][-1]
                        self.assertEqual(obs["snapshot_ref"], values["snapshot_ref"])
                        self.assertAlmostEqual(obs["return_bps"], data["points"][2]["actual_bps"])
                        self.assertAlmostEqual(obs["gap_bps"], data["points"][0]["actual_bps"])
                        self.assertIsNotNone(data["prices"]["previous"])
                        self.assertAlmostEqual(data["points"][1]["actual_bps"], 10000 * log(110.9 / 110))
                        (event,) = data["event_results"]
                        self.assertEqual(instant(event["label_at"]), arrived)
                        self.assertAlmostEqual(event["id_bps"], 23.7613985979)
                    self.assertEqual(shown(later)["training"]["errors_used"], 1)
                    step = b.latest("checkpoint", later.isoformat())
                    self.assertTrue(step["eligible"])
                    self.assertEqual(step["target"], "2026-12-29")
                    selected = e.feed.panel(case.new, et(day, "16:36").isoformat(), step["target"])
                    self.assertEqual(selected[day]["UNIT"]["adjustment"], "adjusted")
                    self.assertAlmostEqual(
                        e.feed.panel(case.new, later.isoformat(), step["target"])[day]["UNIT"]["close"],
                        111.1,
                    )
                    self.assertTrue(
                        any(
                            v["adjustment"] == "raw"
                            for v in e.feed.prices("UNIT", day, later.isoformat())
                        )
                    )
                    b.verify()
                finally:
                    b.close()

    def test_last_session_receipts_after_deployment_are_separate_from_final_clock(self):
        day = case.day
        arrival = et("2026-12-29", "07:13:41.123")
        as_of = et("2026-12-29", "11:00")
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            e = case.prepared(root, amplitude=True)
            b = e.b
            try:
                b.select(case.lab.clock("17:00"), **case.new)
                case.scheduled(e, case.new)
                raw_close(e, et(day, "23:59:59.120"))
                case.add_closes(e, available=arrival.isoformat())
                e.run(through=et(day, "23:59:59").isoformat())
                checkpoint = b.latest("checkpoint", as_of.isoformat())
                e.finish(as_of.isoformat())
                before = result.project(
                    b, (arrival - timedelta(microseconds=1)).isoformat(), symbol="UNIT", day=day
                )
                self.assertEqual(before["reason"], "LABEL_BASIS_MISMATCH")
                self.assertIsNone(before["closing"])
                self.assertEqual(before["event_results"][0]["status"], "pending")
                data = result.project(b, arrival.isoformat(), symbol="UNIT", day=day)
                self.assertEqual(instant(data["label_at"]), arrival)
                self.assertEqual(instant(data["event_results"][0]["label_at"]), arrival)
                self.assertFalse(data["training"]["label_known"])
                self.assertIsNone(b.read("daily", "2026-12-29"))
                self.assertEqual(checkpoint, b.latest("checkpoint", as_of.isoformat()))
                verified = b.verify()
            finally:
                b.close()
            b = Book(root / "fixture", "fixture")
            try:
                resumed = Engine(b, case.first, day)
                resumed.run()
                resumed.finish(as_of.isoformat())
                self.assertEqual(b.verify(), verified)
                self.assertEqual(result.project(b, arrival.isoformat(), symbol="UNIT", day=day), data)
            finally:
                b.close()

    def test_day_and_event_appear_at_receipt_and_survive_resume(self):
        day = case.day
        arrived = et(day, "16:17:43.321")
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            e = case.prepared(root, amplitude=True)
            b = e.b
            try:
                b.select(case.lab.clock("17:00"), **case.new)
                case.scheduled(e, case.new)
                case.add_closes(e, available=arrived.isoformat())
                prior = arrived - timedelta(microseconds=1)
                e.run(through=prior.isoformat())
                first = b.read("review", day)
                self.assertEqual(first["intraday"]["model"]["n"], 0)

                def shown(book, t):
                    return result.project(book, t.isoformat(), symbol="UNIT", day=day)

                self.assertEqual(shown(b, prior)["status"], "pending")
                e.run(through=arrived.isoformat())
                after = shown(b, arrived)
                self.assertEqual(after["status"], "mature")
                self.assertEqual(instant(after["label_at"]), arrived)
                (event,) = after["event_results"]
                self.assertEqual(instant(event["label_at"]), arrived)
                v = next(p for p in after["points"] if p["target"] == "intraday")
                self.assertAlmostEqual(v["actual_bps"], 10000 * log(110.9 / 110))
                self.assertAlmostEqual(v["model"]["error_bps"], v["actual_bps"] - v["model"]["mean_bps"])
                self.assertEqual(shown(b, prior)["status"], "pending")
                self.assertEqual(b.read("review", day), first)
                before = b.verify()
            finally:
                b.close()
            b = Book(root / "fixture", "fixture")
            try:
                e = Engine(b, case.first, day)
                e.run(through=arrived.isoformat())
                self.assertEqual(b.verify(), before)
                self.assertEqual(shown(b, arrived), after)
                self.assertFalse(e.settle_received((arrived + timedelta(seconds=3)).isoformat()))
                e.run(through=et(day, "23:59:02").isoformat())
                later = shown(b, et(day, "23:59:02"))
                self.assertTrue(later["training"]["label_known"])
                self.assertEqual(later["training"]["errors_used"], 1)
                self.assertEqual(later["label_at"], after["label_at"])
            finally:
                b.close()

    def test_early_close_waits_for_the_feed_and_holiday_stays_idle(self):
        dates = {s["session_date"]: s for s in calendar("2026-11-25", "2026-12-25")}
        for d in ("2026-11-27", "2026-11-30"):
            s = dates[d]
            self.assertIsNone(close_window(s, et(d, "16:00:14.999999").isoformat()))
            self.assertEqual(close_window(s, et(d, "16:00:15").isoformat()), et(d, "16:00:15"))
            self.assertEqual(close_window(s, et(d, "16:15").isoformat()), et(d, "16:15"))
            self.assertIsNone(close_window(s, et(d, "23:50").isoformat()))
        for d in ("2026-11-26", "2026-11-28", "2026-12-25"):
            self.assertIsNone(close_window(dates[d], et(d, "16:30").isoformat()))

    def test_a_failed_batch_waits_for_the_single_retry(self):
        d = "2026-11-27"
        s = next(s for s in calendar(d, d) if s["session_date"] == d)
        with TemporaryDirectory() as tmp:
            b = Book(Path(tmp) / "local", "local")
            try:
                from trading_system.runtime.market_view import snapshot

                market = snapshot(b, CFG, et(d, "13:10").isoformat())
                self.assertEqual(instant(market["next_close_check"]), et(d, "16:00:15"))
                self.assertEqual(market["complete"], 0)
                loader = Mock(active=None)
                at = et(d, "16:00:15").isoformat()
                token = request_close(loader, b, CFG, s, at, None)
                loader.request.assert_called_once_with(CFG, at)
                b.once(
                    "done",
                    at,
                    lambda: b.send(
                        "daily_refresh",
                        "done",
                        dict(
                            started=at,
                            symbols=list(names(CFG)),
                            interrupted=False,
                            received=0,
                            gaps=["network"],
                        ),
                    ),
                )
                request_close(loader, b, CFG, s, et(d, "16:04").isoformat(), token)
                request_close(loader, b, CFG, s, et(d, "16:04").isoformat(), None)
                self.assertEqual(loader.request.call_count, 1)
                retry = request_close(loader, b, CFG, s, et(d, "16:16").isoformat(), token)
                request_close(loader, b, CFG, s, et(d, "21:00").isoformat(), retry)
                self.assertEqual(loader.request.call_count, 2)
            finally:
                b.close()

    def test_running_service_fetches_early_close_once_then_reuses_verified_receipts(self):
        # Only the HTTP response and wall clock are substituted. The service's
        # real download worker, archive reader, writer and selection loop run.
        day = "2026-11-27"
        clock = et(day, "13:02")
        calls = []

        class ProbeClock(datetime):
            @classmethod
            def now(cls, tz):
                return clock.astimezone(tz)

        def wire(symbol):
            trade_day = "2026-11-25" if clock.hour < 16 else day
            calls.append((symbol, trade_day))
            return None, canonical(
                dict(
                    symbol=symbol,
                    timestamp=et(trade_day, "00:00").isoformat(),
                    open=99,
                    close=100,
                    high=102,
                    low=98,
                    volume=121,
                    is_gap=False,
                    gap_fill_method=0,
                )
            )

        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            b = Book(root / "local", "local")
            self.addCleanup(b.close)
            b.select(clock.isoformat(), **CFG)
            restarting = False

            def endpoint(*args, stopped, notify, runtime, **kwargs):
                turns = 0

                def advance(_):
                    nonlocal clock, turns
                    turns += 1
                    if turns > 100 or runtime.get("error"):
                        stopped.set()
                        return
                    if not runtime.get("refreshing_daily"):
                        if restarting or clock.hour >= 16:
                            stopped.set()
                            return
                        clock = et(day, "16:00:15")
                    else:
                        Event().wait(0.01)

                notify.wait = advance
                return Mock()

            with patch.object(market_feed, "datetime", ProbeClock), patch.object(
                market_feed, "_request", wire
            ), patch.object(service, "now", side_effect=lambda: clock), patch.object(
                workspace, "now", side_effect=lambda: clock
            ), patch.object(
                service, "server", side_effect=endpoint
            ), patch.object(
                service.signal, "signal"
            ), patch(
                "trading_system.runtime.daily_refresh.configure_ca"
            ):

                def serve():
                    service.serve(root, 0, root / "unused", fetch=True, reader=False)
                    self.assertIsNone(b.latest("fault", clock.isoformat()))

                serve()
                self.assertEqual(
                    calls, [(symbol, d) for d in ("2026-11-25", day) for symbol in names(CFG)]
                )
                self.assertTrue(complete_refresh(b, CFG, clock.isoformat()))
                self.assertFalse(complete_refresh(b, dict(CFG, symbol="OTHER"), clock.isoformat()))
                self.assertEqual(b.latest("daily_refresh", clock.isoformat())["received"], 4)
                old = b.verify()
                restarting = True
                clock = et(day, "16:21")
                serve()
                self.assertEqual(len(calls), 8)
                self.assertEqual(b.verify()["inputs"], old["inputs"])
                self.assertEqual(len(list(b.rows("daily_refresh", clock.isoformat()))), 2)
