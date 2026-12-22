"""Offline route and version checks with synthetic references only."""
import unittest

from trading_system.core import canonical, digest
from trading_system.news_routes import APPLE, WEB, binding_digest, merge_routes


EARLY = "2020-02-04T01:00:00Z"
END = "2020-02-04T01:00:01Z"
LATE = "2020-02-04T01:00:01.000001Z"


def record(channel, key="a", **fields):
    item = dict(channel=channel, publisher="Reuters" if channel == APPLE else "p",
                title="t", article_id=key, revision=1, locator="r", first_seen_at=EARLY,
                body_seen_at=END, evidence_level="body", coverage="partial",
                credibility="media", dedup_key="candidate")
    if channel == WEB:
        item["source_url"] = "https://example.invalid/a"
    item.update(fields)
    return canonical(item)


def review(apple, web, links):
    bindings = tuple((digest(row), doc, version) for row, doc, version in links)
    pin = binding_digest(digest(apple), digest(web), bindings)
    return dict(cutoff=END, bindings=bindings, verified_digest=pin)


class Routes(unittest.TestCase):
    def test_revision_is_known_only_after_this_version_was_visible(self):
        for fields in (dict(updated_at=LATE), dict(updated_at=END, body_seen_at=None,
                       evidence_level="headline"), dict(updated_at="2020-02-03T23:00:00Z",
                       published_at=EARLY, time_precision="exact")):
            with self.assertRaisesRegex(ValueError, "ROUTE_UPDATE"):
                merge_routes(record(APPLE, **fields), b"", cutoff=LATE)
        for fields in (dict(first_knowable_at="2020-02-03T23:00:00Z"),
                       dict(updated_at=END, first_knowable_at=EARLY)):
            with self.assertRaisesRegex(ValueError, "ROUTE_KNOWN"):
                merge_routes(record(APPLE, **fields), b"", cutoff=LATE)
        d = record(APPLE, updated_at=END, first_knowable_at=END)
        row, = merge_routes(d, b"", cutoff=END)["routes"][APPLE]["records"]
        self.assertEqual(row["status"], "pending")
        self.assertNotIn("published_at", row["item"])

    def test_no_implied_read_or_approval(self):
        web = record(WEB, evidence_level="title_or_snippet", body_seen_at=None,
                     claim_type="fact", published_text=EARLY, time_precision="index_minute_ET")
        failed = dict(channel=APPLE, publisher="p", reason="missing", observed_at=END)
        packet = merge_routes(b"", web, cutoff=END, failures=(failed,))
        self.assertEqual(packet["summary"][APPLE]["coverage"], "gap")
        self.assertEqual(packet["routes"][APPLE]["failures"], [failed])
        self.assertEqual(packet["summary"][WEB]["bodies"], 0)
        self.assertEqual(len(packet["summary"]["apple_without_body"]), 7)
        self.assertIsNone(packet["groups"][0]["review_first"])
        self.assertEqual(packet["admitted"], 0)
        self.assertEqual(packet["routes"][WEB]["records"][0]["ref"], digest(web))

    def test_shared_headline_and_hint_do_not_join(self):
        apple, web = record(APPLE), record(WEB, pending_relation={"group_ref": "g"})
        packet = merge_routes(apple, web, cutoff=END)
        self.assertEqual(len(packet["groups"]), 2)
        self.assertEqual(len(packet["candidate_matches"]["candidate"]), 2)
        with self.assertRaisesRegex(ValueError, "ROUTE_REFERENCE"):
            merge_routes(apple, web, **review(apple, web, [(web, "d", "v")]))

    def test_reviewed_document_and_tier_order(self):
        apple = record(APPLE)
        for tier, wins in (("official", True), ("first_party_social", False),
                           ("syndication", False), ("secondary", False)):
            web = record(WEB, credibility=tier)
            opts = review(apple, web, [(apple, "d", "1"), (web, "d", "1")])
            result = merge_routes(apple, web, **opts)
            group, = result["groups"]
            self.assertEqual(group["review_first"], digest(web if wins else apple))
            self.assertEqual(len(group["refs"]), 2)
            self.assertEqual(group["admission"], "pending")
            with self.assertRaisesRegex(ValueError, "ROUTE_PIN"):
                merge_routes(apple, web + b"\n", **opts)

    def test_old_body_never_substitutes_for_new_headline(self):
        old = record(APPLE)
        new = record(APPLE, revision=2, first_seen_at=END, evidence_level="headline",
                     body_seen_at=None)
        data = b"\n".join((new, old))
        p = merge_routes(data, b"", **review(data, b"", [(old, "d", "1"), (new, "d", "2")]))
        self.assertEqual(p["summary"][APPLE]["revisions"], 1)
        self.assertTrue(all(g["review_first"] is None for g in p["groups"]))
        self.assertEqual(len(p["summary"]["apple_without_body"]), 7)
        self.assertEqual(len(p["groups"]), 2)
        for links in ([(old, "d", "1"), (new, "d", "1")],
                      [(old, "d", "1"), (new, "e", "2")]):
            with self.assertRaisesRegex(ValueError, "ROUTE_EDITION"):
                merge_routes(data, b"", **review(data, b"", links))
        with self.assertRaisesRegex(ValueError, "ROUTE_REVISION"):
            merge_routes(old + b"\n" + old, b"", cutoff=END)

    def test_immutable_paths_and_clocks(self):
        for fields in (dict(publisher="unknown"), dict(revision=True),
                       dict(available_at=EARLY), dict(first_knowable_at=LATE),
                       dict(body_seen_at=None), dict(body_seen_at=LATE),
                       dict(published_at=END, time_precision="exact"),
                       dict(published_at=EARLY, time_precision="date"),
                       dict(admission="evidence")):
            with self.assertRaises(ValueError):
                merge_routes(record(APPLE, **fields), b"", cutoff=END)
        with self.assertRaisesRegex(ValueError, "ROUTE_ID"):
            merge_routes(record(WEB, publisher="Reuters"), b"", cutoff=END)
        with self.assertRaisesRegex(ValueError, "ROUTE_FAILURE"):
            merge_routes(b"", b"", cutoff=END, failures=(
                dict(channel=WEB, publisher="p", reason="r", observed_at=LATE),))
        valid = record(APPLE, published_at=EARLY, time_precision="exact",
                       available_at=END, first_knowable_at=EARLY)
        row = merge_routes(valid, b"", cutoff=END)["routes"][APPLE]["records"][0]
        self.assertEqual(row["item"]["first_knowable_at"], EARLY)
        self.assertEqual(row["status"], "pending")
