"""The shared pre-opening loop must write and display a real draft, once."""
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import TestCase
from trading_system.runtime.book import Book
from trading_system.runtime.engine import Engine
from trading_system.runtime.desk import display
from trading_system.runtime.prior_poll import PriorPoll
from trading_system.runtime.clock import et

if __package__:
    from .test_prior_producer import prepare, DAY
else:
    from test_prior_producer import prepare, DAY


class Schedule(TestCase):
    def test_arrival_restart_and_separate_activation(self):
        with TemporaryDirectory() as folder:
            home = Path(folder).resolve()
            book = Book(home / "fixture", "fixture")
            try:
                e = Engine(book, DAY, DAY)
                app = PriorPoll(home)
                settings, _, _ = prepare(home)
                book.select(et(DAY, "00:00").isoformat(), **settings)

                def page(when):
                    return display(home, {}, None, lambda: et(DAY, when), "fixture", approved=True)

                self.assertEqual(app.tick(e, et(DAY, "06:59"), settings), [])
                v = app.tick(e, et(DAY, "08:45"), settings)
                self.assertEqual(len(v), 1)
                self.assertEqual(v[0]["status"], "REVIEW_REQUIRED", v[0]["gaps"])
                self.assertFalse(v[0]["issued"])
                self.assertEqual(page("08:44:59")["prior_drafts"], [])
                self.assertEqual(page("08:45")["prior_drafts"], v)
                self.assertNotIn("daily", page("08:45")["approved"])
                self.assertIsNone(book.read("approved_day", DAY))
                self.assertEqual(app.tick(e, et(DAY, "08:47"), settings), [])
                same = book.verify()
                book.close()
                book = Book(home / "fixture", "fixture")
                e = Engine(book, DAY, DAY)
                app = PriorPoll(home)
                self.assertEqual(app.tick(e, et(DAY, "08:50"), settings), [])
                self.assertEqual(book.verify(), same)
                self.assertEqual(page("08:59:59")["prior_drafts"], v)
                self.assertEqual(page("09:00")["prior_drafts"], [])
                self.assertEqual(app.tick(e, et(DAY, "09:00"), settings), [])
                self.assertEqual(book.verify(), same)
            finally:
                book.close()
