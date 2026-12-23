"""No market access. Exercise explicit foreground reads without sleeping."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

from test_shadow_journal import message

from trading_system import desk, shadow_journal
from trading_system.core import digest


class Foreground(TestCase):
    def setUp(self):
        box = TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.root = Path(box.name).resolve()
        self.plan = self.root / "plan"
        self.pin = digest(b"plan")
        self.version = digest(b"code")
        self.day = "2026-12-24"
        self.at("09:32:03")
        self.inputs = dict(output=self.root,params={"slot_minutes":2},groups={"x":"a","y":"b"})
        self.index = 1
        for key,kw in (
                ("load_plan",dict(return_value=self.inputs)),
                ("timestamp",dict(side_effect=lambda:self.now)),
                ("code_version",dict(side_effect=lambda:self.version)),
                ("sweep",dict(side_effect=self.result))):
            mock = patch.object(desk,key,**kw)
            self.addCleanup(mock.stop)
            setattr(self,key,mock.start())

    def at(self,t):
        self.now = self.day+"T"+t+"-05:00"

    def result(self,path,pin):
        self.assertEqual((path,pin),(self.plan,self.pin))
        return self.root/"run",dict(started=self.now,sealed=self.now,session=self.day,
                    journal=dict(expected_count=2*self.index,unexpected=[],effective_sessions=0),
                    versions=dict(data=self.pin,code=self.version))

    def window(self):
        return desk.foreground_slots(self.plan,self.pin)

    def test_only_observe_validates_in_the_same_window(self):
        from trading_system import core
        seen = []
        def run(path,pin):
            bank = core._ACTIVE.get()[1]
            self.assertEqual(bank,{})
            seen.append(bank)
            return self.result(path,pin)
        self.sweep.side_effect = run
        with self.window() as sample:
            self.assertIsNone(core._ACTIVE.get())
            sample()
            self.assertIsNone(core._ACTIVE.get())
            self.at("09:34:00")
            self.index = 2
            sample()
            self.assertIsNone(core._ACTIVE.get())
        self.assertIsNot(seen[0],seen[1])

    def test_cache_clears_if_observation_fails(self):
        from trading_system import core
        def fail(*args):
            self.assertIsNotNone(core._ACTIVE.get())
            raise RuntimeError("stop")
        self.sweep.side_effect = fail
        with self.window() as sample:
            with self.assertRaises(RuntimeError):
                sample()
            self.assertIsNone(core._ACTIVE.get())
            with self.assertRaisesRegex(ValueError,"WINDOW_CLOSED"):
                sample()

    def test_skip_is_not_backfilled_and_duplicate_poisoned(self):
        with self.window() as sample:
            sample()
            self.at("09:36:00")
            self.index = 3
            sample()
            with self.assertRaisesRegex(ValueError,"WINDOW_SLOT"):
                sample()
            self.at("09:38:07")
            with self.assertRaisesRegex(ValueError,"WINDOW_CLOSED"):
                sample()
        self.assertEqual(self.sweep.call_count,2)
        self.assertIsNone(shadow_journal._current())
        with self.assertRaisesRegex(ValueError,"WINDOW_CLOSED"):
            sample()

    def test_early_close_last_slot_and_next_day(self):
        self.at("12:54:00")
        self.index = 102
        with self.window() as sample:
            sample()
            self.at("12:56:00")
            with self.assertRaisesRegex(ValueError,"WINDOW_SLOT"):
                sample()
        with self.assertRaisesRegex(ValueError,"WINDOW_SESSION"), self.window():
            self.fail()
        self.day = "2026-12-25"
        self.at("09:32:00")
        with self.assertRaisesRegex(ValueError,"WINDOW_SESSION"), self.window():
            self.fail()
        self.assertEqual(self.sweep.call_count,1)

    def test_caught_window_error_rejects_same_context_reads(self):
        book = shadow_journal.Journal(self.root/"journal")
        book.record(*message())
        def read_twice(path,pin):
            self.assertEqual(book.verify(),book.verify())
            return self.result(path,pin)
        self.sweep.side_effect = read_twice
        with self.window() as sample:
            before = book.verify()
            with ThreadPoolExecutor(max_workers=1) as pool:
                with self.assertRaisesRegex(ValueError,"WINDOW_CLOSED"):
                    pool.submit(sample).result()
            self.assertEqual(book.verify(),before)
            with patch.object(shadow_journal,"_inspect",wraps=shadow_journal._inspect) as inspect:
                sample()
                self.assertEqual(inspect.call_count,1)
                self.assertEqual(book.verify(),before)
                self.assertEqual(inspect.call_count,2)
            self.at("12:56:00")
            with self.assertRaisesRegex(ValueError,"WINDOW_SLOT"):
                sample()
            with self.assertRaisesRegex(ValueError,"JOURNAL_WINDOW_FAILED"):
                book.verify()
        with patch.object(shadow_journal,"_inspect",wraps=shadow_journal._inspect) as inspect:
            self.assertEqual(book.verify(),before)
            self.assertEqual(inspect.call_count,1)

    def test_wrong_grid_even_with_same_day(self):
        self.index = 2
        with self.window() as sample, self.assertRaisesRegex(ValueError,"WINDOW_SWEEP"):
            sample()

    def test_disallow_future_and_changed_code(self):
        self.at("09:31:59")
        with self.window() as sample, self.assertRaisesRegex(ValueError,"WINDOW_SLOT"):
            sample()
        self.at("09:32:03")
        with self.window() as sample, self.assertRaisesRegex(ValueError,"WINDOW_CHANGED"):
            self.version = digest(b"unregistered")
            sample()
        with self.window() as sample, self.assertRaisesRegex(ValueError,"WINDOW_CHANGED"):
            self.at("09:32:02")
            sample()
        self.sweep.assert_not_called()

    def test_failed_load_or_sweep_invalidates(self):
        self.sweep.side_effect = ValueError("PLAN_PIN")
        with self.window() as sample:
            with self.assertRaisesRegex(ValueError,"PLAN_PIN"):
                sample()
            with self.assertRaisesRegex(ValueError,"WINDOW_CLOSED"):
                sample()
        self.sweep.assert_called_once()
