"""Private disposable SQLite fixtures only. No user journal or running service."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_shadow_journal import DAY, STAMP, message
from trading_system import shadow_journal as j
from trading_system.core import canonical

PLAN, CODE = "a"*64, "b"*64
UTC = STAMP.replace("Z","+00:00")
PAIR = [("test", UTC)]


class TestWindow(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()/"journal"
        self.path = self.root/"journal.sqlite3"

    def window(self):
        return j.audit_window(self.root, PLAN, CODE)

    def alter(self, command, values=(), op="UPDATE"):
        # Simulate an offline replacement of historical data, restoring the exact schema.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TRIGGER block_DELETE")
            if op=="UPDATE":
                db.execute("DROP TRIGGER block_UPDATE")
            db.execute(command, values)
            if op=="UPDATE":
                db.execute(j._SCHEMA[-2])
            else:
                db.execute("UPDATE sqlite_sequence SET seq=1 WHERE name='receipts'")
            db.execute(j._SCHEMA[-1])

    def test_incremental_and_cold_results_equal(self):
        with patch.object(j,"_inspect",wraps=j._inspect) as inspect:
            with self.window():
                self.assertFalse(self.root.exists())
                book = j.Journal(self.root)
                first = book.record(*message())
                anchors = {first["digest"]:"run"}
                seen = book.verify(anchors=anchors)
                self.assertEqual(inspect.call_count,2)
                observed = j.Journal(self.root).reconcile(DAY,PAIR)
                observed["withheld"].clear()
                self.assertEqual(book.reconcile(DAY,PAIR)["withheld"],PAIR)
                self.assertEqual(book.verify(anchors=anchors),seen)
                self.assertEqual(inspect.call_count,2)
                second = book.record(*message("b",True))
                self.assertTrue(book.record(*message())["duplicate"])
                self.assertEqual(inspect.call_count,4)
                anchors[second["digest"]] = "run"
                result = book.verify(anchors=anchors)
                grid = book.reconcile(DAY,PAIR+[("other",UTC)])
                self.assertEqual(inspect.call_count,5)
                self.assertEqual(grid["missing"],[("other",UTC)])
                self.assertEqual(grid["effective_sessions"],0)
            self.assertEqual(j.Journal(self.root).verify(anchors=anchors),result)
            self.assertEqual(book.reconcile(DAY,PAIR+[("other",UTC)]),grid)
            self.assertEqual(inspect.call_count,9)

    def test_scope_separation_and_expiry(self):
        book = j.Journal(self.root)
        other = j.Journal(self.root.with_name("other"))
        for obj in (book,other):
            obj.record(*message())
        with patch.object(j,"_inspect",wraps=j._inspect) as inspect:
            with self.window():
                book.verify()
                book.verify()
                other.verify()
                other.verify()
                with ThreadPoolExecutor(1) as pool:
                    pool.submit(book.verify).result()
                self.assertEqual(inspect.call_count,4)
                with self.assertRaisesRegex(ValueError,"WINDOW_NESTED"):
                    with j.audit_window(self.root,CODE,PLAN):
                        self.fail()
            with j.audit_window(self.root,CODE,PLAN):
                book.verify()
                book.verify()
            self.assertEqual(inspect.call_count,5)
        for pin in ("bad","A"*64,False):
            with self.assertRaisesRegex(ValueError,"WINDOW_PIN"), j.audit_window(self.root,PLAN,pin):
                self.fail()

    def test_no_process_inheritance(self):
        book = j.Journal(self.root)
        book.record(*message())
        with self.window():
            expected = book.verify()
            subprocess.run([sys.executable,"-B","-c", """
from pathlib import Path
import sys
from unittest.mock import patch
from trading_system import shadow_journal as j
with patch.object(j,"_inspect",wraps=j._inspect) as inspect:
    book = j.Journal(Path(sys.argv[1]))
    book.verify()
    book.verify()
    if inspect.call_count != 2:
        raise RuntimeError("warm restart")
