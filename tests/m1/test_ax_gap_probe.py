"""Only opaque field keys. A local mapping summary never confers approval."""
from unittest import TestCase

from trading_system.ax_inventory import AuditTable

if __package__:
    from .ax_gap_probe import _PIN, _fields, _review, _sheet, compare
    from .test_ax_cards import OPTIONS
else:
    from ax_gap_probe import _PIN, _fields, _review, _sheet, compare
    from test_ax_cards import OPTIONS


class GapProbe(TestCase):
    def test_known_sparse_and_dense_gaps_include_complete_field_verification(self):
        for n, rounds, rows, links, labels in ((0, 1, 8, 0, 0), (1, 2, 12, 1, 0), (6, 7, 21, 4, 2)):
            with self.subTest(missing=n):
                self.assertEqual(compare(n), dict(first_error_passes=rounds, first_error_rows=rows,
                                                 diagnostic_rows=8, full_field_rows=8,
                                                 link_reviews=links, label_reviews=labels,
                                                 unknown_versions=8))

    def test_empty_link_inventory_and_unrelated_known_link_produce_the_same_positions(self):
        empty = AuditTable(**dict(OPTIONS, links=()))
        original = _sheet(0, 0)
        self.assertEqual(_review(empty), _review(original))
        self.assertEqual(_fields(original), (1, "AX_LINK"))

    def test_final_span_disagrees_with_edition_or_an_earlier_version(self):
        table = _sheet(4, 2)
        for target, error in (("tc", "AX_EDITION"), ("tb", None)):
            with self.subTest(mismatch=error):
                slots = list(_PIN.elements)
                slots[0] = slots[0]._replace(edition=("p0", "hb", "tb", "v"))
                slots[7] = slots[7]._replace(edition=("p0", "hb", target, "w"))
                pin = _PIN._replace(elements=tuple(slots))
                self.assertEqual(_fields(table, pin), (8, error))
                result = _review(table, pin)
                issues = {"AX_EDITION_UNKNOWN": tuple(range(1, 7)), "AX_CONFLICT": (0, 7)}
                if error:
                    issues[error] = (7,)
                self.assertEqual((result["links"], result["publishers"], result["issues"]),
                                 ((), (), issues))
