"""Static, strictly local mapping review. Only anonymous field controls."""
from dataclasses import replace
import json
from unittest import TestCase

from trading_system.ax_cards import Element, _convert
from trading_system.ax_fields import CardTable, Span
from trading_system.ax_gaps import mapping_gaps
from trading_system.ax_inventory import AuditTable
from trading_system.collection import _ObservedViews
from trading_system.core import digest
from trading_system.screen_plan import ScreenRequest

if __package__:
    from .test_ax_cards import A, B, E, FIRST, OPTIONS, PIN, TABLE, URL, VIEW
else:
    from test_ax_cards import A, B, E, FIRST, OPTIONS, PIN, TABLE, URL, VIEW


REQUEST = ScreenRequest(FIRST, "batch", "search")
NEW = URL + "?n=1#part"
EMPTY = OPTIONS | dict(links=(), publishers=())


def check_gaps(nodes=(A, B), *, proofs=None, table=TABLE, **changes):
    if proofs is None:
        proofs = (E.edition,) * len(nodes)
    elements = tuple(Element(n.element_ref, edition=edition) for n, edition in zip(nodes, proofs))
    args = dict(approved=replace(REQUEST, plan=replace(FIRST)), view=replace(VIEW),
                capture_ref=PIN.capture_ref, nodes=nodes, table=table,
                pin=PIN._replace(total=len(nodes), elements=elements))
    return mapping_gaps(REQUEST, **(args | changes))


def variants(*changes):
    return tuple(A._replace(element_ref=f"el-{i}", **v) for i, v in enumerate(changes))


