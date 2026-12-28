"""A daemon tick must not repeat the preview already paid for by the same daily batch."""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from trading_system import market_feed
from trading_system.core import canonical, digest
from trading_system.news_routes import WEB
from trading_system.runtime import briefs, daily_refresh, desk, research_sources, service, workspace
from trading_system.runtime.book import Book, selection
from trading_system.runtime.clock import Task, et
from trading_system.runtime.engine import Engine
from trading_system.runtime.inputs import Feed

DAY = "2026-12-28"
CFG = selection("UNIT", "MKT", "SECT")


class PreviewCoalescing(TestCase):
    def test_first_poll_detects_a_revision_during_startup_before_the_first_commit(self):
        from trading_system.runtime import research

        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        book = Book(home / "local", "local")
        self.addCleanup(book.close)
        cursor = et(DAY, "07:00")
        start = cursor.isoformat()
        first = et(DAY, "06:59:55").isoformat()
        retry = et(DAY, "07:00:05")
        ticks = [retry, et(DAY, "07:00:10")]
        book.select(start, **CFG)
        lead = research_sources._lead(
            "Fixture", "First", "https://example.invalid/report", "Breaking", first, first,
        )
        feed = Feed(book)
        feed.news([lead], ref=digest(canonical([lead])), received=first)
        analyze = research.analyze
        inserted = False

        def arriving_during_preview(**kwargs):
            nonlocal inserted
            result = analyze(**kwargs)
            if not inserted:
                updated = dict(lead, revision=2, title="Correction", available_at=start)
                feed.news([updated], ref=digest(canonical([updated])), received=start)
                inserted = True
            return result

        def server(*args, stopped, notify, **kwargs):
            def tick(_):
                nonlocal cursor
                if ticks:
                    cursor = ticks.pop(0)
                else:
                    stopped.set()

            notify.wait = tick
            return Mock()

        with (
            patch("socket.create_connection", side_effect=AssertionError("offline only")),
            patch.object(service, "server", side_effect=server),
            patch.object(service.signal, "signal"),
            patch.object(service, "now", side_effect=lambda: cursor),
            patch.object(workspace, "now", side_effect=lambda: cursor),
            patch.object(research_sources, "collect_routes", return_value={}),
            patch.object(research, "analyze", side_effect=arriving_during_preview),
        ):
            service.serve(home, 0, home / "empty", fetch=False, reader=False)
        end = cursor.isoformat()
        self.assertTrue(inserted)
        self.assertFalse(book.latest("fault", end))
        book.verify()
        self.assertEqual([key for key, _, _ in book.rows("preview", end)], [start, retry.isoformat()])
        for cutoff, version in ((start, 1), (end, 2)):
            view = desk.project(book, at=cutoff)
            self.assertEqual([n["revision"] for n in view["research"]["news"] if n["latest"]], [version])

    def test_late_earlier_sequence_and_same_clock_reviews_wake_once_when_visible(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        book = Book(Path(tmp.name).resolve() / "local", "local")
        self.addCleanup(book.close)
        courier = briefs.Courier()

        def tick(clock):
            return courier.tick(book, et(DAY, clock).isoformat())

        def review(key, clock):
            book.once(key, et(DAY, clock).isoformat(), lambda: book.send("financial_review", key, {}))

        with patch.object(briefs, "advance"):
            self.assertFalse(tick("07:09:53"))
            review("later", "07:10:13")
            self.assertFalse(tick("07:09:58"))
            review("first", "07:10:02")
            self.assertTrue(tick("07:10:03"))
            self.assertFalse(tick("07:10:08"))
            self.assertTrue(tick("07:10:13"))
            review("same", "07:10:13")
            self.assertTrue(tick("07:10:18"))
            self.assertFalse(tick("07:10:23"))

    def test_scheduled_news_and_daily_drain_share_one_preview_but_revision_gets_another(self):
        self._run_batch(same_clock=False)

    def test_a_preview_committed_just_before_a_same_clock_revision_does_not_consume_it(self):
        self._run_batch(same_clock=True)

    def _run_batch(self, *, same_clock):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        book = Book(home / "local", "local")
        self.addCleanup(book.close)
        feed = Feed(book)
        cursor = et(DAY, "07:09:58")
        startup = cursor.isoformat()
        book.select(startup, **CFG)
        due = et(DAY, "07:10")
        drained = et(DAY, "07:10:01")
        polled = et(DAY, "07:10:03")
        revised = et(DAY, "07:10:13")
        retry = et(DAY, "07:10:18")
        ticks = [due, drained, polled, et(DAY, "07:10:08"), revised, retry]
        worker = daily_refresh.DailyRefresh(home, clock=workspace.stamp, stop=Event())
        release = Event()
        self.addCleanup(release.set)
        lead = research_sources._lead(
            "Fixture", "Initial report", "https://example.invalid/report", "Breaking",
            due.isoformat(), due.isoformat(),
        )

        def routes(**kwargs):
            if cursor != due:
                return {}
            gap = research_sources.gap(WEB, "SEC", "NO_HITS", observed_at=cursor.isoformat())
            return {WEB: [gap, lead]}

        def wire(symbol):
            # Only the source bytes are synthetic. Keep the actual download worker,
            # archive validation, acquisition timestamps and the main-thread drain.
            if not release.wait(5):
                raise TimeoutError("fixture clock did not release the daily worker")
            return None, canonical(dict(
                symbol=symbol, timestamp="2026-12-24T00:00:00-05:00",
                open=99, high=101, low=98, close=100, volume=112,
                is_gap=False, gap_fill_method=0,
            ))

        def server(*args, stopped, notify, **kwargs):
            def tick(_):
                nonlocal cursor
                if not ticks:
                    stopped.set()
                    return
                cursor = ticks.pop(0)
                if cursor == drained:
                    release.set()
                    # Do not rely on thread scheduling or touch the batch's contents.
                    worker.results.put(worker.results.get(timeout=5))
                if cursor == revised:
                    if same_clock:
                        engine = Engine(book, DAY, DAY, clock=lambda: cursor)
                        self.assertTrue(service.preview(engine, CFG, cursor.isoformat()))
                    changed = dict(
                        lead, revision=2, title="Revised report", available_at=cursor.isoformat()
                    )
                    feed.news([changed], ref=digest(canonical([changed])), received=cursor.isoformat())

            notify.wait = tick
            return Mock()

        with (
            patch("socket.create_connection", side_effect=AssertionError("offline only")),
            patch.object(service, "server", side_effect=server),
            patch.object(service.signal, "signal"),
            patch.object(service, "now", side_effect=lambda: cursor),
            patch.object(workspace, "now", side_effect=lambda: cursor),
            patch.object(research_sources, "collect_routes", side_effect=routes),
            patch.object(daily_refresh, "configure_ca"),
            patch.object(daily_refresh, "complete_refresh", return_value=True),
            patch.object(daily_refresh, "DailyRefresh", return_value=worker),
            patch.object(market_feed, "datetime", wraps=datetime) as market_clock,
            patch.object(market_feed, "_request", side_effect=wire),
        ):
            market_clock.now.side_effect = lambda zone: cursor.astimezone(zone)
            service.serve(home, 0, home / "empty", fetch=True, reader=True)

        end = cursor.isoformat()
        self.assertFalse(book.latest("fault", end))
        book.verify()
        self.assertEqual([key for key, _, _ in book.rows("task", end)], [Task(due, "intake", DAY).key])
        self.assertIn("NO_HITS", book.read("intake", due.isoformat())["gaps"])
        (batch,) = [row for _, row, _ in book.rows("daily_refresh", end)]
        self.assertEqual((batch["started"], batch["finished"]), (due.isoformat(), drained.isoformat()))
        self.assertEqual((batch["received"], batch["newly_imported"], batch["gaps"]), (3, 3, []))
        self.assertEqual(feed.marker(drained.isoformat()), feed.marker(polled.isoformat()))
        self.assertEqual(feed.marker(drained.isoformat())[0], 2)
        self.assertEqual(feed.marker(revised.isoformat())[0], 3)
        self.assertEqual([r.get("revision") for r in feed.records("news", end) if r.get("article_id")], [1, 2])
        expected = [startup, drained.isoformat(), revised.isoformat()]
        if same_clock:
            expected.append(retry.isoformat())
        for topic in ("preview", "tentative/" + Engine.research_scope(CFG)):
            with self.subTest(topic=topic):
                rows = list(book.rows(topic, end))
                self.assertEqual([key for key, _, _ in rows], expected)
                self.assertEqual([row["at"] for _, row, _ in rows], expected)
                self.assertEqual(book.latest(topic, polled.isoformat())["at"], drained.isoformat())
        for cutoff, latest in ((polled, drained), (retry, retry if same_clock else revised)):
            view = desk.project(book, at=cutoff.isoformat())
            result = book.read("preview", latest.isoformat())
            tentative = book.read("tentative/" + Engine.research_scope(CFG), latest.isoformat())
            self.assertEqual(view["research"]["version"], result["version"])
            self.assertEqual(view["research"]["at"], latest.isoformat())
            self.assertEqual(view["provisional"], tentative["card"])
            self.assertEqual(
                [n["revision"] for n in view["research"]["news"] if n["latest"]],
                [1 if cutoff == polled else 2],
            )
            self.assertFalse(view["research"]["updates_pending"])
            self.assertFalse(view["day_issued"])
