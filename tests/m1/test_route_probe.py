"""Check full approval, distinct ledger positions and the original per-field handoff."""
from unittest import TestCase

if __package__:
    from . import route_probe as probe
else:
    import route_probe as probe


class RouteProbe(TestCase):
    def test_shared_requests_never_double_the_work_or_compact_quarantined_rows(self):
        for case, size, available, next_row in (("one", 42, 42, 24),
                                                ("approval_timeout", 36, 36, 18),
                                                ("binding_timeout", 42, 36, 24)):
            with self.subTest(case=case):
                report = probe.compare(case)
                self.assertEqual((report["ledger_rows"], report["next_source_row"]), (size, next_row))
                self.assertEqual(report["visible"], 2 * available)
                for name in ("requests", "full_rows_replaced", "picks", "materials", "approval_rows"):
                    self.assertEqual(report[name], available)
                self.assertEqual(report["by_status"], {"checked_fields": available})
                self.assertEqual((report["tasks"], report["checked_fields"]), (3 * available,) * 2)
                self.assertFalse(report["gaps"] or report["open_items"]
                                 or report["registered"] or report["delivered"])

    def test_even_a_full_sheet_cannot_authorize_a_withheld_or_shifted_position(self):
        # Each pick matches its independent sheet but conflicts with the sealed batch.
        for case, row, item in (("binding_timeout", 18, 18), ("approval_timeout", 24, 24)):
            with self.subTest(case=case):
                result = probe._sealed(case)
                pick = probe.RowPick(row, f"r{item}", "u", "method", "permission", probe.tokens.FIELDS)
                with self.assertRaisesRegex(ValueError, "^[A-Z_]+$"):
                    result.editorial_from_rows(
                        [pick], materials=(probe._material(item),), approved=probe._sheet(((row, item),)),
                        originals={(f"r{item}", "u"): probe.tokens.RAW}, as_of=probe.tokens.T[3])

    def test_web_routes_keep_receipt_article_and_review_gaps_separate(self):
        for case, tasks, checked, gaps, open_items in (("shared", 15, 21, {}, 0),
                                                       ("missing", 12, 16, {"NO_ORIGINAL": 5}, 2),
                                                       ("changed", 15, 8, {"ORIGINAL_MISMATCH": 13}, 5)):
            with self.subTest(case=case):
                report = probe.compare_web(case)
                self.assertEqual((report["receipts"], report["materials"]), (2, 3))
                for name in ("requests", "full_rows_replaced", "picks", "approval_rows"):
                    self.assertEqual(report[name], 8)
                self.assertEqual((report["tasks"], report["checked_fields"]), (tasks, checked))
                self.assertEqual((report["gaps"], report["open_items"]), (gaps, open_items))
                self.assertFalse(report["registered"] or report["delivered"])
