"""The shared pre-opening loop must write and display a real draft, once."""
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import TestCase
from trading_system.runtime.book import Book, selection
from trading_system.core import canonical
from trading_system.shadow_exchange import private_dir, store_new
from trading_system.runtime.engine import Engine
from trading_system.runtime.desk import display
from trading_system.runtime.prior_poll import PriorPoll
from trading_system.runtime.clock import et

if __package__:
    from .test_prior_producer import prepare, DAY, _monday, producer, REVIEWER
else:
    from test_prior_producer import prepare, DAY, _monday, producer, REVIEWER


class Schedule(TestCase):
    def test_original_changed_or_authority_revoked_before_next_poll(self):
        with TemporaryDirectory() as folder:
            home = Path(folder).resolve()
            book = Book(home / "fixture", "fixture")
            try:
                original = private_dir(home / "original", create=True)
                outbox = private_dir(home / "outbox", create=True)
                versions = {}
                for k in ("v1", "v2"):
                    session, raw = _monday(k)
                    src = original / (k + ".json")
                    versions[k] = dict(
                        source=str(src),
                        input_pin=store_new(src, raw),
                        reviewer=REVIEWER,
                        outbox=str(outbox),
                    )
                day = session["session_date"]
                path = home / producer.CONFIG
                store_new(path, canonical({day: versions}))
                settings = selection("AA", "MB", "SC", ["BB", "CC"], category="g")
                book.select(et(day, "00:00").isoformat(), **settings)
                e = Engine(book, day, day)
                app = PriorPoll(home)

                def page(when):
                    return display(home, {}, None, lambda: et(day, when), "fixture")["prior_drafts"]

                app.tick(e, et(day, "08:45"), settings)
                app.tick(e, et(day, "08:46"), settings)
                a, b = page("08:46")
                self.assertTrue(a["prior"] and b["prior"])
                draft = outbox / (day + ".AA.v1.json")
                saved = draft.read_bytes()
                draft.write_bytes(saved + b" ")
                stale, usable = page("08:46:30")
                self.assertFalse(stale.get("prior"))
                self.assertEqual(usable, b)
                self.assertEqual(app.tick(e, et(day, "08:47"), settings)[0]["status"], "BLOCKED")
                draft.write_bytes(saved)
                path.write_bytes(canonical({day: {"v1": versions["v1"]}}))
                self.assertFalse(page("08:48")[1].get("prior"))
                app.tick(e, et(day, "08:49"), settings)
                self.assertEqual(PriorPoll(home).tick(e, et(day, "08:50"), settings), [])
                first, second = page("08:59:59")
                self.assertEqual(first["prior"], a["prior"])
                self.assertEqual(second["gaps"], ["PRIOR_INPUT_REVOKED"])
                self.assertFalse(second.get("prior"))
                self.assertEqual(page("09:00"), [])
                self.assertIsNone(book.read("approved_day", day))
                book.verify()
            finally:
                book.close()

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
