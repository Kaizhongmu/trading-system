"""Use the real reviewed research helper, app scheduler and two independent read snapshots."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system.core import canonical, instant
from trading_system.runtime import agent_flow, desk
from trading_system.runtime.book import Book, selection
from trading_system.runtime.clock import et
from trading_system.runtime.engine import Engine
from test_company_handoff import day, first, from_reviewed_index, lab, old


def nodes(flow):
    return {n["id"]: n for n in flow["nodes"]}


def edges(flow):
    return {(e["from"], e["to"]): e for e in flow["edges"]}


class ProductFlow(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Path(cls.enterClassContext(TemporaryDirectory())).resolve()
        with closing(from_reviewed_index(cls.home).b) as book:
            engine = Engine(book, first, day)
            engine.run(through=et(day, "09:42:08").isoformat())
            book.select(et(day, "09:43").isoformat(), **selection("VOID", "MKT", "SECT"))
            book.select(et(day, "09:44").isoformat(), **old)
            cls.counts = book.verify()

    def view(self, clock, session=day, **args):
        return desk.display(self.home, args, None, lambda: et(session, clock), "fixture")

    def project(self, view):
        with closing(Book(self.home / "fixture", "fixture", readonly=True)) as book:
            book.conn.execute("PRAGMA query_only=ON")
            book.conn.execute("BEGIN")
            result = agent_flow.project(book, view, current="selection_revision" in view)
            self.assertEqual(book.conn.total_changes, 0)
            self.assertEqual(book.verify(), self.counts)
            return result

    def test_review_and_consumption_are_separate_receipts(self):
        empty = self.project(self.view("13:00", lab.DAY))
        self.assertEqual(nodes(empty)["agent3"]["state"], "waiting")
        self.assertFalse(empty["events"])
        queued = self.project(self.view("13:11", lab.DAY))
        self.assertEqual(nodes(queued)["check"]["state"], "review")
        self.assertEqual(edges(queued)["check", "part1"]["state"], "missing")
        done = self.project(self.view("13:17", lab.DAY))
        self.assertEqual(edges(done)["agent3", "check"]["state"], "delivered")
        self.assertEqual(edges(done)["check", "part1"]["state"], "missing")
        view = self.view("09:32:08")
        flow = self.project(view)
        self.assertEqual(nodes(done)["check"]["output"], view["research"]["events"][0]["assessment_ref"])
        self.assertEqual(
            edges(flow)["check", "part1"]["version"], view["card"]["events"]["impacts"][0]["version"]
        )
        self.assertEqual(edges(flow)["part1", "part2"]["version"], view["card"]["version"])
        self.assertEqual(nodes(flow)["part2"]["output"], view["live"]["prediction"]["digest"])
        self.assertEqual(nodes(flow)["evaluation"]["state"], "waiting")
        self.assertFalse(
            any(n["started_at"] or n["ended_at"] or n["state"] == "running" for n in flow["nodes"])
        )
        self.assertEqual(flow, self.project(self.view("09:32:08")))
        self.assertIn("Agent 3", flow["hint"])
        self.assertLessEqual(len(flow["events"]), 5)

    def test_label_is_bound_to_the_earlier_forecast_and_the_selected_cursor(self):
        page = self.view("09:38:08")
        flow = self.project(page)
        old_page = self.view("09:42:08", day, day=[day], slot=["0"])
        old_flow = self.project(old_page)
        self.assertNotIn("selection_revision", old_page)
        self.assertFalse(old_page["agent_flow"]["current"])
        self.assertEqual(old_page["edit_revision"], page["selection_revision"])
        self.assertFalse(old_flow["current"])
        self.assertEqual(nodes(old_flow)["evaluation"]["state"], "waiting")
        self.assertEqual(nodes(flow)["evaluation"]["input"], nodes(old_flow)["part2"]["output"])
        self.assertNotEqual(nodes(flow)["evaluation"]["input"], nodes(flow)["part2"]["output"])
        self.assertTrue(all(instant(e["at"]) <= instant(old_flow["as_of"]) for e in old_flow["events"]))
        self.assertEqual(nodes(flow)["evaluation"]["at"], page["as_of"])
        event = next(e for e in flow["events"] if e["node"] == "evaluation")
        self.assertIn("09:32–09:38", event["text"])
        self.assertEqual(nodes(self.project(self.view("09:34:01")))["part2"]["state"], "waiting")

    def test_held_switch_return_and_no_private_payload(self):
        held = self.project(self.view("09:42:08"))
        self.assertEqual(nodes(held)["part2"]["state"], "blocked")
        self.assertEqual(edges(held)["market", "part2"]["state"], "missing")
        b = self.project(self.view("09:43"))
        self.assertEqual(b["symbol"], "VOID")
        self.assertEqual(nodes(b)["part2"]["state"], "waiting")
        self.assertEqual([(e["node"], e["scope"]) for e in b["events"]], [("controller", "全局")])
        returned = self.project(self.view("09:44"))
        self.assertNotEqual(held["selection_revision"], returned["selection_revision"])
        self.assertEqual(nodes(returned)["part2"]["state"], "blocked")
        view = self.view("09:32:08")
        for row in view["briefs"]["rows"]:
            row.update(note="/private/secret", support=[dict(body="paid text")])
        raw = canonical(self.project(view)).decode()
        for marker in (
            "private",
            "paid text",
            "example.org",
            "fixture-web",
            "independent_qa",
            "110.03",
        ):
            self.assertNotIn(marker, raw)
        self.assertEqual(
            nodes(self.project(self.view("11:11", "2026-12-26")))["part2"]["state"], "closed"
        )

    def test_wrong_review_cannot_prove_an_event_crossing(self):
        view = self.view("09:32:08")
        event = next(item for item in view["briefs"]["rows"] if item["kind"] == "event")
        event["packet"] = "a" * 64
        flow = self.project(view)
        self.assertEqual(nodes(flow)["check"]["state"], "blocked")
        self.assertEqual(edges(flow)["check", "part1"]["state"], "missing")
        view["mode"] = "replay"
        self.assertFalse(self.project(view)["events"])

    def test_replay_identity_and_empty_journal(self):
        with TemporaryDirectory() as folder, closing(Book(Path(folder) / "replay", "replay")) as book:
            cursor = et(day, "09:31").isoformat()
            name = "private-replay"
            book.select(et(day, "00:00").isoformat(), **old)
            view = desk.project(book, at=cursor, day=day)
            view.update(run=name, study_key=desk.study_key(name))
            result = agent_flow.project(book, view, current=True)
            self.assertEqual(result["run"], view["study_key"])
            self.assertNotIn(name, canonical(result).decode())
            self.assertFalse(result["current"])
            self.assertEqual(result["mode"], "replay")
            self.assertEqual(result["events"], [])
            self.assertIsNone(result["updated_at"])
            self.assertEqual(nodes(result)["part2"]["state"], "scheduled")

    def test_real_packet_rejection_never_activates_part1_edge(self):
        from test_briefs import Packets

        packet = Packets()
        self.addCleanup(packet.doCleanups)
        packet.setUp()
        key = packet.send("agent3")
        packet.material()
        proposal = packet.row(key, "13:06")["packet"]
        packet.review(proposal, decision="rejected", complete_originals=False)
        self.assertEqual(packet.row(key, "13:12")["status"], "rejected")
        view = desk.project(packet.b, at=lab.clock("13:12"), day=lab.DAY)
        flow = agent_flow.project(packet.b, view, current=True)
        self.assertEqual(nodes(flow)["check"]["state"], "blocked")
        self.assertEqual(edges(flow)["agent3", "check"]["review"], "复核退回")
        self.assertEqual(edges(flow)["check", "part1"]["state"], "missing")

    def test_revision_race_and_future_packet(self):
        page = self.view("09:32:08")
        page["selection_revision"] = self.view("09:44")["selection_revision"]
        self.assertFalse(self.project(page)["events"])
        earlier = self.view("13:00", lab.DAY)
        earlier["briefs"] = self.view("13:17", lab.DAY)["briefs"]
        self.assertFalse(self.project(earlier)["events"])
