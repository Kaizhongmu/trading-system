"""Startup argument plumbing only. No worker, account, network or live workspace."""
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from trading_system.runtime import __main__ as cli

ROLES = ("agent1", "agent2", "agent3", "learning")
READY = dict(automatic_daily=True, reader=True, subscription=True, public_filings=True,
             collect_originals=True, search_roles=list(ROLES))


class NetworkCLI(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.args = ["--root", str(self.home), "--archive", str(self.home / "unused")]

    def invoke(self, action, *options):
        with patch.object(sys, "argv", ["./trade", action, *self.args, *options]):
            cli.main()

    def serve(self, *opts):
        with patch.object(cli, "serve") as worker:
            self.invoke("serve", *opts)
        return worker.call_args.kwargs

    def child(self, action, *opts, ready=READY):
        replies = [None, ready] if action == "start" else [READY, {}, None, ready]
        with patch.object(cli, "contact", side_effect=replies), patch.object(cli, "show"), patch.object(
            cli.subprocess, "Popen"
        ) as launch, patch.object(cli.time, "sleep"):
            launch.return_value.poll.return_value = None
            self.invoke(action, *opts)
        cmd = launch.call_args.args[0]
        self.assertEqual(cmd[3:5], ["trading_system.runtime", "serve"])
        with patch.object(sys, "argv", cmd[3:]), patch.object(cli, "serve") as worker:
            cli.main()
        return worker.call_args.kwargs

    def test_start_restart_and_serve_defaults_do_not_enable_shadow_or_minutes(self):
        expected = dict(fetch=True, reader=True, subscription=True, search_roles=ROLES, filings=True,
                        originals=True, minutes=False, producer=False, stream=False, drafts=False,
                        features=False, approved_shadow=False)
        self.assertEqual(self.serve(), expected)
        for action in ("start", "restart"):
            self.assertEqual(self.child(action), expected)

    def test_each_opt_out_survives_child_parse_and_master_off_dominates(self):
        options = ("--no-reader", "--no-fetch-daily", "--no-public-filings", "--no-collect-originals",
                   "--no-agent1-search", "--no-agent3-search")
        direct = self.serve(*options)
        self.assertEqual(direct["search_roles"], ("agent2", "learning"))
        self.assertTrue(direct["subscription"])
        self.assertFalse(any(direct[k] for k in ("fetch", "reader", "filings", "originals")))
        self.assertEqual(self.child("restart", *options), direct)
        for flags in (("--no-subscription", "--subscription", "--agent1-search"),
                      ("--subscription", "--agent2-search", "--no-subscription"),
                      tuple("--no-" + role + "-search" for role in ROLES)):
            with self.subTest(flags=flags):
                actual = self.child("start", *flags)
                self.assertEqual(actual["search_roles"], ())
                self.assertFalse(actual["subscription"])
                self.assertEqual(self.serve(*flags), actual)
        self.assertEqual(self.serve("--subscription")["search_roles"], ROLES)
        for role in ROLES:
            self.assertEqual(self.child("start", "--no-" + role + "-search")["search_roles"],
                             tuple(name for name in ROLES if name != role))

    def test_nonservice_commands_keep_existing_offline_defaults(self):
        for action in ("replay", "resume", "report", "restore", "research", "status", "stop", "backup"):
            with patch.object(sys, "argv", ["./trade", action]):
                options = cli._options()
                self.assertFalse(options.reader or options.fetch_daily or options.subscription
                                 or options.public_filings or options.collect_originals or options.search_roles)
        with patch.object(sys, "argv", ["./trade", "replay", "--reader"]):
            self.assertTrue(cli._options().reader)

    def existing(self, ready, *flags, fail=False):
        with patch.object(cli, "contact", return_value=ready) as contact, patch.object(
            cli.subprocess, "Popen"
        ) as launch, patch.object(cli, "show") as output:
            if fail:
                with self.assertRaises(SystemExit) as error:
                    self.invoke("start", "--require-active", *flags)
                self.assertEqual(error.exception.code, 2)
            else:
                self.invoke("start", "--require-active", *flags)
        launch.assert_not_called()
        contact.assert_called_once()
        self.assertTrue(contact.call_args.kwargs["ready"])
        return output.call_args.args[0]

    def test_default_requests_do_not_block_opening_or_replace_an_older_worker(self):
        old = dict(automatic_daily=True, reader=True, subscription=False)
        report = self.existing(old, "--reader", "--fetch-daily")
        self.assertIn("subscription", report["inactive"])
        self.assertIn("agent2_search", report["inactive"])
        self.assertIn("public_filings", report["inactive"])
        self.assertEqual(report["status"], old)
        for flag in ("--agent2-search", "--subscription", "--public-filings", "--collect-originals"):
            self.existing(old, flag, fail=True)
        self.existing(dict(READY, subscription=False), "--agent1-search", fail=True)
        one = dict(READY, search_roles=["agent1"])
        self.existing(one, "--agent1-search")
        self.existing(one, "--learning-search", fail=True)

    def test_existing_worker_with_explicitly_disabled_features_reports_mismatch(self):
        for flag, key in (("--no-reader", "reader"), ("--no-fetch-daily", "automatic_daily"),
                          ("--no-agent2-search", "agent2_search"), ("--no-subscription", "subscription")):
            self.assertIn(key, self.existing(READY, flag, fail=True)["configuration_mismatch"])
        self.existing(dict(READY, search_roles=["agent1", "agent3", "learning"]), "--no-agent2-search")

    @skipUnless(shutil.which("zsh"), "desktop launchers require zsh")
    def test_desktop_forwards_only_network_flags(self):
        # Only the isolated stub can execute. Its nonzero exit prevents opening a browser.
        target = self.home / "desktop"
        target.mkdir()
        stub = self.home / "trade"
        stub.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\nexit 17\n')
        stub.chmod(0o700)
        root = Path(__file__).resolve().parents[2] / "desktop"
        for name in ("start-analysis.command", "start-minute-analysis.command", "start-approved-shadow.command"):
            path = shutil.copyfile(root / name, target / name)

            def run(*args):
                return subprocess.run([shutil.which("zsh"), "-f", str(path), *args],
                                      text=True, capture_output=True, cwd=self.home)

            defaults = run()
            self.assertEqual(defaults.returncode, 17, defaults.stderr)
            self.assertEqual(defaults.stdout.splitlines()[0], "start")
            flags = ["--no-agent1-search", "--no-collect-originals", "--no-reader"]
            passed = run(*flags)
            self.assertEqual(passed.returncode, 17, passed.stderr)
            self.assertEqual(passed.stdout.splitlines(), defaults.stdout.splitlines() + flags)
            for invalid in ("restart", "--root", "--port=4000", "--approved-shadow", "--no-reader --root"):
                refused = run(invalid)
                self.assertEqual(refused.returncode, 2)
                self.assertFalse(refused.stdout)
