"""Synthetic previews only."""
from unittest import TestCase

from trading_system.core import canonical, digest
from trading_system.research_scores import score_rows


class ResearchScores(TestCase):
    def setUp(self):
        self.company = dict(symbol="TEST", observation_at="2025-01-01T00:00:00Z",
                            scores=[dict(value=x, reason="fixture")
                                    for x in (1, None, None, 3, 5, 2)])
        self.review = dict(purpose="candidate_review", schema=1, batch="demo",
                           as_of="2025-01-02T12:00:00Z", valid_until="2025-01-10T12:00:00Z",
                           companies=[self.company])
        self.entry = dict(candidate_sha256="a" * 64, ledger_sha256="b" * 64,
                          revenue=["25"] * 4, operating_income=["20", "0", "0", "0"],
                          prior_revenue=["100"])
        self.evidence = dict(batch="demo", unit="USD million",
                             quarters=["2023Q4", "2024Q1", "2024Q2", "2024Q3"],
                             companies={"TEST": self.entry})
        self.bind()

    def bind(self):
        self.evidence.pop("checksum", None)
        self.evidence["review_digest"] = digest(canonical(self.review))
        self.evidence["checksum"] = digest(canonical(self.evidence))

    def row(self, day="2025-01-02"):
        row, = score_rows(self.review, self.evidence, list_version="demo", effective_session=day)
        return row

    def test_interval(self):
        row = self.row()
        self.assertEqual(row["mode"], "preview")
        self.assertEqual(row["membership"], "regular")
        self.assertTrue(row["provisional"])
        self.assertFalse(row["precision_eligible"])
        self.assertIsNone(row["rank"])
        self.assertIsNone(row["total"])
        self.assertEqual(row["missing_fields"], ["growth", "profitability"])
        for name in row["missing_fields"]:
            self.assertIsNone(row["contributions"][name])
        self.assertEqual(row["covered_weight"], .7)
        self.assertEqual(row["provisional_interval"], dict(lower=2.2, upper=3.4))

    def test_no_rounding_before_t01(self):
        for income, expected in (("-2", 1), ("0", 1), ("0.001", 2), ("20", 2),
                                 ("20.001", 3), ("40", 3), ("40.001", 4),
                                 ("60", 4), ("60.001", 5)):
            self.entry["operating_income"][0] = income
            self.company["scores"][-1]["value"] = expected
            self.bind()
            self.assertEqual(self.row()["rule40_pct"], float(income))

    def test_growth_and_margin(self):
        self.entry["prior_revenue"] = ["20"] * 4
        self.company["scores"][-1]["value"] = 4
        self.bind()
        self.assertEqual(self.row()["rule40_pct"], 45)

    def test_changed_input(self):
        self.entry["prior_revenue"] = ["101"]
        self.assertRaises(ValueError, self.row)
        self.bind()
        self.company["scores"][0]["reason"] = "changed"
        self.assertRaises(ValueError, self.row)

    def test_reject_wrong_band_missing_and_invalid_values(self):
        for slot, value in ((5, 3), (1, 2), (2, 2), (3, True), (4, None)):
            item = self.company["scores"][slot]
            old, item["value"] = item["value"], value
            self.bind()
            self.assertRaises(ValueError, self.row)
            item["value"] = old

    def test_bad_amounts_and_dates(self):
        for day in ("2025-01-01", "2025-01-11", "2025-02-30"):
            self.assertRaises(ValueError, self.row, day)
        for values in (["0"], ["1", "2"], ["NaN"], [True]):
            self.entry["prior_revenue"] = values
            self.bind()
            self.assertRaises(ValueError, self.row)

    def test_nonconsecutive_quarters(self):
        self.evidence["quarters"].reverse()
        self.bind()
        self.assertRaises(ValueError, self.row)

    def test_scope(self):
        self.company["observation_at"] = "2025-01-02T12:00:01Z"
        self.bind()
        self.assertRaises(ValueError, self.row)
        self.company["observation_at"] = self.review["as_of"]
        self.review["companies"].append(self.company)
        self.bind()
        self.assertRaises(ValueError, self.row)
