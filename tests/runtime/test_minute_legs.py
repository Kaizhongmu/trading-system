"""Observed closes are separate from verified legs. No live quote or service."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from test_application import FIRST, LAST, SETTINGS, fill
from trading_system.core import instant
from trading_system.runtime import desk, price_board
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et
from trading_system.runtime.engine import Engine


def stamp(time):
    return et(FIRST, time).isoformat()


class MinuteLegs(TestCase):
    def test_stopped_slot_uses_its_own_input_cutoff_and_does_not_rewrite_any_receipt(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        home = Path(folder.name).resolve()
        book = Book(home / "fixture", "fixture")
        self.addCleanup(book.close)
        book.select(stamp("00:00"), **SETTINGS)
        engine = Engine(book, FIRST, LAST)
        fill(engine, n=4)
        engine.run(through=stamp("09:34:08"))

        def page(when):
            return desk.display(home, {}, None, lambda: et(FIRST, when), "fixture")

        ok = page("09:34:08")
        self.assertEqual(ok["slot_status"]["state"], "ISSUED")
        self.assertEqual(set(ok["live"]["quality"]["feeds"]), {"symbol", "market", "sector"})
        self.assertFalse(ok["live"].get("minute_observations"))

        def add(symbol, minute, received):
            original = engine.feed.price(symbol, FIRST, stamp("09:34:08"), end=stamp("09:34"))
            end = et(FIRST, minute)
            engine.feed.put(
                dict(
                    original,
                    start=(end - timedelta(minutes=1)).isoformat(),
                    end=end.isoformat(),
                    available_at=stamp(received),
                )
            )

        add("AAA", "09:35", "09:35:02")
        add("CCC", "09:35", "09:35:02")
        add("CCC", "09:36", "09:36:02")
        engine.run(through=stamp("09:36:08"))
        # New stock close after the original decision is visible in the chart only.
        add("AAA", "09:36", "09:36:12")
        before = book.verify()
        blocked = page("09:36:15")
        live = blocked["live"]
        self.assertEqual(blocked["slot_status"]["state"], "STOPPED")
        self.assertIsNone(live["prediction"]["mean_bps"])
        self.assertEqual(set(live["quality"]["feeds"]), {"sector"})
        self.assertEqual(instant(blocked["chart"]["minute"]["observed"]), instant(stamp("09:36")))
        observed = live["minute_observations"]
        self.assertEqual(set(observed), {"market", "symbol"})
        self.assertEqual(instant(observed["market"]["end"]), instant(stamp("09:34")))
        self.assertEqual(instant(observed["symbol"]["end"]), instant(stamp("09:35")))
        slot = book.read("slot", FIRST + "/2")
        self.assertEqual(price_board.stopped_minutes(book, slot, dict(SETTINGS, market="OTHER")), {})
        self.assertEqual(price_board.stopped_minutes(book, dict(slot, input_cutoff=None), SETTINGS), {})
        self.assertEqual(before, book.verify())
