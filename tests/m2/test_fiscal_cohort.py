"""Local review binding tests on opaque keys. No issuers, filings or prices."""
from dataclasses import replace
import unittest

from trading_system.cohort import Panel, _reviewed_members, clean_cohort, review_digest
from trading_system.core import digest


EMPTY = Panel("", "", "", "", (), (), (), (), ())
A, B, C = (digest(value) for value in (b"a", b"b", b"c"))


def binding(*pins):
    return review_digest(0, panel=replace(EMPTY, company_pins=pins), weights={},
                         segment="overnight", variance_ddof=None)


class FiscalCohortTests(unittest.TestCase):
    def test_issuer_assignment_and_excluded_proof_bind_even_for_same_projection(self):
        base = ("x", "i", A)
        unlisted = ("y", None, B)
        self.assertEqual(len({
            binding(base, unlisted),
            binding(base),
            binding(base, ("y", None, C)),
            binding(("x", "i", C), unlisted),
            binding(("z", "i", A), unlisted),
            binding(("x", "j", A), unlisted),
            binding(("x", "i", B), ("y", None, A)),
        }), 7)

    def test_order_repeat_and_multiple_share_classes(self):
        first, second, other = ("x", "i", A), ("x", "j", B), ("y", None, C)
        self.assertEqual(binding(first, second, other), binding(other, first, second, first))
        self.assertNotEqual(binding(first, second, other), binding(first, other))
        panel = replace(EMPTY, company_pins=(second, first, second))
        self.assertEqual(panel.company_pins, (first, second))
        self.assertNotIn(A, repr(panel))

    def test_duplicate_scope_cannot_change_proof_or_borrow_another_binding(self):
        with self.assertRaisesRegex(ValueError, "COMPANY_PIN_CONFLICT"):
            binding(("x", "i", A), ("x", "i", B))
        with self.assertRaisesRegex(ValueError, "COMPANY_PIN_REUSE"):
            binding(("x", "i", A), ("x", "j", A))
        for invalid in (None, "", A[:-1], "!" * 64, "A" * 64):
            with self.assertRaisesRegex(ValueError, "COMPANY_PIN"):
                binding(("x", None, invalid))

    def test_unused_reviews_block_before_market_or_calendar_inputs(self):
        args = dict(companies=(), category_id="g", list_version="v", snapshot_ref="s",
                    as_of="2000-01-01T00:00:00Z", sessions=None, representatives={},
                    market=None, sector=None, bars=None, approved_sources=())
        with self.assertRaisesRegex(ValueError, "COMPANY_REVIEWS"):
            clean_cohort(**args, company_reviews=[])
        with self.assertRaisesRegex(ValueError, "UNUSED_COMPANY_REVIEW"):
            clean_cohort(**args, company_reviews={("x", None): {}})
        with self.assertRaisesRegex(ValueError, "NO_REGULAR_MEMBERS"):
            clean_cohort(**args)

    def test_member_requires_its_own_instrument_even_with_same_named_benchmark(self):
        member = ("x", "i", A)
        excluded = ("x", "j", B)
        unlisted = ("i", None, C)
        panel = replace(EMPTY, members=(("i", "halted"),),
                        exclusions=(("j", "OTHER_SHARE_CLASS"), ("i", "BENCHMARK")))
        _reviewed_members(replace(panel, company_pins=(member, excluded, unlisted)))
        for pins in ((), (unlisted, excluded), (member, unlisted), (member, excluded),
                     (member, excluded, ("j", None, C))):
            with self.assertRaisesRegex(ValueError, "PRIOR_COMPANY"):
                _reviewed_members(replace(panel, company_pins=pins))

    def test_conflicting_owners_and_duplicate_share_classes_do_not_count(self):
        panel = replace(EMPTY, members=(("i", "active"), ("j", "active")))
        for same in (("x", "j", B), ("y", "i", B)):
            with self.assertRaisesRegex(ValueError, "PRIOR_COMPANY"):
                _reviewed_members(replace(panel, company_pins=(("x", "i", A), same)))
