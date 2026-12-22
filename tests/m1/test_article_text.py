"""Registration field controls only. No articles, payloads or review signatures."""
from copy import deepcopy
import unittest

from trading_system.intake import check_original, usable_claims


class ArticleText(unittest.TestCase):
    def setUp(self):
        t = "2000-01-01T12:00:00Z"
        self.row = dict(article_id="k", revision=1, title="t", publisher="p", channel="c",
                        source_record_ref="s", first_seen_at=t, available_at=t, published_at=t,
                        summary=None, facts=[], attributed_opinions=[], coverage="complete",
                        domains=["d"], missing_fields=[], translated_title=None,
                        published_text=None, duplicate_of=None)
        clocks = dict.fromkeys(("as_of", "ingested_at", "generated_at", "available_at",
                               "effective_from"), t)
        self.envelope = dict(clocks, producer="skill1", message_type="news.article",
                        run_id="r", message_id="r/k@1", snapshot_hash="x", versions={"data": "k@1"},
                        payload_ref="records/k@1.json", is_shadow=False, is_backfill=False,
                        approval_ref=None, review_ref=None, valid_until=None)
        self.args = dict(expected_ref=self.envelope["payload_ref"], cutoff=t, frozen_at=t,
                         snapshot_hash="x")

    def originals(self, row):
        for route in ("qa", "skill2", "agent3"):
            status = "PARTIAL" if row["missing_fields"] else "READY"
            if route == "qa":
                status = "REVIEW_REQUIRED"
            env = dict(self.envelope, status=status, consumer=route, missing_fields=row["missing_fields"])
            yield route, env

    def test_blank_metadata_rejected_even_if_both_sides_report_the_same_gap(self):
        for blank in (" ", "\t\n", "\u3000", "\u00a0\u3000 "):
            for change in (dict(domains=[blank]), dict(domains=["d", blank]),
                           dict(translated_title=blank), dict(published_text=blank),
                           dict(duplicate_of=blank), dict(coverage="partial", missing_fields=["x", blank])):
                row = dict(self.row, **change)
                before = deepcopy(row)
                with self.subTest(change=change):
                    self.assertFalse(usable_claims(row))
                    for route, env in self.originals(row):
                        with self.subTest(route=route), self.assertRaisesRegex(ValueError, "^BLANK_CLAIM$"):
                            check_original(env, row, route=route, **self.args)
                    self.assertEqual(row, before)

    def test_nullable_and_padded_text_remain_unchanged_on_every_original_route(self):
        for row in (self.row, dict(self.row, translated_title=" t ", published_text="\u3000x\t",
                                   domains=[" a", "b "], duplicate_of=" k0 ", coverage="partial",
                                   missing_fields=[" m ", "n"])):
            before = deepcopy(row)
            self.assertTrue(usable_claims(row))
            for route, env in self.originals(row):
                with self.subTest(route=route):
                    check_original(env, row, route=route, **self.args)
            self.assertEqual(row, before)
