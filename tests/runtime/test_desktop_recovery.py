"""Owner-controlled desktop recovery. No accounts, downloads or live workspace."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import os
import subprocess
import sys
from trading_system.runtime import __main__ as cli
from trading_system.core import digest


class DesktopRecovery(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(os.umask, os.umask(0o077))
        self.base = Path(directory.name).resolve()
        self.repo = self.base / "application"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.tool = self.base / "application-data"
        self.tool.mkdir()
        self.home = self.base / "archive" / "desk"
        patcher = patch.multiple(cli, REPO=self.repo, HOME=self.home)
        patcher.start()
        self.addCleanup(patcher.stop)
        files = [self.tool / name for name in ("restore_workspace.py", "delivery.py", "snapshot.py")]
        for p in files:
            p.touch()
        files[0].write_text(
            "from pathlib import Path\n"
            'home=Path("../archive/desk/local")\n'
            "home.mkdir(mode=0o700,parents=True,exist_ok=True)\n"
            '(home/"journal.sqlite3").touch()\n'
        )
        sha = digest(b"".join(bytes.fromhex(digest(p.read_bytes())) for p in files))
        subprocess.run(
            ["git", "config", "--local", "trading.recoveryDigest", sha], cwd=self.repo, check=True
        )

    def test_status_and_stop_cannot_create_a_partial_workspace(self):
        for action in ("status", "stop"):
            with patch.object(sys, "argv", ["trade", action]), patch.object(cli, "show"), patch.object(
                cli, "contact", return_value=None
            ):
                cli.main()
            self.assertFalse(self.home.parent.exists())

    def test_only_managed_start_can_restore(self):
        cli._managed_workspace(self.base / "another", "start")
        self.assertFalse(self.home.exists())
        for action in ("serve", "select", "replay"):
            with self.assertRaisesRegex(ValueError, "WORKSPACE_RESTORE"):
                cli._managed_workspace(self.home, action)
        self.assertFalse(self.home.parent.exists())
        cli._managed_workspace(self.home, "start")
        self.assertTrue((self.home / "local" / "journal.sqlite3").is_file())
        (self.base / ".desk-install.json").touch()
        with self.assertRaisesRegex(ValueError, "WORKSPACE_RESTORE"):
            cli._managed_workspace(self.home, "serve")

    def test_managed_launcher_requires_local_registration(self):
        subprocess.run(
            ["git", "config", "--local", "--unset", "trading.recoveryDigest"], cwd=self.repo, check=True
        )
        with patch.dict(os.environ, TRADING_MANAGED_HOME="1"):
            for detached in (False, True):
                if detached:
                    (self.repo / ".git").rename(self.repo / "offline")
                with self.assertRaisesRegex(ValueError, "RESTORE_CONFIG"):
                    cli._managed_workspace(self.home, "start")
                cli._managed_workspace(self.base / "test", "start")
                self.assertFalse(self.home.exists())

    def test_a_changed_tool_is_not_run(self):
        (self.tool / "snapshot.py").write_text("# changed")
        with self.assertRaisesRegex(ValueError, "RESTORE_CONFIG"):
            cli._managed_workspace(self.home, "start")
        self.assertFalse(self.home.exists())
