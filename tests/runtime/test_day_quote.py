"""Synthetic, isolated last-sale packets. No model or real quote files."""
from datetime import timedelta, timezone
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import ET, canonical
from trading_system.runtime import day_quote
from trading_system.runtime.clock import et
from trading_system.runtime.market_view import _sessions


def _replace(path, record, now):
    pending = path.with_suffix(".tmp")
    pending.write_bytes(canonical(record))
    pending.chmod(0o600)
    os.utime(pending, (now.timestamp(), now.timestamp()))
    pending.replace(path)


def trade(home, name, now, *, price=75.2, sequence=1, volume=490, **changes):
    """Write a fixture-only, atomic regular-hours snapshot as a display adapter would."""
    folder = home / "quote-display"
    folder.mkdir(mode=0o700, exist_ok=True)
    session = _sessions(now.astimezone(ET).date())[-1]
    common = dict(
        source="fixture",
        purpose="display_only",
        mode="fixture",
        basis="raw",
        currency="USD",
        venue_scope="fixture",
    )
    access = dict(
        common,
        symbols=["AAA", "ZZZ"],
        trades=True,
        delay_seconds=0,
        until=session["close_at"],
        **{"from": session["open_at"]},
    )
    access.update(changes.pop("permissions", {}))
    tick = dict(
        exchange_at=(now - timedelta(seconds=1)).isoformat(),
        received_at=now.isoformat(),
        sequence=sequence,
        id=f"sale-{sequence}",
        price=price,
        size=20,
        action="trade",
        eligible=True,
    )
    tick.update(changes.pop("trade_changes", {}))
    regular = dict(
        start=session["open_at"],
        as_of=tick["exchange_at"],
        sequence=sequence,
        complete=True,
        open=74.9,
        high=max(75.3, price),
        low=min(74.6, price),
        close=price,
        volume=volume,
    )
    regular.update(changes.pop("regular_changes", {}))
    item = dict(common, symbol=name, trade=tick, regular=regular)
    item.update(changes)
    _replace(folder / "access.json", access, now)
    _replace(folder / (name + ".json"), item, now)
    return item


