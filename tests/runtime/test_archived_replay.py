"""A sealed desktop replay is fetched only on demand and never becomes writable."""
from contextlib import closing
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import canonical, digest
from trading_system.runtime import archived_replay as remote, desk, workspace
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et
from test_application import LAST, SETTINGS


class Remote(TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.addCleanup(remote.release)
        self.addCleanup(workspace._report_witness.cache_clear)
        self.at = et(LAST, "17:00")
        self.day = "2026-11-28"
        self.record = workspace.replay(
            self.home,
            "sealed",
            settings=SETTINGS,
            start=self.day,
            end=self.day,
            as_of=self.at.isoformat(),
        )
        with closing(Book(self.home / "local", "local")) as book:
            book.select(self.at.isoformat(), **SETTINGS)
            self.original = book.verify()
        self.folder = self.home / "replays" / "sealed"
        self.db = self.folder / "journal.sqlite3"
        self.backing = self.home / "source"
        self.db.rename(self.backing)
        self.script = self.home / "client.py"
        self.calls = self.home / "calls"
        self.script.write_text(
            "import os,sys\nfrom pathlib import Path\n"
            "assert sys.argv[1]=='--journal' and len(sys.argv)==3\n"
            "assert os.fstat(1).st_nlink==os.fstat(1).st_size==0\n"
            "with open('calls','a') as f:f.write(sys.argv[2]+'\\n')\n"
            "sys.stdout.buffer.write(Path('source').read_bytes())\n"
        )
        self.ref = dict(
            version="sealed-replay/1",
            size=self.backing.stat().st_size,
            journal=digest(self.backing.read_bytes()),
            plan=digest((self.folder / "plan.json").read_bytes()),
            report=digest((self.folder / "report.json").read_bytes()),
        )
        self.tag = self.folder / remote.POINTER
        self.tag.write_bytes(canonical(self.ref))
        self.enterContext(patch.object(workspace, "HOME", self.home))
        self.enterContext(patch.object(remote, "helper", return_value=self.script))

    def page(self, **query):
        return desk.display(self.home, {k: [v] for k, v in query.items()}, None, lambda: self.at, "local")

    def test_menu_defers_download_named_and_default_are_the_same_and_ephemeral(self):
        self.assertIsNone(self.page(view="current")["report"])
        self.assertTrue(self.page()["archived_default"])
        self.assertFalse(self.calls.exists())
        self.assertEqual(self.page(view="report")["report"], self.record)
        self.assertEqual(self.page(run="sealed")["report"], self.record)
        self.assertEqual(self.calls.read_text().splitlines(), [self.ref["report"]])
        with closing(Book(self.folder, "replay", readonly=True)) as reader:
            remote.release()
            self.assertIsNone(remote._active)
            self.assertEqual(reader.read("result", "final")["report"], self.ref["report"])
            self.assertTrue(reader.verify()["messages"])
        self.assertEqual(self.page(study=desk.study_key("sealed"))["report"], self.record)
        self.assertEqual(len(self.calls.read_text().splitlines()), 2)
        self.assertFalse(any(self.folder.glob("journal.sqlite3*")))
        with closing(Book(self.home / "local", "local", readonly=True)) as live:
            self.assertEqual(live.verify(), self.original)

    def test_expired_witness_requires_a_new_fetch_on_default_page_and_cli(self):
        self.assertEqual(self.page(view="report")["report"], self.record)
        remote.release()
        original = self.script.read_bytes()
        self.script.write_text("raise SystemExit(3)")
        page = self.page(view="report")
        self.assertIsNone(page["report"])
        self.assertEqual(page["report_error"], "REPORT_UNVERIFIED")
        with self.assertRaisesRegex(ValueError, "ARCHIVE_UNAVAILABLE"):
            workspace.read_report(self.home)
        with self.assertRaisesRegex(ValueError, "ARCHIVE_UNAVAILABLE"):
            self.page(run="sealed")
        self.assertEqual(self.page(view="current")["selection"], SETTINGS)
        self.script.write_bytes(original)
        self.assertEqual(workspace.read_report(self.home), self.record)
        self.assertEqual(len(self.calls.read_text().splitlines()), 2)

    def test_no_network_or_silent_creation_on_rejected_scope(self):
        with patch.object(workspace, "HOME", self.home / "unmanaged"), self.assertRaisesRegex(
            ValueError, "ARCHIVE_SCOPE"
        ):
            self.page(run="sealed")
        with self.assertRaisesRegex(ValueError, "ARCHIVE_READ_ONLY"):
            workspace.replay(self.home, "sealed", resume=True)
        with self.assertRaisesRegex(ValueError, "ARCHIVE_READ_ONLY"):
            Book(self.folder, "replay")
        self.assertFalse(self.db.exists())
        self.db.touch()
        with self.assertRaisesRegex(ValueError, "ARCHIVE_CONFLICT"):
            self.page(run="sealed")
        self.assertFalse(self.calls.exists())

    def test_wrong_report_or_db_and_provider_failure_keep_the_live_view(self):
        self.tag.write_bytes(canonical(dict(self.ref, report="0" * 64)))
        with self.assertRaisesRegex(ValueError, "ARCHIVE_REFERENCE"):
            workspace.read_report(self.home, "sealed")
        self.assertFalse(self.calls.exists())
        self.tag.write_bytes(canonical(self.ref))
        self.backing.write_bytes(b"0" * self.ref["size"])
        with self.assertRaisesRegex(ValueError, "ARCHIVE_DIGEST"):
            self.page(run="sealed")
        self.script.write_text("raise SystemExit(4)")
        expect = self.page(view="report")
        self.assertEqual(expect["report_error"], "REPORT_UNVERIFIED")
        self.assertFalse(expect["report"])
        self.assertIsNone(remote._active)
        self.assertFalse(self.db.exists())
        self.assertEqual(self.page(view="current")["selection"], SETTINGS)
