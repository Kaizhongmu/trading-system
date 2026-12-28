"""Synthetic evidence in an isolated local journal, without an external sender."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_company_census import census_records, dual_directory_records, replace_job
from test_research_runtime import clock, ref
from trading_system.core import instant
from trading_system.runtime import lifecycle, notification_delivery, owner_flow
from trading_system.runtime.book import Book
from trading_system.runtime.inputs import Feed


class OwnerNotices(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "local"
        self.at = clock("23:50")
        self.settings = owner_flow.discovery_settings()
        self.open_book()
        self.addCleanup(self.close_book)

    def open_book(self):
        self.book = Book(self.home, "local")
        self.session = lifecycle.Session(self.book, clock=lambda: self.at)

    def close_book(self):
        self.session.close(self.book, orderly=True)
        self.book.close()

    def ingest(self, rows):
        feed = Feed(self.book)
        with self.book.transaction():
            for row in rows:
                feed.put(dict(kind="news", available_at=row["available_at"], record=row))
        owner_flow.refresh(self.book, self.at)

    def view(self):
        return owner_flow.project(self.book, self.settings, self.at)

    def events(self):
        rows = [r for _, r, _ in self.book.rows(lifecycle.TOPIC, self.at)]
        for row in rows:
            self.assertEqual(row["kind"], "agent" if row["subject"] in lifecycle.AGENTS else "stage")
        return [(r["subject"], r["state"], r["reason"]) for r in rows]

    def decide(self, body):
        return owner_flow.decide(self.book, body, lambda: instant(self.at), self.book.selection_revision())

    def ballot(self):
        view = self.view()
        return dict(proposal=view["proposal"], directions=[t["ref"] for t in view["directions"]])

    def test_auto_handoff_then_one_company_decision_retries_and_restart(self):
        self.ingest(dual_directory_records())
        self.assertIsNone(self.book.latest("selection", self.at))
        self.assertEqual(self.view()["status"], "awaiting-company-selection")
        expected = [
            ("agent1", "started", None), ("discovery", "started", None),
            ("discovery", "completed", None), ("agent1", "completed", None),
            ("directions", "started", None), ("directions", "completed", "sent"),
            ("agent2", "started", None), ("census", "started", None),
            ("profiles", "started", None), ("profiles", "completed", None),
            ("census", "waiting", "owner"), ("agent2", "completed", None),
        ]
        self.assertEqual(self.events(), expected)
        ballot = self.ballot()
        self.close_book()
        self.open_book()
        self.at = clock("23:51")
        owner_flow.refresh(self.book, self.at)
        self.assertEqual(self.events(), expected)
        with self.assertRaisesRegex(ValueError, "OWNER_REQUEST"):
            self.decide(ballot)
        self.assertIsNone(self.book.latest("owner_receipt", self.at))
        self.assertIsNone(self.book.latest("direction_choice", self.at))
        self.assertEqual(len(list(self.book.rows("direction_handoff", self.at))), 1)
        self.assertEqual(self.events(), expected)
        self.at = clock("23:52")
        owner_flow.refresh(self.book, self.at)
        view = self.view()
        self.assertEqual(view["status"], "awaiting-company-selection")
        self.assertTrue(all(row["score_version"] for row in view["groups"][0]["companies"]))
        self.assertFalse(view["members"])
        with self.assertRaisesRegex(ValueError, "INELIGIBLE_COMPANY"):
            self.decide(dict(census=view["census"], symbols=["EXCLUDED"]))
        self.assertEqual(self.events(), expected)
        choice = dict(census=view["census"], symbols=["UNIT", "OTHERA"])
        receipt = self.decide(choice)
        self.assertEqual(receipt["effective"], "next_night")
        self.assertEqual(receipt, self.decide(dict(choice, symbols=choice["symbols"][::-1])))
        self.assertEqual(self.view()["status"], "tracking")
        expected += [("roster", "started", None), ("roster", "completed", None)]
        self.assertEqual(self.events(), expected)
        notices = notification_delivery.project(self.book, self.at)
        self.assertEqual(notices["counts"]["unavailable"], len(expected))
        self.assertEqual(notices["rows"][0]["label"], "名单确认")
        self.assertNotIn("UNIT", str(notices))
        self.book.verify()

    def test_pending_review_then_incomplete_directory(self):
        rows = census_records()
        trend = next(row for row in rows if row.get("kind") == "trend")
        proof = next(row for row in rows if row.get("source_sha256") == ref(trend))
        # The review is in the journal, but not available at the first cutoff.
        self.ingest([row for row in rows if row != proof] + [dict(proof, available_at=clock("23:51"))])
        self.assertEqual(self.view()["status"], "awaiting-evidence")
        self.assertEqual(self.events(), [])
        self.at = clock("23:51")
        owner_flow.refresh(self.book, self.at)
        self.assertEqual(self.view()["status"], "awaiting-directory")
        self.assertEqual(self.events()[-3:], [("census", "started", None), ("census", "waiting", "directory"),
                                              ("agent2", "waiting", "directory")])
        self.assertIsNone(self.book.latest("direction_handoff", clock("23:50")))
        self.assertNotIn("profiles", {stage for stage, _, _ in self.events()})

    def test_rejected_trend_cannot_start_company_work(self):
        rows = dual_directory_records()
        trend = next(row for row in rows if row.get("kind") == "trend")
        self.ingest([dict(row, decision="rejected") if row.get("source_sha256") == ref(trend) else row
                     for row in rows])
        self.assertEqual(self.view()["status"], "awaiting-evidence")
        for topic in ("direction_proposal", "direction_handoff", "company_census", "company_roster"):
            self.assertIsNone(self.book.latest(topic, self.at))
        self.assertEqual(self.events(), [])

    def test_incomplete_scores_do_not_imply_all_profiles_finished(self):
        rows = dual_directory_records()
        company = next(row for row in rows if row.get("symbol") == "UNIT")
        self.ingest(replace_job(rows, company, quarters=company["quarters"][:-1]))
        view = self.view()
        self.assertIn("UNIT", view["needed"])
        self.assertEqual(view["status"], "awaiting-company-selection")
        self.assertEqual(self.events()[-3:], [("profiles", "waiting", "profiles"),
                                              ("census", "waiting", "owner"),
                                              ("agent2", "waiting", "profiles")])

    def test_failed_census_rolls_back_direction_receipt_and_notifications(self):
        before = self.events()
        with patch("trading_system.runtime.company_census.build", side_effect=RuntimeError("unavailable")):
            with self.assertRaises(RuntimeError):
                self.ingest(dual_directory_records())
        self.assertEqual(self.events(), before)
        for topic in ("direction_choice", "direction_proposal", "direction_handoff", "company_census"):
            self.assertIsNone(self.book.latest(topic, self.at))
        self.assertEqual(self.view()["status"], "awaiting-evidence")
        owner_flow.refresh(self.book, self.at)
        self.assertEqual(self.events().count(("directions", "completed", "sent")), 1)
        self.assertEqual(self.view()["status"], "awaiting-company-selection")
