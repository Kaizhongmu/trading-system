"""Exercise both page projections with isolated article control fields only."""
from copy import deepcopy
import unittest

from trading_system.core import instant
from trading_system.views import _ARTICLE, _article, _display_article, _evidence, _visible_groups

if __package__:
    from .test_views import _fields, _trend
else:
    from test_views import _fields, _trend


def _pages(article):
    for page in ("page_1", "page_2"):
        results = _visible_groups(page, {"articles": {"k": article}})
        yield page, results["articles"][0]


class ArticleTextView(unittest.TestCase):
    def setUp(self):
        row, self.original, self.forward, self.window = _fields()
        self.at = instant(self.window["analysis_as_of"])
        self.row = dict(dict.fromkeys(_ARTICLE.split()), **row, domains=["d"], source_url=None)

    def test_both_pages_stop_at_the_common_forwarding_check(self):
        for blank in ("\t ", "\u3000", "\u00a0\n\u3000"):
            for change in (dict(domains=[blank, "d"]), dict(domains=["d", blank]),
                           dict(translated_title=blank), dict(published_text=blank),
                           dict(duplicate_of=blank, admission="pending"),
                           dict(missing_fields=["x", blank], coverage="partial")):
                row, source = dict(self.row, **change), self.forward
                if row["missing_fields"]:
                    source = dict(source, missing_fields=row["missing_fields"], status="DEGRADED",
                                  quality_ref="q", reason_codes=["gap"])
                before = deepcopy((row, source))
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, "^VIEW_BLANK_CLAIM$"):
                    _display_article(row, source, self.at)
                self.assertEqual((row, source), before)

    def test_previously_complete_flag_cannot_bypass_recheck_for_use_or_display(self):
        ready = _display_article(self.row, self.forward, self.at)
        for change in (dict(domains=["d", "\u3000"]), dict(translated_title=" "),
                       dict(published_text="\t"), dict(duplicate_of="\u3000"),
                       dict(missing_fields=["\n"])):
            article = dict(ready, **change)
            with self.subTest(change=change):
                self.assertFalse(_evidence(article))
                with self.assertRaisesRegex(ValueError, "^VIEW_LEAD$"):
                    _article({"k@1": article}, "k@1", self.at, True)
                with self.assertRaisesRegex(ValueError, "^VIEW_LEAD$"):
                    _trend(self.window, article, self.original)
                for _, item in _pages(article):
                    self.assertEqual((item["admission"], item["claim_type"]), ("pending", "unverified"))
                    self.assertTrue(item["incomplete"])
                    self.assertFalse(item.get("summary") or item.get("facts"))
                self.assertEqual(article["admission"], "evidence")

    def test_nullable_controls_and_substantive_text_reach_the_correct_page_fields(self):
        for row in (self.row, dict(self.row, translated_title=" t ", published_text=" x\u3000",
                                   domains=["a ", " b"])):
            before = deepcopy(row)
            article = _display_article(row, self.forward, self.at)
            self.assertTrue(_evidence(article))
            self.assertIs(_article({"k@1": article}, "k@1", self.at, True), article)
            _trend(self.window, article, self.original)
            for page, item in _pages(article):
                self.assertFalse(item["incomplete"])
                for name in ("translated_title", "published_text", "domains"):
                    self.assertEqual(item[name], row[name])
                if page == "page_1":
                    self.assertEqual(item["facts"], row["facts"])
                else:
                    self.assertNotIn("facts", item)
            self.assertEqual(row, before)

    def test_nonblank_gap_labels_and_duplicate_references_still_allow_lead_display(self):
        gap = ["\u3000x "]
        degraded = dict(self.forward, status="DEGRADED", missing_fields=gap,
                        quality_ref="q", reason_codes=["gap"])
        for row, source in ((dict(self.row, coverage="partial", missing_fields=gap), degraded),
                            (dict(self.row, admission="pending", duplicate_of=" k0 "), self.forward)):
            article = _display_article(row, source, self.at)
            self.assertFalse(_evidence(article))
            for _, item in _pages(article):
                self.assertEqual(item["missing_fields"], row["missing_fields"])
                self.assertEqual(item["admission"], "pending")
                self.assertFalse(item.get("facts") or item.get("summary"))
