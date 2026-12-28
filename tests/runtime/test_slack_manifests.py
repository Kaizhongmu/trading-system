"""Static manifests and a synthetic chat bridge. No real workspaces or tokens."""
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from test_company_census import dual_directory_records
from test_project_delivery import FixtureBridge
from test_research_runtime import clock
from trading_system.runtime import agent_flow, lifecycle, notification_delivery, owner_flow, project_delivery
from trading_system.runtime.book import Book
from trading_system.runtime.inputs import Feed


class Team(TestCase):
    def test_one_minimal_bot_manifest_for_every_product_role_and_no_stage_identities(self):
        folder = Path(__file__).resolve().parents[2] / "config" / "slack"
        roles = set(lifecycle.AGENTS)
        self.assertEqual(roles, set(agent_flow.ROLES))
        self.assertEqual({f.stem for f in folder.glob("*.json")}, roles)
        self.assertFalse(roles.intersection(lifecycle.STAGES))
        names, handles = set(), set()
        for role in roles:
            manifest = json.loads((folder / (role + ".json")).read_text())
            self.assertEqual(set(manifest), {"display_information", "features", "oauth_config"})
            self.assertEqual(manifest["oauth_config"], {"scopes": {"bot": ["chat:write"]}})
            self.assertEqual(set(manifest["features"]), {"bot_user"})
            bot = manifest["features"]["bot_user"]
            self.assertEqual(set(bot), {"display_name", "always_online"})
            self.assertIs(bot["always_online"], False)
            self.assertEqual(set(manifest["display_information"]), {"name", "description"})
            names.add(manifest["display_information"]["name"])
            handles.add(bot["display_name"])
        self.assertEqual(len(names), len(roles))
        self.assertEqual(len(handles), len(roles))

    def test_both_transitions_pin_the_correct_individual_sender(self):
        at = clock("23:51")
        book, bridge, session = self.setup_bridge(at)
        for role in lifecycle.AGENTS:
            with lifecycle.span(book, role, ["isolated", role]):
                pass
        for _ in range(2):
            project_delivery.drain(book, (bridge, session.instance), lambda: at, Event())
        self.assertEqual(Counter(p["role"] for _, p in bridge.calls), {r: 2 for r in lifecycle.AGENTS})
        for text, packet in bridge.calls:
            pair = bridge.approved["bots"][packet["role"]]
            self.assertEqual((packet["app"], packet["bot"]), (pair["app"], pair["bot"]))
            self.assertNotIn("isolated", text)
        book.verify()

    def setup_bridge(self, at):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        book = self.enterContext(closing(Book(root / "local", "local")))
        bridge = FixtureBridge()
        with patch.object(notification_delivery, "start", return_value=None):
            session = lifecycle.Session(book, project_bridge=bridge, clock=lambda: at)
        self.addCleanup(session.close, book, orderly=True)
        return book, bridge, session

    def test_public_handoff_and_local_census_report_share_one_committed_job(self):
        at = clock("23:51")
        book, bridge, session = self.setup_bridge(at)
        feed = Feed(book)
        with book.transaction():
            for record in dual_directory_records():
                feed.put(dict(kind="news", available_at=record["available_at"], record=record))
        owner_flow.refresh(book, at)
        owner_flow.refresh(book, at)
        project_delivery.drain(book, (bridge, session.instance), lambda: at, Event())
        report = notification_delivery.project(book, at, limit=48)
        public = "\n".join(text for text, _ in bridge.calls)
        self.assertEqual(public.count("复核通过的方向已自动交给 Agent 2。"), 1)
        self.assertEqual([p["role"] for text, p in bridge.calls if "Agent 2｜" in text], ["agent2"] * 2)
        self.assertNotRegex(public, "UNIT|OTHERA|https|可选公司|等待本人|家，资料")
        detail = next(r["project_report"] for r in report["rows"]
                      if r["label"] == "Agent 2" and r["state"] == "completed")
        self.assertIn("可选公司", detail["detail"])
        self.assertIn("等待本人确认名单", detail["detail"])
        self.assertEqual(detail["delivery"], "accepted")
        self.assertIsNone(book.latest("owner_receipt", at))
        self.assertIsNone(book.latest("company_roster", at))
        book.verify()
