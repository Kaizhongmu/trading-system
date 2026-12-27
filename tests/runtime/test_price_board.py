"""Two synthetic selections, an early close, and a non-trading day. No real quote files."""
from contextlib import closing
from datetime import timedelta
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system.core import canonical, digest
from trading_system.runtime import desk, price_board
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et
from trading_system.runtime.engine import Engine
import test_application as app


def setup(home):
    book = Book(home / "fixture", "fixture")
    book.select(et(app.FIRST, "00:00").isoformat(), **app.SETTINGS)
    engine = Engine(book, app.FIRST, app.LAST)
    app.fill(engine, n=12)
    now = et(app.FIRST, "09:34:08")
    engine.run(through=now.isoformat())
    return book, now


def snapshot(home, name, now, **changes):
    folder = home / "quote-display"
    folder.mkdir(mode=0o700, exist_ok=True)
    common = dict(source="fixture", purpose="display_only", mode="fixture")
    access = dict(
        common, symbols=["AAA", "ZZZ"], delay_seconds=0, until=et(app.FIRST, "13:00").isoformat()
    )
    access["from"] = et(app.FIRST, "09:30").isoformat()
    item = dict(
        common,
        symbol=name,
        open=74.9,
        high=75.6,
        low=74.6,
        close=75.2,
        volume=49,
        start=now.replace(second=0).isoformat(),
        as_of=(now - timedelta(seconds=1)).isoformat(),
        bid=75.18,
        ask=75.23,
    )
    access.update(changes.pop("permissions", {}))
    item.update(changes)
    for filename, row in (("access", access), (name, item)):
        path = folder / (filename + ".json")
        path.write_bytes(canonical(row))
        path.chmod(0o600)
        os.utime(path, (now.timestamp(), now.timestamp()))