class Audit(TestCase):
    def test_known_mapping_has_no_implicit_success_or_authority(self):
        result = check_gaps()
        self.assertEqual(result, dict(status="review_only", checked=2, links=(), publishers=(),
                                      issues={}, coverage_verified=False, delivered=False,
                                      authorized=False))
        self.assertEqual(check_gaps(table=AuditTable(**OPTIONS)), result)
        self.assertEqual(check_gaps(proofs=(None, None))["issues"],
                         {"AX_EDITION_UNKNOWN": (0, 1)})
        self.assertEqual(check_gaps(proofs=(None, E.edition))["issues"],
                         {"AX_EDITION_UNKNOWN": (0,), "AX_CONFLICT": (0, 1)})

    def test_one_pass_preserves_every_unmapped_position_exact_order_and_raw_spelling(self):
        nodes = variants({}, dict(url=NEW, publisher="P "), dict(url=NEW.split("#")[0]),
                         dict(url=NEW, publisher="p"), dict(url=URL + "?n=%31#part"), {})
        values = check_gaps(nodes, table=AuditTable(**EMPTY))
        self.assertEqual(values["links"], ((0, 5), (1, 3), (2,), (4,)))
        self.assertEqual(values["publishers"], ((0, 2, 4, 5), (1,), (3,)))
        every = tuple(range(len(nodes)))
        self.assertEqual(values["issues"], dict(AX_LINK_UNMAPPED=every, AX_PUBLISHER_UNMAPPED=every))
        self.assertEqual(values["checked"], 6)
        for marker in (URL, A.title, "el-", PIN.capture_ref, "frame", "batch"):
            self.assertNotIn(marker, json.dumps(values))
        self.assertEqual(check_gaps(nodes)["links"], ((1, 3), (2,), (4,)))
        self.assertEqual(check_gaps(nodes)["publishers"], ((1,), (3,)))

    def test_candidates_never_include_sidebar_or_missing_actions_or_unusable_field(self):
        nodes = variants(dict(in_sidebar=True), dict(actions=("post",)), dict(actions=()),
                         dict(url=None), dict(url=" "), dict(url=URL.replace("https:", "http:")),
                         dict(url=URL + "%"), dict(url=NEW, title=None), dict(url=NEW))
        result = check_gaps(nodes, table=AuditTable(**EMPTY))
        self.assertEqual(result["issues"], dict(
            AX_SIDEBAR=(0,), AX_ACTIONS=(1, 2), AX_LINK_MISSING=(3, 4),
            AX_LINK_UNSUPPORTED=(5, 6), AX_PUBLISHER_UNMAPPED=(3, 4, 5, 6, 8),
            AX_LINK_UNMAPPED=(7, 8), AX_LABELS=(7,)))
        self.assertEqual(result["links"], ((7, 8),))
        self.assertEqual(result["publishers"], ((3, 4, 5, 6, 8),))

    def test_only_exact_pinned_unicode_spans_may_provide_missing_labels(self):
        raw = "🔍刊 " + A.title
        node = A._replace(publisher=None, title=None, description=raw, url=NEW)
        span = Span(digest(raw.encode()), (1, 2), (3, len(raw)))
        other = node._replace(element_ref=B.element_ref, description=raw + " ")
        pin = PIN._replace(elements=tuple(e._replace(span=span) for e in PIN.elements))
        result = check_gaps((node, other), pin=pin)
        self.assertEqual(result["issues"], dict(AX_LINK_UNMAPPED=(0, 1), AX_SPAN=(1,),
                                               AX_PUBLISHER_UNMAPPED=(0,)))
        self.assertEqual(result["publishers"], ((0,),))
        self.assertNotIn(raw, str(result))
        self.assertNotIn(span.text_sha256, str(result))

    def test_check_against_existing_converter_without_downgrading_any_gate(self):
        for node, reason, expected in (
                (A._replace(url=NEW), "AX_LINK", "AX_LINK_UNMAPPED"),
                (A._replace(publisher="p"), "AX_PUBLISHER", "AX_PUBLISHER_UNMAPPED"),
                (A._replace(url=URL + " "), "AX_LINK", "AX_LINK_UNSUPPORTED"),
                (A._replace(title=None), "AX_LABELS", "AX_LABELS"),
                (A._replace(in_sidebar=True), "AX_SIDEBAR", "AX_SIDEBAR"),
                (A._replace(actions=("keep",)), "AX_ACTIONS", "AX_ACTIONS")):
            for _ in range(2):
                self.assertEqual(check_gaps((node, B))["issues"], {expected: (0,)})
                with self.assertRaisesRegex(ValueError, f"^{reason}$"):
                    _convert(TABLE, node, E, set(), _ObservedViews())
        self.assertEqual(check_gaps()["issues"], {})

    def test_alias_target_conflicts_keep_other_positions_separate(self):
        # Only an approved mapping may join two different observed links.
        table = CardTable(**(OPTIONS | dict(links=((URL, "r"), (NEW, "r")))))
        nodes = variants({}, dict(url=NEW, title="later"), dict(url=NEW + "-other"))
        proofs = (None, None, None)
        self.assertEqual(check_gaps(nodes, proofs=proofs)["issues"], {
            "AX_EDITION_UNKNOWN": (0, 1, 2), "AX_LINK_UNMAPPED": (1, 2)})
        current = check_gaps(nodes, table=table, proofs=proofs)
        self.assertEqual(current["issues"], {
            "AX_EDITION_UNKNOWN": (0, 1, 2), "AX_LINK_UNMAPPED": (2,), "AX_CONFLICT": (0, 1)})
        self.assertEqual(current["links"], ((2,),))

    def test_same_raw_link_requires_review_even_if_claims_exist_without_mappings(self):
        for pos in range(4):
            changed = list(E.edition)
            changed[pos] += "-other"
            for table in (TABLE, AuditTable(**EMPTY)):
                report = check_gaps(proofs=(E.edition, tuple(changed)), table=table)
                self.assertEqual(report["issues"]["AX_CONFLICT"], (0, 1))
                if pos == 1 or (table is TABLE and pos < 3):
                    self.assertEqual(report["issues"]["AX_EDITION"], (1,))
                else:
                    self.assertNotIn("AX_EDITION", report["issues"])
                if table is not TABLE:
                    self.assertEqual(report["links"], ((0, 1),))
                    self.assertEqual(report["publishers"], ((0, 1),))
        for raw_id in (URL, E.edition[2]):
            invalid = E.edition[:3] + (raw_id,)
            self.assertEqual(check_gaps((A,), proofs=(invalid,))["issues"], {"AX_EDITION": (0,)})

    def test_late_observation_cannot_drop_earlier_or_intervening_occurrences(self):
        nodes = variants({}, dict(url=NEW), {}, dict(url=NEW), dict(publisher="Z"))
        result = check_gaps(nodes, proofs=(None,) * len(nodes))
        self.assertEqual(result["issues"]["AX_CONFLICT"], (0, 2, 4))
        self.assertEqual(result["links"], ((1, 3),))
        self.assertEqual(result["publishers"], ())
        # No persisted decisions and no withdrawal of two unknown label spellings.
        blank = check_gaps(nodes, table=AuditTable(**EMPTY), proofs=(None,) * len(nodes))
        self.assertEqual(blank["publishers"], ((0, 1, 2, 3), (4,)))
        self.assertNotIn("AX_CONFLICT", blank["issues"])
        self.assertEqual(check_gaps(nodes, proofs=(None,) * len(nodes)), result)

    def test_report_editing_or_label_approval_never_supplies_resource_permission(self):
        result = check_gaps(table=AuditTable(**(OPTIONS | {"links": ()})))
        result.update(status="ok", authorized=True, links=())
        result["issues"].clear()
        again = check_gaps(table=AuditTable(**(OPTIONS | {"links": ()})))
        self.assertEqual(again["issues"], {"AX_LINK_UNMAPPED": (0, 1)})
        self.assertFalse(again["authorized"])
        with self.assertRaises(ValueError):
            check_gaps(table=result)
        with self.assertRaises(ValueError):
            CardTable(**(OPTIONS | {"links": ()}))

    def test_reject_before_any_output_for_unsanctioned_tail(self):
        for changes in (dict(pin=PIN._replace(elements=PIN.elements[::-1])),
                        dict(view=replace(VIEW, frontmost=False)), dict(approved=REQUEST),
                        dict(capture_ref=PIN.capture_ref + "-second"),
                        dict(pin=PIN._replace(total=True))):
            with self.assertRaises(ValueError) as exc:
                check_gaps((A._replace(url=NEW), B), **changes)
            self.assertRegex(str(exc.exception), "^[A-Z_]+$")