""",str(self.root)], check=True)
            with patch.object(j.os,"getpid",return_value=os.getpid()+1), \
                 patch.object(j,"_inspect",wraps=j._inspect) as inspect:
                self.assertEqual(book.verify(),expected)
                self.assertEqual(inspect.call_count,1)

    def test_anchor_and_poison_after_error(self):
        book = j.Journal(self.root)
        item = book.record(*message())
        with self.window():
            book.verify()
            with self.assertRaisesRegex(ValueError,"ANCHOR_RUN_MISMATCH"):
                book.verify(anchors={item["digest"]:"other"})
            with self.assertRaisesRegex(ValueError,"WINDOW_FAILED"):
                book.verify()
        self.assertEqual(book.verify()["head"],item["digest"])

    def test_valid_rewrite_still_denied(self):
        book = j.Journal(self.root)
        book.record(*message("a",True))
        with self.window():
            book.verify()
            env,payload = message("a",True)
            body = canonical(dict(envelope=dict(env,run_id="changed"),payload=payload))
            head = j._hash(1,j._GENESIS,body)
            self.alter("UPDATE receipts SET body=?,hash=? WHERE seq=1",(body,head))
            with self.assertRaisesRegex(ValueError,"WINDOW_ROLLBACK|WINDOW_REWRITE"):
                book.verify()
        # A cold audit must still require the caller's external anchors.
        self.assertEqual(book.verify()["head"],head)

    def test_matching_chain_token_does_not_replace_byte_comparison(self):
        # Force a token match in this isolated fixture. Even equivalent JSON is not the same BLOB.
        book = j.Journal(self.root)
        e,p = message()
        head = book.record(e,p)["digest"]
        with self.window():
            book.verify()
            raw = b" " + canonical(dict(envelope=e,payload=p))
            self.alter("UPDATE receipts SET body=? WHERE seq=1",(raw,))
            with patch.object(j,"_hash",return_value=head), self.assertRaisesRegex(ValueError,"WINDOW_REWRITE"):
                book.verify()

    def test_index_still_checked(self):
        book = j.Journal(self.root)
        book.record(*message())
        with self.window():
            book.verify()
            self.alter("UPDATE receipts SET slot=NULL WHERE seq=1")
            with self.assertRaisesRegex(ValueError,"JOURNAL_INDEX"):
                book.reconcile(DAY,PAIR)

    def test_truncate_uncached_and_repair_counter(self):
        book = j.Journal(self.root)
        book.record(*message())
        book.record(*message("b",True))
        with patch.object(j,"_WINDOW_ROWS",1), self.window():
            with patch.object(j,"_inspect",wraps=j._inspect) as inspect:
                book.verify()
                book.verify()
                self.assertEqual(inspect.call_count,3)
            self.alter("DELETE FROM receipts WHERE seq=2",op="DELETE")
            with self.assertRaisesRegex(ValueError,"WINDOW_ROLLBACK"):
                book.record(*message("c",True))

    def test_byte_limit_and_validation(self):
        book = j.Journal(self.root)
        book.record(*message())
        with patch.object(j,"_WINDOW_BYTES",1), self.window(), patch.object(j,"_inspect",wraps=j._inspect) as inspect:
            book.verify()
            book.verify()
            self.assertEqual(inspect.call_count,2)
            with self.assertRaisesRegex(ValueError,"MESSAGE_CONFLICT"):
                env,payload = message()
                book.record(dict(env,run_id="changed"),payload)
            with self.assertRaisesRegex(ValueError,"WINDOW_FAILED"):
                book.verify()

    def test_swap_database_even_for_fresh_instance(self):
        book = j.Journal(self.root)
        book.record(*message())
        with self.window():
            book.verify()
            copy = self.root.with_name("copy")
            shutil.copy2(self.path,copy)
            os.replace(copy,self.path)
            with self.assertRaisesRegex(ValueError,"WINDOW_CHANGED"):
                j.Journal(self.root)

    def test_path_substitution_invalidates_reuse(self):
        book = j.Journal(self.root)
        book.record(*message())
        with self.window():
            book.verify()
            prior = self.root.with_name("renamed")
            self.root.rename(prior)
            self.root.symlink_to(prior)
            with self.assertRaisesRegex(ValueError,"JOURNAL_DIRECTORY_CHANGED"):
                j.Journal(self.root)
            self.root.unlink()
            prior.rename(self.root)
            with self.assertRaisesRegex(ValueError,"WINDOW_FAILED"):
                book.verify()

    def test_directory_loss_prevents_reinitialization(self):
        book = j.Journal(self.root)
        book.record(*message())
        with self.window():
            book.verify()
            self.root.rename(self.root.with_name("prior"))
            with self.assertRaisesRegex(ValueError,"WINDOW_MISSING"):
                j.Journal(self.root)
            self.assertFalse(self.root.exists())
