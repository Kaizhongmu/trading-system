"""Exercise both timed price checks with no news or manual refresh."""
from datetime import datetime, timedelta
from math import exp, sin
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from unittest import TestCase
from unittest.mock import Mock, patch

from trading_system import market_feed
from trading_system.core import canonical
from trading_system.runtime import desk, service, workspace
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et, calendar
from trading_system.runtime.daily_refresh import complete_refresh
from trading_system.runtime.inputs import names
from test_refresh import CFG, FRI


def quote(symbol):
    dates = [x["session_date"] for x in calendar(FRI, FRI) if x["session_date"] < FRI and x["open_at"]][
        -84:
    ]
    j = names(CFG).index(symbol)
    lines = []
    for i, day in enumerate(dates):
        p = 100 + sin(i * (0.4 + j)) + j
        close = p * exp(0.003 * sin((i + 1) * (1 + j)))
        lines.append(
            canonical(
                dict(
                    symbol=symbol,
                    timestamp=et(day, "00:00").isoformat(),
                    open=p,
                    close=close,
                    high=max(p, close) + 0.1,
                    low=min(p, close) - 0.1,
                    volume=1000 + i,
                    is_gap=False,
                    gap_fill_method=0,
                )
            )
        )
    return b"\n".join(lines)


class ScheduledDaily(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.book = Book(self.root / "local", "local")
        self.addCleanup(self.book.close)
        self.now = et(FRI, "07:09:45")
        self.book.select(self.now.isoformat(), **CFG)
        self.calls = []
        self.payload = {name: quote(name) for name in names(CFG)}
        self.due = et(FRI, "07:10")

    def cycle(self, *, at, archive=False, missing=None, restart=False, crossing=None):
        # Replay a provider response, not new price writes. No network, news or user action.
        root = self.root
        start = self.now

        entered, release = Event(), Event()
        self.addCleanup(release.set)

        def wire(symbol):
            early = self.now < at
            self.calls.append((symbol, not early))
            if early and crossing and symbol == names(CFG)[-1]:
                entered.set()
                if not release.wait(8):
                    return "NETWORK", None
            if (early and (not crossing or crossing == "all" or crossing == symbol)) or symbol == missing:
                return "NETWORK", None
            return None, self.payload[symbol]

        def server(*args, stopped, notify, runtime, **kw):
            turns = 0

            def wait(_):
                nonlocal turns
                turns += 1
                if runtime.get("error") or turns > 120 or restart:
                    stopped.set()
                elif crossing and self.now < at:
                    if not entered.wait(8):
                        stopped.set()
                        release.set()
                        return
                    self.now = at
                elif crossing and not release.is_set():
                    self.now = at + timedelta(seconds=1)
                    release.set()
                elif runtime.get("refreshing_daily"):
                    Event().wait(0.01)
                elif self.now < at:
                    self.now = at
                    if archive:
                        folder = workspace.private(root / "行情探测")
                        for s in names(CFG):
                            market_feed.fetch(s, "1d", folder)
                elif self.now == at:
                    self.now = at + timedelta(seconds=6)
                else:
                    stopped.set()

            notify.wait = wait
            return Mock()

        gate = Lock()

        def clock():
            with gate:
                if crossing:
                    self.now += timedelta(microseconds=300)
                return self.now

        class PriceTime(datetime):
            @classmethod
            def now(cls, tz):
                return clock().astimezone(tz)

        with patch.object(service, "now", side_effect=clock), patch.object(
            workspace, "now", side_effect=clock
        ), patch.object(service.signal, "signal"), patch.object(
            service, "server", side_effect=server
        ), patch.object(
            market_feed, "_request", side_effect=wire
        ), patch.object(
            market_feed, "datetime", PriceTime
        ), patch(
            "trading_system.runtime.daily_refresh.configure_ca"
        ):
            service.serve(root, 0, root, fetch=not archive, reader=False)
        self.assertIsNone(self.book.latest("fault", self.now.isoformat()))
        self.assertGreaterEqual(self.now, at)
        before = desk.project(self.book, at=start.isoformat())
        after = desk.project(self.book, at=self.now.isoformat())
        self.book.verify()
        return before, after

    def assert_current(self, before, after):
        self.assertEqual(before["market"]["complete"], 0)
        self.assertIsNone(before["provisional"]["mu_id"])
        self.assertEqual(after["market"]["complete"], 4)
        prior = after["provisional"]
        self.assertIsNotNone(prior["mu_id"])
        self.assertGreater(prior["sigma_day"], 0)
        self.assertEqual(prior["at"], after["research"]["at"])
        self.assertEqual(after["research"]["version"], prior["research_version"])
        self.assertEqual(prior["previous_close"], after["market"]["instruments"][0]["close"])
        self.assertAlmostEqual(
            prior["implied_close"], prior["previous_close"] * exp(prior["mu_close"] / 10000)
        )
        self.assertEqual(prior["window_end"], "2026-12-24")
        self.assertEqual(prior["target"], "2026-12-28")
        self.assertGreater(prior["at"], before["provisional"]["at"])
        self.assertIsNone(after["card"])
        self.assertFalse(after["activated"])

    def test_archive_arrivals_are_enough_to_trigger_the_new_estimate(self):
        before, after = self.cycle(at=self.due, archive=True)
        self.assert_current(before, after)
        self.assertEqual(len(self.calls), 4)
        self.assertIsNone(after["daily_refresh"])
        self.assertEqual(len(after["intake"]["daily"]), 4)
        self.assertEqual(len(self.book.history("preview", self.now.isoformat(), 9)), 2)

    def test_schedule_recovers_an_initial_failure_and_restart_reuses_the_completed_batch(self):
        for at in (self.due, et(FRI, "23:50")):
            if at != self.due:
                self.now = at - timedelta(seconds=8)
            before, after = self.cycle(at=at)
            if at == self.due:
                self.assert_current(before, after)
            self.assertEqual(after["daily_refresh"]["gaps"], [])
            self.assertEqual(after["daily_refresh"]["started"], at.isoformat())
            self.assertTrue(complete_refresh(self.book, CFG, self.now.isoformat()))
            self.assertEqual(after["daily_refresh"]["received"], len(names(CFG)))
            inputs = self.book.verify()["inputs"]
            self.assertEqual(len(self.calls), 8 if at == self.due else 12)
            self.now += timedelta(seconds=4)
            self.cycle(at=self.now, restart=True)
            self.assertEqual(len(self.calls), 8 if at == self.due else 12)
            self.assertEqual(self.book.verify()["inputs"], inputs)

    def crossed(self, hour, kind, prior):
        when = et(FRI, hour)
        self.now = when - timedelta(seconds=2)
        _, after = self.cycle(at=when, crossing=kind)
        self.assertEqual(after["market"]["complete"], 4)
        self.assertIsNotNone(after["provisional"]["mu_id"])
        rows = self.book.history("daily_refresh", self.now.isoformat(), 10)
        self.assertEqual([r["received"] for r in rows], [4, prior] if prior < 4 else [4])
        self.assertEqual(len(self.calls), 8 if prior < 4 else 4)
        self.assertEqual(self.book.verify()["inputs"], 84 * (4 + prior) if prior < 4 else 336)
        intakes = [
            t for t in self.book.history("task", self.now.isoformat(), 10) if t["task"] == "intake"
        ]
        due = [t for t in intakes if t.get("status") != "MISSED"]
        self.assertEqual(len(due), 1)
        self.assertTrue(due[0]["at"].startswith(when.isoformat()[:19]))
        self.assertEqual(
            [t["planned"] for t in intakes if t.get("status") == "MISSED"],
            [self.due.isoformat()] if hour == "23:50" else [],
        )
        before = self.book.verify()
        self.now += timedelta(seconds=4)
        n = len(self.calls)
        _, again = self.cycle(at=self.now, restart=True)
        self.assertEqual(len(self.calls), n)
        self.assertEqual(self.book.verify()["inputs"], before["inputs"])
        self.assertEqual(self.book.history("daily_refresh", self.now.isoformat(), 10), rows)
        self.assertEqual(after["provisional"]["mu_id"], again["provisional"]["mu_id"])

    def test_pending_failures_cannot_swallow_a_morning_check(self):
        self.crossed("07:10", "all", 0)

    def test_partial_night_batch_preserves_good_inputs_and_runs_the_due_check(self):
        self.crossed("23:50", CFG["market"], 3)

    def test_complete_pending_batch_is_not_repeated(self):
        self.crossed("07:10", "complete", 4)

    def test_missing_market_is_a_gap_not_a_complete_batch(self):
        _, after = self.cycle(at=self.due, missing=CFG["market"])
        self.assertEqual(after["market"]["complete"], 3)
        self.assertEqual(after["daily_refresh"]["received"], 3)
        self.assertIn(CFG["market"] + "/NETWORK", after["daily_refresh"]["gaps"])
        self.assertFalse(complete_refresh(self.book, CFG, self.now.isoformat()))
        self.assertIsNone(after["provisional"]["mu_id"])