class Charts(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.book, self.now = setup(self.home)
        self.addCleanup(self.book.close)

    def read(self, at=None, params=None):
        return desk.display(self.home, params or {}, None, lambda: at or self.now, "fixture")

    def test_share_class_has_one_symbol_across_flow_chart_and_selection(self):
        at = self.now.isoformat()
        for code in ("ABC-D", "ABC.D"):
            self.book.select(at, **app.selection(code, "BBB", "CCC"))
            view = self.read()
            for section in ("selection", "chart", "agent_flow"):
                self.assertEqual(view[section]["symbol"], code)

    def test_display_data_never_flows_into_prediction_and_historical_reads(self):
        before = self.read()
        count = self.book.verify()
        issued = self.book.read("slot", app.FIRST + "/1")
        self.assertIsNotNone(issued["prediction"]["mean_bps"])
        forecast = digest(canonical(issued))
        snapshot(self.home, "AAA", self.now)
        current = self.read()
        view = current["chart"]
        self.assertEqual(view["preview"]["state"], "forming")
        self.assertEqual(view["preview"]["quote"]["ask"], 75.23)
        self.assertEqual(view["preview"]["bar"]["close"], 75.2)
        self.assertEqual(len(view["minute"]["bars"]), 4)
        self.assertEqual(view["minute"]["gaps"], 0)
        self.assertEqual(view["session_type"], "early_close")
        self.assertEqual(current["live"], before["live"])
        snapshot(self.home, "AAA", self.now, close=75.5)
        later = self.read()
        self.assertEqual(later["chart"]["preview"]["bar"]["close"], 75.5)
        self.assertEqual(later["live"], before["live"])
        self.assertEqual(self.book.verify(), count)
        self.assertEqual(digest(canonical(self.book.read("slot", app.FIRST + "/1"))), forecast)
        history = self.read(params=dict(day=[app.FIRST], slot=["0"]))["chart"]
        self.assertEqual((len(history["minute"]["bars"]), history["preview"]["state"]), (2, "historical"))
        self.assertEqual(history["daily"]["prices"][-1]["day"], "2026-11-25")

    def test_clock_symbol_rejections_and_no_carry_to_weekend(self):
        def state(**changes):
            snapshot(self.home, "AAA", self.now, **changes)
            return self.read()["chart"]["preview"]["state"]

        self.assertEqual(state(symbol="ZZZ"), "rejected")
        self.assertEqual(state(permissions=dict(symbols=["ZZZ"])), "permission")
        self.assertEqual(state(permissions=dict(delay_seconds=900)), "delayed")
        self.assertEqual(state(ask=68), "rejected")
        self.assertEqual(state(as_of=(self.now + timedelta(seconds=1)).isoformat()), "rejected")
        self.assertEqual(state(), "forming")
        later = self.read(self.now + timedelta(seconds=15))
        self.assertEqual(later["chart"]["preview"]["state"], "stale")
        self.assertNotIn("bar", later["chart"]["preview"])
        after = self.read(et(app.FIRST, "13:00:00"))
        self.assertEqual(after["chart"]["phase"], "after")
        off = price_board.project(
            self.book, app.SETTINGS, et("2026-11-28", "11:00").isoformat(), current=True
        )
        self.assertEqual(off["phase"], "closed")
        self.assertEqual(off["minute"]["bars"], [])
        self.assertNotIn("bar", off["preview"])

    def test_late_selection_cannot_revert_newer_choice_even_at_same_time(self):
        t = self.now.isoformat()
        original = self.read()["selection_revision"]
        other = dict(app.SETTINGS, symbol="ZZZ")
        recent = self.book.select_if_current(t, other, original)
        snapshot(self.home, "ZZZ", self.now, close=75.1)
        view = self.read()
        self.assertEqual(view["chart"]["symbol"], "ZZZ")
        self.assertEqual(view["active_settings"]["symbol"], "AAA")
        self.assertEqual(view["selection_revision"], recent)
        with self.assertRaisesRegex(ValueError, "SELECTION_CHANGED"):
            self.book.select_if_current(t, app.SETTINGS, original)
        with closing(Book(self.home / "fixture", "fixture", readonly=True)) as fresh:
            self.assertEqual(fresh.latest("selection", t), other)
            fresh.verify()
        again = self.book.select_if_current(t, app.SETTINGS, recent)
        self.assertNotEqual(again, original)
        self.assertEqual(self.read()["chart"]["symbol"], "AAA")
        with self.assertRaisesRegex(ValueError, "SELECTION_CHANGED"):
            self.book.select_if_current(t, other, original)
        self.assertEqual(self.book.selection_revision(), again)

    def test_current_projection_reuses_only_flat_inputs_and_rechecks_clock(self):
        from unittest.mock import call, patch
        from trading_system.core import decode
        from trading_system.runtime import inputs

        feed = inputs.Feed(self.book)
        at = self.now.isoformat()
        later = (self.now + timedelta(seconds=10)).isoformat()
        day = "2026-11-25"
        bar = feed.panel(app.SETTINGS, at, app.FIRST)[day]["AAA"]
        revision = dict(bar, available_at=later, volume=bar["volume"] + 1)
        feed.put(revision)
        flat = dict(kind="article", title="fixture", available_at=at)
        nested = dict(flat, versions=[{"text": "original"}])
        simple = dict(flat, domains=["test"], symbols=[])
        packet = dict(kind="news", available_at=at, fixture=True, record=flat)
        feed.put(packet)
        feed.put(dict(packet, record=nested))
        feed.put(dict(packet, record=simple))
        with closing(Book(self.home / "fixture", "fixture", readonly=True)) as book:
            book.conn.execute("BEGIN")
            with patch.object(inputs, "decode", wraps=decode) as parse:

                def panel(t):
                    prices = inputs.Feed(book).panel(app.SETTINGS, t, app.FIRST, only=["AAA"], since=day)
                    return prices[day]["AAA"]

                def news():
                    return [r for _, r in inputs.Feed(book).envelopes("news", at)]

                with inputs.desk_reads(book):
                    self.assertEqual(panel(later), revision)
                    panel(at)["volume"] = 0
                    self.assertEqual(panel(at), bar)
                    for article in news():
                        article["title"] = "changed"
                        if "versions" in article:
                            article["versions"][0]["text"] = "changed"
                        if "domains" in article:
                            article["domains"][0] = "changed"
                            article["symbols"].append("changed")
                    self.assertCountEqual(news(), [flat, nested, simple])
                    self.assertEqual(
                        parse.call_args_list.count(call(canonical(dict(packet, record=simple)))), 1
                    )
                self.assertEqual(parse.call_args_list.count(call(canonical(bar))), 1)
                self.assertEqual(parse.call_args_list.count(call(canonical(packet))), 1)
                self.assertEqual(panel(at), bar)
                self.assertEqual(parse.call_args_list.count(call(canonical(bar))), 2)

    def test_unrelated_cursors_do_not_inherit_cached_trading_spans(self):
        from unittest.mock import patch
        from trading_system.runtime import inputs, restrictions

        at = self.now.isoformat()
        later = (self.now + timedelta(seconds=5)).isoformat()
        item = dict(kind="article", title="news", available_at=at)
        inputs.Feed(self.book).put(dict(kind="news", available_at=at, fixture=True, record=item))
        with closing(Book(self.home / "fixture", "fixture", readonly=True)) as b:
            b.conn.execute("BEGIN")
            with patch.object(restrictions, "_relevant", wraps=restrictions._relevant) as scans:
                with inputs.desk_reads(b):
                    restrictions.intervals(inputs.Feed(b), "AAA", at)
                    restrictions.intervals(inputs.Feed(b), "AAA", at)
                    self.assertEqual(scans.call_count, 1)
                    restrictions.intervals(inputs.Feed(b), "AAA", later)
                    restrictions.intervals(inputs.Feed(b), "BBB", at)
                    restrictions.intervals(inputs.Feed(b), "AAA", at, ("BBB",))
                    self.assertEqual(scans.call_count, 4)
                with inputs.desk_reads(b):
                    restrictions.intervals(inputs.Feed(b), "AAA", at)
                self.assertEqual(scans.call_count, 5)
