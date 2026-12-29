"""Anonymous local-only refresh and quote tests. No external source is called."""
from datetime import timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from trading_system.runtime.book import Book, selection
from trading_system.runtime.inputs import Feed, names
from trading_system.runtime.clock import et
from trading_system.runtime.daily_refresh import DailyRefresh
from trading_system.runtime.market_view import snapshot
from trading_system.runtime import service, workspace

CFG = selection("AAA", "BBB", "CCC", ["DDD"])
FRI = "2026-12-25"
AT = et(FRI, "22:00").isoformat()


class Daily(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.b = Book(self.home / "local", "local")
        self.addCleanup(self.b.close)
        self.feed = Feed(self.b)
        self.stop = Event()
        self.addCleanup(self.stop.set)
        self.refresh = DailyRefresh(self.home, clock=lambda: AT, stop=self.stop)

    def finish(self):
        item = self.refresh.results.get(timeout=4)
        self.refresh.results.put(item)
        return self.refresh.drain(self.feed)

    @patch("trading_system.runtime.daily_refresh.configure_ca")
    @patch("trading_system.runtime.daily_refresh.market_feed.fetch")
    def test_slow_price_source_never_owns_the_journal_or_blocks_another_selection(self, pull, ca):
        began, release = Event(), Event()

        def get(symbol, *args):
            began.set()
            release.wait(4)
            return dict(status="error", error="NETWORK")

        pull.side_effect = get
        started = et(FRI, "21:59:58").isoformat()
        self.refresh.request(CFG, started)
        self.assertTrue(began.wait(2))
        self.assertIsNone(self.refresh.drain(self.feed))
        self.refresh.scheduled(self.b, CFG, AT, et(FRI, "22:00"))
        self.refresh.request(CFG, AT)
        new = dict(CFG, symbol="EEE")
        self.refresh.request(new, AT)
        self.b.select(AT, **new)
        self.refresh.scheduled(self.b, CFG, AT, et(FRI, "22:00"))
        release.set()
        abandoned = self.finish()
        self.assertTrue(abandoned["interrupted"])
        record = self.finish()
        self.assertFalse(record["interrupted"])
        self.assertEqual(set(record["gaps"]), {s + "/NETWORK" for s in names(new)})
        self.assertEqual([p.args[0] for p in pull.call_args_list], ["AAA", *names(new)])
        self.assertEqual(self.b.latest("daily_refresh", AT), record)
        self.b.verify()

    def test_quote_date_and_revision_have_distinct_cutoffs(self):
        def bar(day, p, when, src="local-research"):
            self.feed.put(
                dict(
                    kind="daily",
                    day=day,
                    symbol="AAA",
                    source=src,
                    adjustment="raw",
                    open=p - 1,
                    high=p,
                    close=p,
                    low=p - 1,
                    volume=1234,
                    available_at=when,
                )
            )

        prior = "2026-12-23"
        early = "2026-12-24"
        bar(prior, 100, et(prior, "16:01").isoformat())
        bar(early, 101, et(early, "13:30").isoformat())
        bar(early, 102, et(FRI, "22:01").isoformat(), "alt-research")
        first = snapshot(self.b, CFG, et(early, "12:59").isoformat())
        self.assertEqual((first["phase"], first["last_close"]), ("during", prior))
        lag = snapshot(self.b, CFG, et(early, "13:02").isoformat())
        self.assertEqual((lag["instruments"][0]["state"], lag["complete"]), ("late", 0))
        sample = snapshot(self.b, CFG, AT)
        self.assertEqual(
            (sample["phase"], sample["last_close"], sample["next_market"]),
            ("closed", early, "2026-12-28"),
        )
        primary = sample["instruments"][0]
        self.assertEqual((primary["volume"], primary["close"]), (1234, 101))
        self.assertAlmostEqual(primary["return_1"], 99.5033085, places=5)
        self.assertNotIn("return_5", primary)
        self.assertTrue(all(r["state"] == "missing" for r in sample["instruments"][1:]))
        revision = snapshot(self.b, CFG, et(FRI, "22:02").isoformat())["instruments"][0]
        self.assertEqual(revision["close"], 102)
        self.assertNotIn("return_1", revision)
        self.assertEqual(snapshot(self.b, CFG, AT), sample)

    @patch("trading_system.runtime.daily_refresh.configure_ca")
    def test_unverified_success_does_not_give_coverage(self, ca):
        with patch(
            "trading_system.runtime.daily_refresh.market_feed.fetch",
            return_value=dict(status="ok", receipt_id="not-bound"),
        ):
            self.refresh.request(CFG, AT)
            row = self.finish()
        self.assertEqual(row["successful"], 0)
        self.assertIn("DAILY_RECEIPT_REJECTED", row["gaps"])
        self.assertEqual(snapshot(self.b, CFG, AT)["complete"], 0)

    @patch("trading_system.runtime.daily_refresh.configure_ca")
    def test_start_and_selection_use_the_same_download_worker_only_if_enabled(self, ca):
        first = et(FRI, "22:00")
        self.b.select(first.isoformat(), **CFG)
        now = first
        times = []

        class Loader:
            active = None

            def __init__(self, *a, **kw):
                pass

            def request(self, settings, requested):
                times.append((settings, requested))

            def drain(self, feed):
                pass

        alternate = dict(CFG, symbol="EEE")

        def server(*a, stopped, notify, **kw):
            def advance(_):
                nonlocal now
                now += timedelta(seconds=5)
                if len(times) == 1:
                    self.b.select(now.isoformat(), **alternate)
                elif len(times) == 2:
                    notify.set()
                else:
                    stopped.set()
                if now >= first + timedelta(seconds=24):
                    stopped.set()

            notify.wait = advance
            return Mock()

        with patch.object(service, "now", side_effect=lambda: now), patch.object(
            workspace, "now", side_effect=lambda: now
        ), patch.object(service.signal, "signal"), patch.object(
            service, "server", side_effect=server
        ), patch(
            "trading_system.runtime.daily_refresh.DailyRefresh", Loader
        ):
            service.serve(self.home, 0, self.home / "unused", fetch=True, reader=False)
        self.assertEqual([x[0]["symbol"] for x in times], ["AAA", "EEE", "EEE"])
        self.assertIsNone(self.b.latest("fault", now.isoformat()))
        self.assertEqual(self.b.latest("preview", now.isoformat())["symbol"], "EEE")
        self.b.verify()

    @patch("trading_system.runtime.daily_refresh.configure_ca")
    @patch("trading_system.runtime.daily_refresh.market_feed.fetch")
    def test_malformed_provider_output_never_succeeds_or_leaks_diagnostics(self, pull, ca):
        pull.side_effect = [
            RuntimeError("sensitive message"),
            None,
            dict(status="ok", receipt_id=[]),
            dict(status="no", error="private url"),
        ]
        self.refresh.request(CFG, AT)
        row = self.finish()
        self.assertEqual(set(row["gaps"]), {s + "/DAILY_SOURCE_ERROR" for s in names(CFG)})
        self.assertEqual(row["successful"], 0)
        self.b.verify()

    def test_changing_target_clears_the_other_targets_preview_until_rebuilt(self):
        from trading_system.runtime.desk import project
        from trading_system.runtime.outcomes import bind

        first = et(FRI, "20:00").isoformat()
        self.b.select(first, **CFG)
        self.b.once(
            "preview/" + first,
            first,
            lambda: self.b.send(
                "preview",
                first,
                dict(symbol="AAA", at=first, selection_ref=bind(CFG), companies=[{"symbol": "AAA"}]),
            ),
        )
        original = project(self.b, at=first)["research"]
        self.assertEqual(original["symbol"], "AAA")
        self.assertEqual(original["companies"], [{"symbol": "AAA"}])
        self.assertFalse(original["comparisons"])
        self.b.select(AT, **dict(CFG, symbol="EEE"))
        d = project(self.b, at=AT)
        self.assertTrue(d["research"]["updates_pending"])
        self.assertNotIn("companies", d["research"])
        self.assertEqual(d["market"]["selection"], "EEE")
        self.assertIsNone(d["provisional"])

    @staticmethod
    def _wire(symbol):
        from trading_system.core import canonical

        return None, canonical(
            dict(
                symbol=symbol,
                timestamp="2025-01-06T00:00:00-05:00",
                open=99,
                close=100,
                high=102,
                low=98,
                volume=121,
                is_gap=False,
                gap_fill_method=0,
            )
        )

    @patch("trading_system.runtime.daily_refresh.configure_ca")
    def test_new_receipts_match_explicit_symbols_and_racing_intake(self, ca):
        from trading_system import market_feed

        self.refresh.clock = workspace.stamp
        with patch.object(market_feed, "_request", side_effect=self._wire):
            start = workspace.stamp()
            self.refresh.request(CFG, start)
            item = self.refresh.results.get(timeout=5)
            self.assertEqual(len(item[0]), 4)
            self.assertEqual(len(self.feed.archive(self.refresh.where, CFG, as_of=workspace.stamp())), 4)
            self.refresh.results.put(item)
            row = self.finish()
        self.assertEqual((row["successful"], row["newly_imported"], row["gaps"]), (4, 0, []))
        self.assertEqual([x["symbol"] for x in row["receipts"]], list(names(CFG)))
        self.b.verify()

    @patch("trading_system.runtime.daily_refresh.configure_ca")
    def test_already_accepted_old_receipt_unrelated_import_or_reused_receipt_do_not_count(self, ca):
        from trading_system import market_feed

        self.refresh.clock = workspace.stamp
        start = workspace.stamp()
        with patch.object(market_feed, "_request", side_effect=self._wire):
            old = market_feed.fetch("AAA", "1d", self.refresh.where)
        self.feed.archive(self.refresh.where, CFG, as_of=workspace.stamp())
        self.feed.news([], ref="foreign", received=workspace.stamp())
        foreign = dict(status="ok", receipt_id="foreign", available_at=workspace.stamp())
        for when, response, expected in [
            (start, old, 1),
            (workspace.stamp(), old, 0),
            (workspace.stamp(), foreign, 0),
        ]:
            with patch.object(market_feed, "fetch", return_value=response):
                self.refresh.request(CFG, when)
                row = self.finish()
            self.assertEqual(row["successful"], expected)
            self.assertIn("DAILY_RECEIPT_REJECTED", row["gaps"])
        self.b.verify()

    @patch("trading_system.runtime.daily_refresh.configure_ca")
    def test_damaged_old_archive_never_taints_current_success(self, ca):
        from trading_system import market_feed

        self.refresh.clock = workspace.stamp
        bad = self.refresh.where / ("AAA-0-" + "a" * 64 + ".json")
        bad.write_bytes(b"{}")
        bad.chmod(0o600)
        with patch.object(market_feed, "_request", side_effect=self._wire):
            for i in range(2):
                self.refresh.request(CFG, workspace.stamp())
                row = self.finish()
                self.assertEqual((row["successful"], row["received"], row["gaps"]), (4, 4, []))
                self.assertEqual(row["archive_gaps"], ["AAA/DAILY_RECEIPT_REJECTED"])
        self.b.verify()

    def prepared_engine(self, clock):
        from trading_system.runtime.engine import Engine
        from math import sin, exp

        monday = "2026-12-28"
        self.b.select(AT, **CFG)
        engine = Engine(self.b, FRI, monday, clock=clock)
        sessions = [x for x in engine.calendar if x["open_at"] and x["session_date"] < FRI][-84:]
        with self.b.transaction():
            for i, day in enumerate(sessions):
                for j, symbol in enumerate(names(CFG)):
                    p = 100 + sin(i * (0.4 + j)) + j
                    close = p * exp(0.003 * sin((i + 1) * (1 + j)))
                    self.feed.put(
                        dict(
                            symbol=symbol,
                            kind="daily",
                            day=day["session_date"],
                            open=p,
                            close=close,
                            high=max(p, close) + 0.1,
                            low=min(p, close) - 0.1,
                            volume=1000 + i,
                            source="anonymous",
                            adjustment="raw",
                            available_at=day["close_at"],
                        )
                    )
        return engine

    def test_live_poll_skips_historical_detail_but_keeps_selection_and_agent_inputs(self):
        from trading_system.runtime import desk, research_market, research_visible, search_index

        now = et(FRI, "23:00")
        engine = self.prepared_engine(lambda: now)
        service.preview(engine, CFG, now.isoformat())
        self.b.once("sources", now.isoformat(), lambda: self.b.send(
            "discovery_sources", "sample", dict(weeks=CFG["weeks"], coverage={}, news=[{"ref": "lead"}])
        ))
        company = dict(symbol=CFG["symbol"], category="test", scores={"rule40": 63})
        preview = dict(companies=[company], as_of=AT, valid_until=et(FRI, "23:59").isoformat(),
                       version="tested", preview_only=True, precision_eligible=False, gaps=[])
        trial = dict(preview, companies=[dict(company, detail={"facts": ["detail"]})],
                     comparisons={CFG["symbol"]: ["peer"]})

        def show(live=False):
            return desk.display(
                self.home, {"view": ["current"]}, self.home, lambda: now, "local", live_panel=live
            )

        with (
            patch.object(desk, "_company_preview", return_value=trial),
            patch.object(search_index, "display", wraps=search_index.display) as index,
            patch.object(research_visible, "history", return_value={"changes": []}) as history,
            patch.object(research_market, "observation_inputs", wraps=research_market.observation_inputs) as observation,
        ):
            fast = show(True)
            history.assert_not_called()
            observation.assert_not_called()
            index.assert_not_called()
            self.assertEqual(fast["research"]["archive"], preview)
            self.assertNotIn("news", fast["owner_flow"])
            self.assertNotIn("news", fast["research"])
            full = show()
            index.assert_called_once()
            self.assertEqual(full["research"]["archive"], trial)
            self.assertEqual(trial["companies"][0]["detail"]["facts"], ["detail"])
            full["research"]["archive"] = preview
            self.assertEqual(history.call_count, 2)
            observation.assert_called_once()
            self.assertEqual(full["owner_flow"].pop("news"), [{"ref": "lead"}])
            self.assertEqual(fast.pop("panel"), "live")
            for key in ("briefs", "notes", "web_index"):
                full.pop(key)
            for key in ("history", "old_changes", "comparisons", "observation_inputs", "news", "quality"):
                full["research"].pop(key)
            self.assertEqual(fast, full)

    def test_day_hold_removes_prepared_and_trial_from_both_views(self):
        from trading_system.runtime import guard, desk

        now = et(FRI, "23:59")
        e = self.prepared_engine(lambda: now)
        task = next(t for t in e.tasks(FRI, CFG) if t.name == "prepare" and t.part == "friday")
        e.execute(task)
        service.preview(e, CFG, (now + timedelta(seconds=1)).isoformat())
        good = desk.project(self.b, at=(now + timedelta(seconds=2)).isoformat())
        self.assertTrue(good["prepared"]["evidence"]["attribution"])
        self.assertTrue(good["provisional_basis"])
        stamp = (now + timedelta(seconds=3)).isoformat()
        saved = self.b.latest

        def older(topic, at):
            value = saved(topic, at)
            if topic.startswith("tentative/"):
                value.pop("trial_baseline")
            return value

        with patch.object(self.b, "latest", older):
            old = desk.project(self.b, at=stamp)
            self.assertEqual(old["provisional"], good["provisional"])
            self.assertIsNone(old["provisional_basis"])

        def broken(topic, at):
            value = saved(topic, at)
            if topic.startswith("tentative/"):
                value["trial_baseline"] = None
            return value

        with patch.object(self.b, "latest", broken):
            for with_basis in (False, True):
                screen = desk.project(self.b, at=stamp, with_basis=with_basis)
                self.assertIn("PRIOR_INPUTS_UNAVAILABLE", screen["provisional_holds"])
                self.assertIsNone(screen["provisional"])
                self.assertEqual(screen["prepared"]["card"], good["prepared"]["card"])
                self.assertEqual("evidence" in screen["prepared"], with_basis)
        original = self.b.read

        def missing(topic, key):
            return None if topic == "baseline" else original(topic, key)

        with patch.object(self.b, "read", missing):
            for with_basis in (False, True):
                screen = desk.project(self.b, at=stamp, with_basis=with_basis)
                self.assertIn("PRIOR_INPUTS_UNAVAILABLE", screen["prepared"]["holds"])
                self.assertIsNone(screen["prepared"]["card"])
                self.assertEqual(screen["provisional"], good["provisional"])
        self.b.once(
            "test-trip",
            stamp,
            lambda: guard.trip(self.b, stamp, "PART1", CFG["symbol"], ["T16_COVERAGE_ID"]),
        )
        for with_basis in (True, False):
            held = desk.project(self.b, at=stamp, with_basis=with_basis)
            self.assertIn("HOLD_PART1", held["prepared"]["holds"])
            self.assertIsNone(held["prepared"]["card"])
            self.assertIsNone(held["provisional"])
            self.assertIsNone(held["provisional_basis"])
        self.assertTrue(self.b.latest("checkpoint", stamp)["eligible"])

    def test_prepared_v1_and_v2_are_visible_before_activation_including_midnight(self):
        from trading_system.runtime.desk import project
        from math import sin

        monday = "2026-12-28"
        now = et(FRI, "23:59")
        engine = self.prepared_engine(lambda: now)
        for day, rev in ((FRI, "friday"), ("2026-12-27", "v1"), (monday, "v2")):
            task = next(x for x in engine.tasks(day, CFG) if x.name == "prepare" and x.part == rev)
            # Live jobs start after their scheduled cutoff. Do not borrow a later
            # preview or filter the original research by the theoretical instant.
            now = task.when + timedelta(milliseconds=377)
            engine.execute(task)
            projected = project(self.b, at=now.isoformat())
            self.assertFalse(projected["activated"])
            self.assertIsNone(projected["card"])
            self.assertEqual(projected["prepared"]["target"], monday)
            self.assertEqual(projected["prepared"]["revision"], rev)
            self.assertTrue(projected["prepared"]["card"], projected["prepared"])
            self.assertGreater(projected["prepared"]["card"]["sigma_day"], 0)
            prepared = projected["prepared"]
            evidence = prepared["evidence"]
            prior = prepared["card"]
            self.assertEqual(evidence["card_version"], prior["version"])
            self.assertEqual(evidence["basis"]["company"]["version"], prior["research_version"])
            self.assertEqual(evidence["attribution"]["terms"]["id"]["final"], prior["mu_id"])
            self.assertEqual(evidence["attribution"]["cutoff"], task.when.isoformat())
            self.assertEqual(evidence["received_at"], now.astimezone(timezone.utc).isoformat())
            if rev == "friday":
                service.preview(engine, CFG, (now + timedelta(minutes=3)).isoformat())
                fresh = project(self.b, at=(now + timedelta(minutes=4)).isoformat())
                self.assertEqual(fresh["prepared"], prepared)
                self.assertNotEqual(fresh["research"]["version"], prior["research_version"])
                self.assertEqual(
                    fresh["provisional_basis"]["card_version"], fresh["provisional"]["version"]
                )
                self.assertEqual(
                    fresh["provisional_basis"]["basis"]["company"]["version"],
                    fresh["research"]["version"],
                )
            if rev == "v1":
                for time in ("00:00", "08:29:59"):
                    self.assertEqual(
                        project(self.b, at=et(monday, time).isoformat())["prepared"],
                        projected["prepared"],
                    )
        self.assertIsNone(project(self.b, at=et(monday, "09:30").isoformat())["prepared"])
        activate = next(x for x in engine.tasks(monday, CFG) if x.name == "activate")
        now = activate.when
        engine.execute(activate)
        current = project(self.b, at=now.isoformat())
        self.assertIsNone(current["prepared"])
        self.assertTrue(current["activated"])
        start = et(monday, "09:30")
        for i in range(2):
            end = start + timedelta(minutes=i + 1)
            for j, symbol in enumerate(names(CFG)[:3]):
                price = 75 + j + sin(i * 0.12 + j) * 0.1
                self.feed.put(
                    dict(
                        symbol=symbol,
                        kind="minute",
                        day=monday,
                        start=(end - timedelta(minutes=1)).isoformat(),
                        end=end.isoformat(),
                        source="anonymous",
                        available_at=(end + timedelta(seconds=2)).isoformat(),
                        open=price - 0.003,
                        close=price,
                        low=price - 0.005,
                        high=price + 0.007,
                        volume=103,
                        vwap=price,
                        spread_bps=1.0,
                        slippage_bps=0.5,
                    )
                )
        first = next(x for x in engine.tasks(monday, CFG) if x.name == "slot" and x.part == "0")
        now = first.when
        engine.execute(first)
        issued = self.b.read("slot", monday + "/0")
        self.assertIsNotNone(issued["prediction"]["mean_bps"])
        notice = et(monday, "09:33:03")
        # A pending selection must not change which three instruments revoke
        # the currently displayed value.
        self.b.select(
            et(monday, "09:32:58").isoformat(), **dict(CFG, symbol="EEE", market="FFF", sector="GGG")
        )
        for symbol, gap in zip(
            names(CFG)[:3], ("SYMBOL_HALTED_OR_WARMUP", "MARKET_HALT_STATUS", "SECTOR_HALT_STATUS")
        ):
            self.feed.put(
                dict(
                    symbol=symbol,
                    kind="minute",
                    day=monday,
                    source="anonymous-halt",
                    start=end.isoformat(),
                    end=et(monday, "09:33").isoformat(),
                    available_at=notice.isoformat(),
                    halt_status="halted",
                )
            )
            prior = project(self.b, at=(notice - timedelta(microseconds=1)).isoformat())["live"]
            self.assertTrue(prior["valid"])
            self.assertEqual(prior["prediction"], issued["prediction"])
            after = project(self.b, at=notice.isoformat())["live"]
            self.assertFalse(after["valid"])
            self.assertIn(gap, after["prediction"]["gaps"])
            history = project(self.b, at=notice.isoformat(), day=monday, slot=0)["live"]
            self.assertFalse(history["valid"])
            self.assertEqual(history["prediction"], issued["prediction"])
            self.assertIsNone(after["prediction"]["mean_bps"])
            self.assertEqual(self.b.read("slot", monday + "/0"), issued)
        self.b.verify()
        self.assertEqual(current["revision"], "v1")
        self.b.verify()