class DayQuote(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.book = SimpleNamespace(root=self.home / "fixture", mode="fixture")
        self.folder = self.home / "quote-display"
        self.at = et("2026-11-27", "09:34:08")
        self.open = et("2026-11-27", "09:30")
        self.close = et("2026-11-27", "13:00")

    def read(self, now=None):
        return day_quote.read(self.book, "AAA", self.open, self.close, now or self.at)

    def test_two_sales_replace_the_same_snapshot_and_receipt_is_not_retimed(self):
        first = trade(self.home, "AAA", self.at)
        a = self.read()
        self.assertEqual((a["state"], a["price"], a["bar"]["volume"]), ("trade", 75.2, 490))
        self.assertEqual(a["observed"], first["trade"]["exchange_at"])
        later = self.at + timedelta(seconds=2)
        item = trade(self.home, "AAA", later, price=75.5, sequence=2, volume=510)
        filename = self.folder / "AAA.json"
        before = filename.read_bytes()
        second = self.read(later)
        self.assertEqual(second["sequence"], 2)
        self.assertEqual(second["trade_id"], "sale-2")
        self.assertEqual(second["bar"], dict(open=74.9, high=75.5, low=74.6, close=75.5, volume=510))
        self.assertEqual(before, filename.read_bytes())
        republished = later + timedelta(seconds=4)
        _replace(filename, item, republished)
        self.assertEqual(self.read(republished), second)
        self.assertEqual(second["received"], later.isoformat())
        self.assertEqual(self.read(later + timedelta(seconds=14))["state"], "stale")

    def test_latest_sale_survives_incomplete_day_without_manufacturing_range(self):
        for part in (
            None,
            {"complete": False},
            {"open": None},
            {"volume": None},
            {"start": (self.open + timedelta(minutes=1)).isoformat()},
        ):
            with self.subTest(part=part):
                options = dict(regular=None) if part is None else dict(regular_changes=part)
                trade(self.home, "AAA", self.at, **options)
                view = self.read()
                self.assertEqual((view["state"], view["price"]), ("trade", 75.2))
                self.assertIsNone(view["bar"])
                self.assertEqual(view["gap"], "incomplete_session")

    def test_fail_closed_on_unauthorized_delayed_missing_and_conflicting_packets(self):
        self.assertIsNone(self.read())
        trade(self.home, "AAA", self.at, permissions=dict(trades=False))
        self.assertIsNone(self.read())
        for state, changes in (
            ("permission", dict(permissions=dict(symbols=["ZZZ"]))),
            ("permission", dict(permissions=dict(trades=1))),
            ("permission", dict(permissions=dict(mode="local"))),
            ("permission", dict(permissions=dict(until=self.at.isoformat()))),
            ("permission", dict(permissions=dict(basis="adjusted"))),
            ("delayed", dict(permissions=dict(delay_seconds=900))),
            ("halted", dict(halted=True)),
            ("halted", dict(halt_status="resumed")),
            ("rejected", dict(symbol="ZZZ")),
            ("rejected", dict(source="other")),
            ("rejected", dict(currency="EUR")),
            ("rejected", dict(venue_scope="other")),
            ("rejected", dict(basis="adjusted")),
            ("rejected", dict(mode="local")),
            ("rejected", dict(trade=None)),
            ("rejected", dict(trade_changes=dict(action="cancel"))),
            ("rejected", dict(trade_changes=dict(eligible=False))),
            ("rejected", dict(trade_changes=dict(eligible=1))),
            ("rejected", dict(trade_changes=dict(id=""))),
            ("rejected", dict(trade_changes=dict(sequence=True))),
            ("rejected", dict(trade_changes=dict(size=0))),
            ("rejected", dict(trade_changes=dict(price=-1))),
            ("rejected", dict(trade_changes=dict(received_at=self.open.isoformat()))),
            (
                "rejected",
                dict(trade_changes=dict(received_at=(self.at + timedelta(seconds=1)).isoformat())),
            ),
            (
                "rejected",
                dict(trade_changes=dict(exchange_at=(self.at + timedelta(seconds=1)).isoformat())),
            ),
            (
                "rejected",
                dict(trade_changes=dict(exchange_at=(self.open - timedelta(seconds=1)).isoformat())),
            ),
            ("rejected", dict(regular_changes=dict(source="other"))),
            ("rejected", dict(regular_changes=dict(close=75.0))),
            ("rejected", dict(regular_changes=dict(high=74.0))),
            ("rejected", dict(regular_changes=dict(sequence=2))),
            ("rejected", dict(regular_changes=dict(volume=10))),
            ("rejected", dict(regular_changes=dict(as_of=self.open.isoformat()))),
        ):
            with self.subTest(changes=changes):
                trade(self.home, "AAA", self.at, **changes)
                result = self.read()
                self.assertEqual(result["state"], state)
                self.assertNotIn("bar", result)
                self.assertNotIn("price", result)
        (self.folder / "AAA.json").unlink()
        self.assertEqual(self.read()["state"], "offline")

    def test_live_hours_dst_early_close_and_replay_fence(self):
        last = self.close - timedelta(seconds=2)
        trade(self.home, "AAA", last)
        self.assertEqual(self.read(last)["until"], self.close.isoformat())
        self.assertEqual(self.read(self.close)["state"], "rejected")
        self.assertEqual(self.read(et("2026-11-28", "10:00"))["state"], "rejected")
        summer = et("2026-07-06", "15:20")
        self.open, self.close = et("2026-07-06", "09:30"), et("2026-07-06", "16:00")
        trade(self.home, "AAA", summer.astimezone(timezone.utc))
        self.assertEqual(self.read(summer)["observed"], "2026-07-06T15:19:59-04:00")
        self.book.mode = "replay"
        with patch.object(day_quote.price_board, "_read", side_effect=AssertionError):
            self.assertEqual(self.read(summer)["state"], "rejected")
        # Relabelling a synthetic source as local never turns it into an actual sale.
        self.book.mode = "local"
        trade(self.home, "AAA", summer, mode="local", permissions=dict(mode="local"))
        self.assertEqual(self.read(summer)["state"], "permission")

    def test_minute_last_price_is_never_a_trade_and_revocation_takes_effect(self):
        from test_price_board import snapshot

        snapshot(self.home, "AAA", self.at)
        self.assertIsNone(self.read())
        snapshot(
            self.home,
            "AAA",
            self.at,
            permissions=dict(trades=True, basis="raw", currency="USD", venue_scope="fixture"),
            basis="raw",
            currency="USD",
            venue_scope="fixture",
        )
        self.assertEqual(self.read()["state"], "rejected")
        trade(self.home, "AAA", self.at)
        original = day_quote.price_board._read

        def revoke(path, at):
            result = original(path, at)
            if path.name == "AAA.json":
                _replace(self.folder / "access.json", dict(trades=False), at)
            return result

        with patch.object(day_quote.price_board, "_read", side_effect=revoke):
            self.assertEqual(self.read()["state"], "permission")
        trade(self.home, "AAA", self.at)
        (self.folder / "AAA.json").chmod(0o644)
        self.assertEqual(self.read()["state"], "rejected")
