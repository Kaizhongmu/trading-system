"""Anonymous AX scalar controls. No application, article, link access or delivery."""
import unittest

from trading_system.ax_fields import AXNode, CardTable, Span
from trading_system.card_index import _CardIndex
from trading_system.core import digest


LINK = "https://apple.news/a"
OPTIONS = dict(batch_ref="batch", state_ref="s", publishers=(("甲", "p"), ("乙", "q")),
               share_actions=("share", "分享"), save_actions=("save", "保存"), links=((LINK, "r"),))
NODE = AXNode("private-marker", False, ("share", "save"), LINK, "甲", " h, 1h ")
TEXT = "🔎甲 A,B, 1h"
SPAN = Span(digest(TEXT.encode("utf-8")), (1, 2), (3, len(TEXT)))
RAW = AXNode("e", False, ("保存", "z", "分享"), LINK, description=TEXT)


class AXFields(unittest.TestCase):
    def setUp(self):
        self.table = CardTable(**OPTIONS)

    def reject(self, reason, node, span=None):
        with self.assertRaises(ValueError) as failure:
            self.table.fields(node, span)
        self.assertEqual(failure.exception.args, (reason,))

    def test_original_structured_title_and_no_version_or_unrequested_fields(self):
        expected = dict(publisher="p", title=" h, 1h ", target_ref="r")
        result = self.table.fields(NODE)
        self.assertEqual(result, expected)
        result.clear()
        self.assertEqual(self.table.fields(NODE._replace(description="other")), expected)
        self.assertNotIn("private-marker", repr(NODE))
        self.assertNotIn(SPAN.text_sha256, repr(SPAN))
        self.assertNotIn(LINK, repr(self.table))

    def test_repeat_occurrences_and_different_publisher_reach_the_conflict_index(self):
        index = _CardIndex()
        for i, label in enumerate(("甲", "甲", "乙")):
            row = self.table.fields(NODE._replace(element_ref=str(i), publisher=label))
            index.add(0, i, ("p", "q", "s"), row)
        report = index.finish(verified=frozenset(), check_time=lambda: None)
        self.assertEqual(report, dict(groups=[], conflicts=[(0, 0), (0, 1)]))

    def test_two_occurrences_cannot_be_split_by_resetting_the_table_between_them(self):
        index = _CardIndex()
        scope = ("p", "q", "s")
        index.add(0, 0, scope, self.table.fields(NODE))
        for changes in (dict(links=((LINK, "other"),)),
                        dict(batch_ref="other", publishers=(("甲", "q"),), links=())):
            with self.assertRaisesRegex(ValueError, "^AX_FIELD_TABLE$"):
                self.table.__init__(**(OPTIONS | changes))
        for slot in CardTable.__slots__:
            with self.assertRaises(AttributeError):
                setattr(self.table, slot, None)
            with self.assertRaises(AttributeError):
                delattr(self.table, slot)
        self.assertEqual(self.table.batch_ref, "batch")
        index.add(0, 1, scope, self.table.fields(NODE._replace(element_ref="second")))
        result = index.finish(verified=frozenset(), check_time=lambda: None)
        self.assertEqual(result, dict(groups=[[(0, 0), (0, 1)]], conflicts=[]))

    def test_each_capture_holds_an_independent_handle_to_the_read_only_maps(self):
        capture = self.table._snapshot()
        self.assertIsNot(capture, self.table)
        for name in ("_links", "_publishers"):
            mapping = getattr(capture, name)
            self.assertIs(mapping, getattr(self.table, name))
            with self.assertRaises(TypeError):
                mapping["x"] = "other"
        self.assertEqual(capture._resolve(RAW, SPAN), ("甲", self.table.fields(RAW, SPAN)))
        self.assertEqual(capture._resolve(NODE), ("甲", self.table.fields(NODE)))

    def test_only_one_non_sidebar_node_with_distinct_exact_actions(self):
        for bad in (None, tuple(NODE), dict(NODE._asdict(), body="private-marker"),
                    NODE._replace(element_ref="\u3000"), NODE._replace(in_sidebar=0)):
            self.reject("AX_NODE", bad)
        self.reject("AX_SIDEBAR", NODE._replace(in_sidebar=True, actions=(), url=None))
        for actions in ((), "share", ["share", "save"], ("share",), ("save",),
                        ("share", "share"), ("share-more", "save"), ("share", "Save"),
                        ("share", "save", "\t"), ("share", "save", 1)):
            self.reject("AX_ACTIONS", NODE._replace(actions=actions))

    def test_only_two_structured_fields_or_one_pinned_description(self):
        self.reject("AX_LABELS", NODE._replace(description=TEXT), SPAN)
        for changes in (dict(title=None), dict(publisher=None), dict(publisher=" "),
                        dict(title="\u3000"), dict(description=[]), dict(title="\ud800")):
            self.reject("AX_LABELS", NODE._replace(**changes))
        self.reject("AX_LABELS", RAW._replace(publisher="甲"), SPAN)
        self.reject("AX_LABELS", RAW._replace(title="h"), SPAN)
        for label in (" 甲", "甲乙", "private-marker"):
            self.reject("AX_PUBLISHER", NODE._replace(publisher=label))

    def test_utf8_pin_and_exact_unicode_code_points_without_comma_or_time_heuristics(self):
        self.assertEqual(self.table.fields(RAW, SPAN), dict(publisher="p", title="A,B, 1h", target_ref="r"))
        shorter = SPAN._replace(title=(3, 6))
        self.assertEqual(self.table.fields(RAW, shorter)["title"], "A,B")
        other = "A,B乙"
        reverse = Span(digest(other.encode()), (3, 4), (0, 3))
        self.assertEqual(self.table.fields(RAW._replace(description=other), reverse),
                         dict(publisher="q", title="A,B", target_ref="r"))
        for text in (None, "\t", TEXT + " ", TEXT[:-1], "\ud800"):
            self.reject("AX_SPAN", RAW._replace(description=text), SPAN)

    def test_no_truncated_overlapping_or_implicit_offsets(self):
        for span in (None, tuple(SPAN), SPAN._replace(text_sha256="private-marker"),
                     SPAN._replace(publisher=(True, 2)), SPAN._replace(publisher=(2, 3))):
            self.reject("AX_SPAN", RAW, span)
        for bounds in (None, (3,), [3, 6], (3, 5, 7), (3.0, 6), (3, False),
                       (-1, 2), (1, 3), (0, 9), (3, 3), (5, 3), (3, len(TEXT) + 1)):
            self.reject("AX_SPAN", RAW, SPAN._replace(title=bounds))

    def test_declared_tuple_types_must_still_have_the_exact_number_of_fields(self):
        for item in ((), (*NODE, "extra")):
            self.reject("AX_NODE", tuple.__new__(AXNode, item))
        for item in ((), (*SPAN, "extra")):
            self.reject("AX_SPAN", RAW, tuple.__new__(Span, item))

    def test_access_table_keys_and_action_vocabularies_are_unambiguous_and_read_only(self):
        self.assertEqual((self.table.batch_ref, self.table.state_ref), ("batch", "s"))
        for field in ("batch_ref", "state_ref"):
            with self.assertRaises(AttributeError):
                setattr(self.table, field, "new")
        for name in ("publishers", "links", "share_actions", "save_actions"):
            valid = OPTIONS[name]
            for invalid in ((), list(valid), valid + valid):
                with self.assertRaisesRegex(ValueError, "^AX_FIELD_TABLE$"):
                    CardTable(**(OPTIONS | {name: invalid}))
        for changes in (dict(batch_ref=True), dict(state_ref=" "), dict(share_actions=("save",)),
                        dict(save_actions=("save", "分享")), dict(publishers=(("甲", " "),)),
                        dict(publishers=(("甲", "p"), ("甲", "q"))), dict(links=((LINK, "r", "v"),)),
                        dict(links=((LINK, "r"), (LINK, "other")))):
            with self.assertRaisesRegex(ValueError, "^AX_FIELD_TABLE$"):
                CardTable(**(OPTIONS | changes))

    def test_literal_approved_link_including_query_and_fragment(self):
        other = LINK + "?x#y"
        table = CardTable(**dict(OPTIONS, links=((LINK, "r"), (other, "s"))))
        self.assertEqual(table.fields(NODE)["target_ref"], "r")
        self.assertEqual(table.fields(NODE._replace(url=other))["target_ref"], "s")
        for link in (None, LINK[:-1] + "b", other, LINK + "?x", LINK + "#y", LINK + " "):
            self.reject("AX_LINK", NODE._replace(url=link))
        for invalid in (LINK.replace("https", "http"), LINK[:-1], LINK[:-1] + "?x",
                        LINK.replace("apple", "x@apple"), LINK.replace("news", "news:443"),
                        LINK.replace("news", "news.x"), LINK.replace("apple", "APPLE"),
                        LINK + "\n", LINK + "\\", LINK + "%", LINK + "#x#y"):
            with self.assertRaisesRegex(ValueError, "^AX_FIELD_TABLE$"):
                CardTable(**dict(OPTIONS, links=((invalid, "r"),)))
