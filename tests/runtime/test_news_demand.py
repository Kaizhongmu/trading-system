"""Synthetic buyer records only, independent of the runtime ledger and feeds."""
import unittest

from trading_system.runtime.news_demand import group
from trading_system.runtime.research_evidence import ref

WINDOW = dict(since="2026-12-01T00:00:00Z", at="2026-12-10T00:00:00Z")


def event(**changes):
    row = dict(event_id="P1", buyer="First City", supplier=None, topic="Acoustic panels",
               stage="order", voice="buyer", title="Our new project", url="https://example.org/p1",
               publisher="Buyer Newsroom", published_at="2026-12-05T12:00:00Z",
               observed_at="2026-12-05T13:00:00Z", fact="The city ordered panels for its hall.")
    row.update(changes)
    return dict(receipt=ref(row), **row) if "receipt" not in row else row


class NewsDemandTest(unittest.TestCase):
    def test_known_as_of_and_unknown_supplier(self):
        record = event()
        original = group([record], **WINDOW)
        directions, counts, gaps = original
        self.assertEqual(counts["unknown_supplier"], 1)
        self.assertIn("供应商未知", "".join(gaps))
        self.assertIn("单项目观察", directions[0]["confidence"])
        item, = directions[0]["evidence"]
        self.assertIsNone(item["supplier"])
        self.assertEqual(item["stage"], "已承诺采购")
        self.assertEqual(item["source_date"], "2026-12-05")
        self.assertNotIn("award_id", item)
        self.assertNotIn("naics", directions[0])
        later = event(stage="cancel", observed_at="2026-12-10T00:00:01Z")
        self.assertEqual(group([record, later], **WINDOW), original)
        result, counts, _ = group([record, later], since=WINDOW["since"], at=later["observed_at"])
        self.assertFalse(result)
        self.assertEqual(counts["cancelled"], 1)

    def test_project_progress_repost_and_distinct_buyers(self):
        rows = [event(), event(buyer="FIRST  city", url="https://example.org/reprint",
                               observed_at="2026-12-05T15:00:00Z"),
                event(stage="deployed", published_at="2026-12-06T12:00:00Z",
                      observed_at="2026-12-06T13:00:00Z", fact="The panels were installed."),
                event(event_id="P2")]
        result, counts, _ = group(rows, **WINDOW)
        self.assertEqual(counts["duplicates"], 2)
        self.assertEqual(counts["projects"], 2)
        self.assertEqual(counts["buyers"], 1)
        self.assertNotIn("跨买方", result[0]["confidence"])
        self.assertEqual(result[0]["evidence"][0]["stage_code"], "deployed")
        rows.extend([event(buyer="Second City", topic="acoustic  panels", supplier="Panel Company"),
                     event(buyer="Third City", stage="cancel", fact="The project was cancelled.")])
        result, counts, gaps = group(rows, **WINDOW)
        self.assertEqual(group(reversed(rows), **WINDOW), (result, counts, gaps))
        self.assertEqual(counts["buyers"], 2)
        self.assertIn("跨买方", result[0]["confidence"])
        self.assertEqual(len(result[0]["evidence"]), 3)
        self.assertEqual(result[0]["counterevidence"][0]["buyer"], "Third City")

    def test_unverified_or_conflicting_evidence_never_votes(self):
        rows = [event(voice="vendor"), event(voice="unknown"), event(stage="pilot"),
                event(stage="intent"), event(fact=event()["title"]), event(published_at=None),
                event(observed_at="2026-12-02T00:00:00Z"), event(url="http://example.org/p1"),
                event(publisher=""), event(receipt=""), event(topic=""), event(fact=""),
                event(supplier="Supplier A"), event(supplier="Supplier B")]
        result, counts, gaps = group(rows, **WINDOW)
        self.assertFalse(result)
        self.assertEqual(counts["invalid"], 8)
        self.assertEqual(counts["vendor"], 1)
        self.assertEqual(counts["unconfirmed"], 3)
        self.assertEqual(counts["conflicts"], 1)
        self.assertIn("未取得合格", "".join(gaps))

    def test_republished_order_keeps_first_receipt_and_cannot_reverse_delivery(self):
        order = event(content_id="original")
        repost = event(content_id="reprint", published_at="2026-12-08T12:00:00Z",
                       observed_at="2026-12-08T13:00:00Z")
        delivered = event(content_id="original", stage="deployed", fact="Panels are in use.",
                          updated_at="2026-12-07T12:00:00Z", observed_at="2026-12-09T13:00:00Z")
        rows = [repost, delivered, order]
        prior, _, _ = group(rows, since=WINDOW["since"], at=repost["observed_at"])
        self.assertEqual(prior[0]["evidence"][0]["receipt"], order["receipt"])
        current, counts, _ = group(rows, **WINDOW)
        self.assertEqual(current[0]["evidence"][0]["receipt"], delivered["receipt"])
        self.assertEqual(counts["projects"], 1)

    def test_content_revision_quarantines_changed_topic_or_withdrawn_commitment(self):
        old = event(content_id="news-1")
        for change in [dict(topic="Glass", event_id="P2"), dict(stage="intent"), dict(voice="unknown")]:
            with self.subTest(change=change):
                revised = event(content_id="news-1", updated_at="2026-12-07T12:00:00Z",
                                observed_at="2026-12-08T12:00:00Z", **change)
                earlier = dict(since=WINDOW["since"], at=revised["updated_at"])
                self.assertEqual(group([old, revised], **earlier), group([old], **earlier))
                result, counts, _ = group([revised, old], **WINDOW)
                self.assertFalse(result)
                self.assertGreater(counts["conflicts"], 0)
                self.assertEqual(counts["projects"], 0)
