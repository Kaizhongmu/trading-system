"""Real loopback service, disposable journal and isolated provider. No external traffic."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_lifecycle import Loopback, until
from test_notification_subscription import response
from trading_system.core import canonical
from trading_system.runtime import brief_material, connections, network, subscription
from trading_system.runtime.book import Book


class SourcePermissions(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.desk = Loopback(self.root)
        self.desk.now = self.desk.now.replace(hour=19, minute=59)
        self.args = dict(subscription=True, search_roles=("agent1",), originals=True, filings=True)
        self.enterContext(patch.object(subscription, "_now", side_effect=lambda: self.desk.now.isoformat()))
        self.quota = self.enterContext(patch.object(subscription, "preflight"))
        self.enterContext(patch.object(subscription, "client", return_value=("/fixture", {})))
        self.spawn = self.enterContext(patch.object(subscription.subprocess, "Popen"))
        child = self.spawn.return_value.__enter__.return_value
        child.returncode = child.poll.return_value = 0
        child.communicate.return_value = response()
        self.http = self.enterContext(patch.object(connections.sources, "_get"))
        self.originals = self.enterContext(patch.object(brief_material.NightIntake, "tick"))

    def switches(self):
        return {row["key"]: row for row in self.desk.get()["service"]["network"]}

    def tearDown(self):
        self.http.assert_not_called()
        self.originals.assert_not_called()

    def test_evening_call_with_no_chart_or_directory_and_no_second_reservation_on_restart(self):
        with self.desk.running(**self.args):
            row = self.switches()
            self.assertEqual(row["agent1"]["state"], "waiting")
            self.assertTrue(row["agent1"]["enabled"])
            self.assertTrue(all(row[key]["state"] == "off" for key in ("daily", "reader", "agent2", "agent3", "learning")))
            self.assertTrue(all(row[key]["state"] == "blocked" for key in ("topics", "originals", "filings")))
            self.quota.assert_not_called()
            self.spawn.assert_not_called()
            self.desk.jump("20:00")
            until(self.desk.log, lambda v: any(r["label"] == "Agent 1" and r["state"] == "completed"
                                                for r in v["rows"]))
            self.assertEqual(len(self.spawn.call_args_list), 1)
            self.assertIn("--web-search", self.spawn.call_args.args[0])
            self.assertIn("live", self.spawn.call_args.args[0])
        with self.desk.running(**self.args):
            self.assertEqual(self.desk.get()["selection_revision"], "empty")
            self.assertEqual(self.spawn.call_count, 1)
            self.quota.assert_called_once()
        with closing(Book(self.root / "local", "local", readonly=True)) as book:
            book.verify()
            self.assertEqual(book.latest("usage", self.desk.now.isoformat())["search_actions"], 1)
            for topic in ("selection", "direction_proposal", "direction_handoff", "company_roster"):
                self.assertIsNone(book.latest(topic, self.desk.now.isoformat()))

    def test_provider_stop_and_selective_opt_out(self):
        self.desk.now = self.desk.now.replace(hour=20)
        with self.desk.running(**dict(self.args, search_roles=("agent2", "agent3"))):
            self.assertEqual(self.switches()["agent1"]["state"], "off")
            self.quota.assert_not_called()
        self.quota.side_effect = ValueError("SUBSCRIPTION_HOLD")
        with self.desk.running(**self.args):
            state = self.switches()
            self.assertEqual(state["agent1"]["state"], "blocked")
            self.assertIn("额度", state["agent1"]["reason"])
            self.assertEqual(state["agent2"]["state"], "off")
            self.assertFalse(self.desk.get()["service"]["subscription"])
        self.spawn.assert_not_called()

    def test_only_valid_private_source_configuration_is_eligible_and_not_exposed(self):
        config = self.root / "sources.json"
        self.assertTrue(network.source_gap(self.root))
        config.write_bytes(canonical(dict(ciks=["7"], issuers=[], financials={"UNIT": "7"}, agent="missing")))
        config.chmod(0o600)
        self.assertIn("联系", network.source_gap(self.root))
        config.write_bytes(canonical(dict(ciks=["7"], issuers=[], agent="Lab team@example.invalid")))
        self.assertIsNone(network.source_gap(self.root))
        with self.desk.running(**self.args):
            state = self.switches()
            self.assertEqual(state["filings"]["state"], "waiting")
            self.assertIn("待选股", state["filings"]["reason"])
            self.assertNotIn("example.invalid", str(state))
        config.chmod(0o644)
        self.assertIn("权限", network.source_gap(self.root))
