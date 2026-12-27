"""A fixture desk shares one in-memory sale cursor and an immutable model journal."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import canonical, digest, instant
from trading_system.runtime import day_quote, day_tape, desk
from trading_system.runtime.clock import et

from test_application import FIRST
from test_day_quote import _replace, trade
from test_price_board import setup


class DayTape(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.book, self.now = setup(self.home)
        self.addCleanup(self.book.close)
        self.tape = day_tape.Tape()

    def chart(self, *, at=None, params=None):
        view = desk.display(
            self.home, params or {}, None, lambda: at or self.now, "fixture", tape=self.tape
        )
        self.assertNotIn("error", view["chart"])
        return view["chart"]

    def test_older_and_repeated_sales_cannot_rewind_or_recount_a_candle(self):
        count = self.book.verify()
        issued = self.book.read("slot", FIRST + "/1")
        self.assertIsNotNone(issued["prediction"]["mean_bps"])
        original = digest(canonical(issued))
        first = trade(self.home, "AAA", self.now)
        a = self.chart()["today"]
        self.assertEqual((a["state"], a["price"], a["bar"]["volume"]), ("trade", 75.2, 490))
        self.assertNotIn("trade_id", a)
        self.assertNotIn("permission_ref", a)
        self.assertNotIn("last_range", a)

        later = self.now + timedelta(seconds=2)
        trade(self.home, "AAA", later, price=75.5, sequence=2, volume=510)
        b = self.chart(at=later)["today"]
        self.assertEqual((b["state"], b["price"], b["sequence"]), ("trade", 75.5, 2))
        bar = b["bar"]
        self.assertEqual((a["bar"]["day"], bar["day"], bar["forming"]), (FIRST, FIRST, True))
        self.assertEqual(
            [bar[k] for k in ("open", "high", "low", "close", "volume")], [74.9, 75.5, 74.6, 75.5, 510]
        )
        self.assertEqual(self.chart(at=later)["today"]["bar"], bar)

        resend = later + timedelta(seconds=1)
        _replace(self.home / "quote-display" / "AAA.json", first, resend)
        latest = self.chart(at=resend)["today"]
        for key in ("state", "price", "bar", "sequence", "observed", "received"):
            self.assertEqual(latest[key], b[key])
        # Same exchange time and sequence with a different price is a conflict.
        trade(
            self.home,
            "AAA",
            resend,
            price=75.6,
            sequence=2,
            volume=510,
            trade_changes=dict(exchange_at=b["observed"]),
        )
        bad = self.chart(at=resend)["today"]
        self.assertEqual(bad["state"], "conflict")
        self.assertIsNone(bad.get("price"))
        self.assertIsNone(bad.get("bar"))
        self.assertEqual(self.book.verify(), count)
        self.assertEqual(digest(canonical(self.book.read("slot", FIRST + "/1"))), original)

    def test_same_tick_cannot_outlive_a_shortened_permission(self):
        trade(self.home, "AAA", self.now)
        original = self.chart()["today"]
        limit = self.now + timedelta(seconds=3)
        self.assertGreater(instant(original["until"]), limit)
        trade(self.home, "AAA", self.now, permissions=dict(until=limit.isoformat()))
        replacement = self.chart()["today"]
        self.assertEqual(instant(replacement["until"]), limit)
        expired = self.chart(at=limit)["today"]
        self.assertEqual(expired["state"], "permission")
        self.assertIsNone(expired.get("price"))

    def test_minute_close_is_not_a_trade_and_opening_gap_is_not_filled(self):
        chart = self.chart()
        today, minutes = chart["today"], chart["minute"]
        bars = minutes["bars"]
        self.assertEqual((today["state"], today["price"]), ("minute", bars[-1]["close"]))
        self.assertEqual(len(bars), 4)
        self.assertEqual(today["bar"]["open"], bars[0]["open"])
        self.assertEqual(today["bar"]["high"], max(x["high"] for x in bars))
        self.assertEqual(today["bar"]["low"], min(x["low"] for x in bars))
        self.assertEqual(today["bar"]["volume"], sum(x["volume"] for x in bars))
        # A missing first bar cannot be hidden by an unchanged cached gap count.
        missing = day_tape.minute_quote(
            dict(minutes, bars=bars[1:]), instant(chart["opening"]), instant(chart["closing"]), self.now
        )
        self.assertIsNone(missing.get("bar"))
        self.assertTrue(missing.get("gap"))

    def test_late_minutes_and_future_receipts_are_not_live(self):
        chart = self.chart()
        minutes = chart["minute"]
        opening, closing = instant(chart["opening"]), instant(chart["closing"])
        now = instant(minutes["observed"]) + timedelta(seconds=22)
        late = dict(minutes, known=now.isoformat(), received=now.isoformat())
        self.assertEqual(day_tape.minute_quote(late, opening, closing, now)["state"], "delayed")
        with self.assertRaisesRegex(ValueError, "DAY_MINUTE_CLOCK"):
            day_tape.minute_quote(
                dict(late, received=(now + timedelta(seconds=1)).isoformat()), opening, closing, now
            )
        self.assertEqual(
            day_tape.minute_quote(late, opening, closing, now + timedelta(minutes=1))["state"], "stale"
        )

    def test_partial_extremes_size_and_non_adjacent_ids_are_constraints_not_reconstructed_bars(self):
        for events in [
            [dict(price=85.5, regular=None), {}],
            [dict(price=61, regular=None), {}],
            [dict(volume=490)],
            [dict(regular=None), dict(volume=525)],
            [{}, dict(trade_changes=dict(id="sale-1"))],
        ]:
            with self.subTest(events=events):
                self.tape = day_tape.Tape()
                trade(self.home, "AAA", self.now)
                self.assertEqual(self.chart()["today"]["state"], "trade")
                for i, kw in enumerate(events, start=1):
                    at = self.now + timedelta(seconds=i)
                    trade(self.home, "AAA", at, **dict(dict(sequence=i + 1, volume=490 + i * 20), **kw))
                    result = self.chart(at=at)["today"]
                    if i < len(events) and kw.get("regular", True) is None:
                        self.assertEqual(result["state"], "trade")
                        self.assertIsNone(result["bar"])
                self.assertEqual(result["state"], "conflict")
                self.assertNotIn("price", result)

    def test_halt_cancellation_and_permit_changes_cannot_reopen_the_previous_tick(self):
        for event in [
            dict(halted=True),
            dict(trade_changes=dict(action="cancel")),
            dict(sequence=1, permissions=dict(until=(self.now + timedelta(seconds=7)).isoformat())),
        ]:
            with self.subTest(event=event):
                self.tape = day_tape.Tape()
                previous = trade(self.home, "AAA", self.now, sequence=2)
                self.assertEqual(self.chart()["today"]["price"], 75.2)
                at = self.now + timedelta(seconds=1)
                trade(self.home, "AAA", at, **dict(dict(sequence=2), **event))
                self.assertNotIn("price", self.chart(at=at)["today"])
                at += timedelta(seconds=1)
                _replace(self.home / "quote-display" / "AAA.json", previous, at)
                self.assertNotIn("price", self.chart(at=at)["today"])
                at += timedelta(seconds=1)
                trade(self.home, "AAA", at, sequence=3, volume=510, price=75.5)
                self.assertEqual(self.chart(at=at)["today"]["price"], 75.5)

    def test_combined_snapshot_cannot_keep_a_withdrawn_minute_on_the_screen(self):
        for item, state in [
            ({}, "forming"),
            (dict(halted=True), "halted"),
            (dict(halt_status="halted"), "halted"),
            (dict(halt_status="resumed"), "halted"),
            (dict(trade_changes=dict(action="cancel")), "cancelled"),
            (dict(trade_changes=dict(eligible=False)), "source_conflict"),
        ]:
            with self.subTest(item=item):
                self.tape = day_tape.Tape()
                trade(
                    self.home,
                    "AAA",
                    self.now,
                    start=self.now.replace(second=0).isoformat(),
                    as_of=(self.now - timedelta(seconds=1)).isoformat(),
                    open=74.9,
                    high=75.6,
                    low=74.5,
                    close=75.2,
                    volume=90,
                    **item,
                )
                for stamp in (self.now, self.now + timedelta(seconds=1)):
                    chart = self.chart(at=stamp)
                    self.assertEqual(chart["preview"]["state"], state)
                    self.assertNotIn("_sale_sequence", chart["preview"])
                    self.assertEqual("bar" in chart["preview"], not item)
                    self.assertEqual("price" in chart["today"], not item)

    def test_equity_interruption_blocks_both_desk_and_delta_at_receipt(self):
        from trading_system.runtime.inputs import Feed
        from test_application import SETTINGS

        feed = Feed(self.book)
        at = self.now
        trade(self.home, "AAA", at)
        bar = feed.minutes(SETTINGS, at.isoformat(), FIRST, at.replace(second=0).isoformat())["AAA"][-1]
        later = at + timedelta(seconds=2)
        feed.put(dict(bar, halted=True, available_at=later.isoformat()))
        self.assertEqual(self.chart()["today"]["state"], "trade")
        data = desk.display(self.home, {}, None, lambda: later, "fixture", tape=self.tape)
        self.assertTrue(data["chart"]["minute"]["halted"])
        self.assertEqual(data["chart"]["today"]["state"], "halted")
        # A new service that has never seen the full page must reach the same result.
        packet = day_tape.Tape().delta(
            self.home,
            "fixture",
            later.isoformat(),
            symbol="AAA",
            day=FIRST,
            revision=data["selection_revision"],
        )
        self.assertEqual(packet["quote"]["state"], "halted")
        self.assertNotIn("price", packet["quote"])

    def test_unbound_frozen_model_or_features_withdraw_only_the_displayed_issue(self):
        from trading_system.runtime.book import Book

        original = Book.read
        view = lambda: desk.display(
            self.home, {"day": [FIRST], "slot": ["1"]}, None, lambda: self.now, "fixture"
        )
        good = view()
        self.assertEqual(good["slot_status"]["issue_ref"], good["live"]["prediction"]["digest"])
        for target in ("model", "features", "missing", "selection", "cutoff"):

            def read(b, topic, key):
                row = original(b, topic, key)
                if topic == "daily" and key == FIRST and target == "model":
                    row["checkpoint"]["model"] = "0" * 64
                if topic == "slot" and key == FIRST + "/1":
                    if target == "features":
                        row["features"]["raw"]["volume"] += 1
                    if target == "missing":
                        del row["features"]
                    if target == "selection":
                        row["selection"] = "0" * 64
                    if target == "cutoff":
                        row["input_cutoff"] = row["end"]
                return row

            with self.subTest(target=target), patch.object(Book, "read", read):
                rejected = view()
                self.assertEqual(rejected["slot_status"]["error"], "SLOT_BINDING")
                self.assertIsNone(rejected["live"]["prediction"]["mean_bps"])
                self.assertNotIn("issue_ref", rejected["slot_status"])
                self.assertFalse(rejected["chart"].get("error"))
        self.assertEqual(view()["live"]["prediction"], good["live"]["prediction"])

    def test_partial_snapshot_does_not_erase_the_last_observed_range(self):
        trade(self.home, "AAA", self.now, regular_changes=dict(high=85.5))
        self.assertEqual(self.chart()["today"]["bar"]["high"], 85.5)
        later = self.now + timedelta(seconds=2)
        trade(self.home, "AAA", later, sequence=2, regular=None)
        self.assertIsNone(self.chart(at=later)["today"]["bar"])
        later += timedelta(seconds=2)
        trade(self.home, "AAA", later, sequence=3, volume=530)
        self.assertEqual(self.chart(at=later)["today"]["state"], "conflict")

    def test_incomplete_and_interrupted_sessions_do_not_expose_a_live_range(self):
        trade(self.home, "AAA", self.now, regular=None)
        tick = self.chart()["today"]
        self.assertEqual((tick["price"], tick["gap"], tick["bar"]), (75.2, "incomplete_session", None))
        later = self.now + timedelta(seconds=15)
        stale = self.chart(at=later)["today"]
        self.assertEqual(stale["state"], "stale")
        self.assertIsNone(stale.get("price"))
        trade(self.home, "AAA", later, halted=True)
        self.assertEqual(self.chart(at=later)["today"]["state"], "halted")
        (self.home / "quote-display" / "AAA.json").unlink()
        self.assertEqual(self.chart(at=later)["today"]["state"], "offline")

    def test_historical_and_closed_cursors_never_open_a_trade_packet(self):
        trade(self.home, "AAA", self.now)
        self.assertEqual(self.chart()["today"]["state"], "trade")
        with patch.object(day_quote, "read", side_effect=AssertionError):
            history = self.chart(params=dict(day=[FIRST], slot=["0"]))
            self.assertTrue(history["historical"])
            self.assertIsNone(history.get("today"))
            close = self.chart(at=et(FIRST, "13:00"))
            self.assertEqual(close["phase"], "after")
            self.assertIsNone(close.get("today"))
            weekend = self.chart(at=et("2026-11-28", "10:00"))
            self.assertEqual(weekend["phase"], "closed")
            self.assertIsNone(weekend.get("today"))
