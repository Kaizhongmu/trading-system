"""Projection boundaries only. Empty field slots, dates and opaque reference tokens."""
from copy import deepcopy
from unittest import TestCase

from trading_system.core import canonical
from trading_system.views import (
    _ARTICLE, _IDENTITY, _RESEARCH, _SCORE, _company_details, _visible_groups,
)


FIRST, SECOND, OTHER = "private-a", "private-b", "private-unresolved"
EARLY, LATE = "2024-02-29", "2024-05-31"
DISCLOSED, AVAILABLE = "2024-06-01T03:58:00Z", "2024-06-01T04:01:00Z"


def _slots():
    # No identity, amounts, scores or signed messages. Reverse period order
    # deliberately so a positional unit lookup cannot pass.
    return dict(dict.fromkeys((_IDENTITY + " " + _RESEARCH).split()), ref=OTHER,
                _units=((EARLY, "cash", "千"), (LATE, "cash", "元"), (LATE, "debt", "百万")),
                evidence=[dict(source_ref=r, source_date=LATE, available_at=AVAILABLE)
                          for r in (FIRST, SECOND, FIRST)],
                quarters=[dict(period_end=end, disclosed_at=DISCLOSED, source_ref=r)
                          for end, r in ((LATE, SECOND), (EARLY, FIRST))],
                institutional_holdings=[], insider_transaction_refs=[],
                bull_case_refs=[], bear_case_refs=[])


class FiscalView(TestCase):
    def test_aliases_follow_first_evidence_occurrence_and_units_follow_period_and_field(self):
        row = _slots()
        before = deepcopy(row)
        visible = _company_details(row)
        self.assertEqual(visible["evidence"], [
            dict(source_ref=r, source_date=LATE, available_at=AVAILABLE)
            for r in ("资料 1", "资料 2", "资料 1")])
        self.assertEqual(visible["quarters"], [
            dict(period_end=LATE, disclosed_at=DISCLOSED, source_ref="资料 2",
                 unit_labels={"cash": "元", "debt": "百万"}),
            dict(period_end=EARLY, disclosed_at=DISCLOSED, source_ref="资料 1",
                 unit_labels={"cash": "千"})])
        self.assertNotIn("_units", visible)
        self.assertNotIn(b"private-", canonical(visible))
        self.assertEqual(row, before)

    def test_no_unit_guess_or_alias_reuse_between_independent_projections(self):
        row = _slots()
        row["_units"] = ()
        row["guidance_history_ref"] = SECOND
        self.assertEqual(_company_details(row)["guidance_history_ref"], "资料 2")
        row["evidence"] = row["evidence"][1:]
        visible = _company_details(row)
        self.assertEqual(visible["guidance_history_ref"], "资料 1")
        self.assertEqual([q["unit_labels"] for q in visible["quarters"]], [{}, {}])
        self.assertEqual([q["source_ref"] for q in visible["quarters"]], ["资料 1", "资料 2"])

    def test_every_related_reference_uses_the_same_local_alias_or_null(self):
        for ref, expected in ((FIRST, "资料 1"), (SECOND, "资料 2"), (OTHER, None), ("资料 1", None)):
            with self.subTest(ref=ref):
                row = dict(_slots(), guidance_history_ref=ref,
                           analyst_snapshot={"rating_distribution_ref": ref},
                           institutional_holdings=[{"change_ref": ref}],
                           insider_transaction_refs=[{"source_ref": ref}],
                           bull_case_refs=[ref], bear_case_refs=[ref],
                           transmission=dict(link=None, mechanism=None, related_instrument_id=OTHER,
                                             evidence_refs=[ref]))
                before = deepcopy(row)
                visible = _company_details(row)
                self.assertEqual(visible["guidance_history_ref"], expected)
                self.assertEqual(visible["analyst_snapshot"]["rating_distribution_ref"], expected)
                self.assertEqual(visible["institutional_holdings"][0]["change_ref"], expected)
                self.assertEqual(visible["insider_transaction_refs"][0]["source_ref"], expected)
                for field in ("bull_case_refs", "bear_case_refs"):
                    self.assertEqual(visible[field], [expected])
                self.assertEqual(visible["transmission"],
                                 dict(link=None, mechanism=None, evidence_refs=[expected]))
                self.assertNotIn(b"private-", canonical(visible))
                self.assertEqual(row, before)

    def test_only_article_keys_survive_the_view_join_and_only_page_one_has_fiscal_rows(self):
        trend = ("trend_id revision category_id sector subsector kind duration window_start "
                 "window_end expected_window logic drivers demand_scale impact probability "
                 "confidence falsifiers rank analysis_as_of")
        for page in ("page_1", "page_2"):
            groups = dict(companies={"i": _slots()},
                          scores={"i": dict(dict.fromkeys(_SCORE.split()), ref=OTHER, rationales=None)},
                          articles={"a": dict(dict.fromkeys(_ARTICLE.split()), ref="a@1", source_url=None)})
            if page == "page_1":
                groups["trends"] = {"t": dict(dict.fromkeys(trend.split()), ref=OTHER, article_refs=["a@1"])}
            before = deepcopy(groups)
            result = _visible_groups(page, groups)
            for kind in groups:
                self.assertEqual("ref" in result[kind][0], kind == "articles")
            self.assertEqual(result["articles"][0]["ref"], "a@1")
            item = result["companies"][0]
            if page == "page_1":
                self.assertEqual(item, _company_details(_slots()))
                self.assertEqual(result["trends"][0]["article_refs"], ["a@1"])
            else:
                self.assertEqual(item, dict.fromkeys(_IDENTITY.split()))
                self.assertNotIn(LATE.encode(), canonical(result))
            self.assertNotIn(b"private-", canonical(result))
            self.assertEqual(groups, before)
