"""Synthetic SEC-shaped documents only. No public or private filing is read."""
from datetime import date, timedelta
from unittest import TestCase

from trading_system.core import canonical, digest
from trading_system.runtime.research_companies import _quarters
from trading_system.runtime.sec_facts import project

SEEN = "2026-11-08T19:00:00Z"
REV = "RevenueFromContractWithCustomerExcludingAssessedTax"
CFO = "NetCashProvidedByUsedInOperatingActivities"
OPEX = "OperatingIncomeLoss"
PPE = "PaymentsToAcquirePropertyPlantAndEquipment"
CASH = "CashAndCashEquivalentsAtCarryingValue"
SBC = "ShareBasedCompensation"


def bounds(year, q):
    month = 3 * q
    end = date(year + (q == 4), month % 12 + 1, 1) - timedelta(days=1)
    return date(year, month - 2, 1).isoformat(), end.isoformat()


class Projection(TestCase):
    def setUp(self):
        self.recent = {
            key: []
            for key in (
                "form",
                "accessionNumber",
                "acceptanceDateTime",
                "reportDate",
                "filingDate",
                "primaryDocument",
            )
        }
        self.sub = dict(
            cik="0000000007",
            tickers=["TEST", "TEST-A"],
            name="Synthetic",
            filings=dict(recent=self.recent),
        )
        self.gaap = {}
        self.facts = dict(cik=7, entityName="Synthetic", facts={"us-gaap": self.gaap})

    def filing(self, year, q, *, end=None, accepted=None, amendment=False):
        _, default = bounds(year, q)
        end = end or default
        if not accepted:
            accepted = (date.fromisoformat(end) + timedelta(days=30)).isoformat() + "T19:00:00.000Z"
        form = ("10-K" if q == 4 else "10-Q") + ("/A" if amendment else "")
        # An authorized filing agent's accession prefix need not be the issuer CIK.
        seq = len(self.recent["form"]) + 1
        acc = f"0000000999-{str(year)[-2:]}-{seq:06d}"
        meta = dict(
            form=form,
            accessionNumber=acc,
            acceptanceDateTime=accepted,
            reportDate=end,
            filingDate=accepted[:10],
            primaryDocument=f"synthetic-{seq}.htm",
        )
        for name, value in meta.items():
            self.recent[name].append(value)
        return dict(
            accn=acc,
            fy=year,
            fp="FY" if q == 4 else f"Q{q}",
            end=end,
            form=form,
            filed=accepted[:10],
        )

    def add(self, filing, tag, value, *, start=None, end=None, unit="USD", **extra):
        row = dict(filing, val=value)
        if start:
            row["start"] = start
        if end:
            row["end"] = end
        row.update(extra)
        units = self.gaap.setdefault(tag, {"units": {}})["units"]
        units.setdefault(unit, []).append(row)
        return row

    def run_projection(self, **kwargs):
        options = dict(symbol="TEST", received_at=SEEN, as_of=SEEN)
        return project(canonical(self.sub), canonical(self.facts), **dict(options, **kwargs))

    def test_eight_fiscal_quarters_preserve_comparisons_and_company_interface(self):
        for year in (2024, 2025):
            for q in range(1, 5):
                item = self.filing(year, q)
                start, _ = bounds(year, q)
                for tag, value in (
                    (REV, 100 if year == 2024 else 120),
                    (OPEX, 12),
                    ("GrossProfit", 60),
                    (CFO, 15),
                    (PPE, 4),
                    (SBC, 6),
                ):
                    self.add(item, tag, value, start=start)
                self.add(item, CASH, 10)
                self.add(item, "DebtCurrent", 3)
                self.add(item, "LongTermDebtNoncurrent", 8)
        packet = self.run_projection()
        self.assertEqual(packet["gaps"], [])
        self.assertEqual(packet["cik"], "0000000007")
        self.assertEqual(packet["status"], "pending_review")
        self.assertFalse(packet["production"] or packet["orders"])
        self.assertTrue(packet["review_required"])
        self.assertEqual(packet["facts_sha256"], digest(canonical(self.facts)))
        self.assertEqual(packet, self.run_projection())
        self.assertEqual(
            packet["version"],
            digest(canonical({k: v for k, v in packet.items() if k != "version"})),
        )
        job = dict(available_at=SEEN, quarters=packet["quarters"], article_refs=list(packet["origins"]))
        quarters, metrics, band = _quarters(job, packet["origins"])
        self.assertEqual([row["quarter"] for row in quarters], [f"2025Q{i}" for i in range(1, 5)])
        self.assertEqual(metrics, dict(growth=20, profitability=10, rule40=30))
        self.assertEqual(band, 3)
        for row in quarters:
            self.assertEqual(row["debt"], "11")
            self.assertEqual(row["free_cash_flow"], 11)
            self.assertEqual(row["gross_margin_pct"], 50)
            self.assertEqual(row["growth_pct"], 20)
            self.assertEqual(row["sbc_pct"], 5)
            origin = packet["origins"][row["source_ref"]]
            self.assertEqual(origin["fields"]["prior_revenue"]["comparison"], "prior_filing")
            self.assertEqual(digest(canonical(origin)), row["source_ref"])

    def test_same_filing_ytd_and_annual_differencing(self):
        for q, amount, prior in ((1, 50, None), (2, 130, 50), (3, 220, 130), (4, 360, 220)):
            f = self.filing(2025, q)
            self.add(f, CFO, amount, start="2025-01-01")
            if prior is not None:
                self.add(f, CFO, prior, start="2025-01-01", end=bounds(2025, q - 1)[1])
            self.add(f, PPE, q, start=bounds(2025, q)[0])
        packet = self.run_projection()
        self.assertEqual(
            [q["cash_from_operations"] for q in packet["quarters"]], ["50", "80", "90", "140"]
        )
        origin = packet["origins"][packet["quarters"][-1]["source_ref"]]
        record = origin["fields"]["cash_from_operations"]
        self.assertEqual(record["method"], "annual_less_ytd")
        self.assertEqual([c["sign"] for c in record["components"]], [1, -1])
        self.assertEqual({c["accession"] for c in record["components"]}, {origin["accession"]})

    def test_no_ytd_with_cross_filing_unit_tag_or_start(self):
        first = self.filing(2025, 1)
        self.add(first, REV, 40, start="2025-01-01")
        self.add(first, CFO, 10, start="2025-01-01")
        second = self.filing(2025, 2)
        self.add(second, REV, 100, start="2025-01-01")
        self.add(second, "Revenues", 40, start="2025-01-01", end="2025-03-31")
        self.add(second, CFO, 12, start="2025-01-01")
        self.add(second, CFO, 10, start="2025-01-01", end="2025-03-31", unit="EUR")
        self.add(second, PPE, 7, start="2025-01-01")
        self.add(second, PPE, 3, start="2025-01-02", end="2025-03-31")
        self.add(second, CASH, 111)
        packet = self.run_projection()
        q = packet["quarters"][-1]
        for key in ("cash_from_operations", "revenue", "capex"):
            self.assertIsNone(q[key])
        self.assertEqual(q["cash"], "111")
        self.assertIn("NON_USD_EXCLUDED", packet["gaps"])
        self.assertTrue(packet["origins"][q["source_ref"]]["unresolved"])

    def test_annual_minus_three_contiguous_quarters_only(self):
        f = self.filing(2025, 4)
        self.add(f, REV, 750, start="2025-01-01")
        for q, val in enumerate((100, 110, 120), start=1):
            start, end = bounds(2025, q)
            row = self.add(f, REV, val, start=start, end=end)
        self.assertEqual(self.run_projection()["quarters"][0]["revenue"], "420")
        row["start"] = "2025-07-02"
        self.assertIsNone(self.run_projection()["quarters"][0]["revenue"])

    def test_later_amendment_does_not_backdate_or_borrow_any_old_field(self):
        first = self.filing(2025, 1)
        self.add(first, REV, 95, start="2025-01-01")
        self.add(first, OPEX, 12, start="2025-01-01")
        revision = self.filing(2025, 1, amendment=True, accepted="2025-06-19T17:30:00Z")
        self.add(revision, REV, 99.25, start="2025-01-01")
        earlier = self.run_projection(received_at="2025-06-19T17:29:59Z")
        self.assertEqual(earlier["quarters"][0]["revenue"], "95")
        self.assertEqual(earlier["quarters"][0]["operating_income"], "12")
        current = self.run_projection()
        q = current["quarters"][0]
        self.assertEqual(q["revenue"], "99.25")
        self.assertIsNone(q["operating_income"])
        source = current["origins"][q["source_ref"]]
        self.assertTrue(source["amended"])
        self.assertEqual(len(source["revisions"]), 2)
        self.assertEqual(source["accession"], revision["accn"])
        self.assertEqual(source["available_at"], SEEN)
        self.filing(2025, 1, amendment=True, accepted="2025-09-19T15:00:00Z")
        self.assertIsNone(self.run_projection()["quarters"][0]["revenue"])

    def test_future_archive_and_mismatched_metadata_are_never_used(self):
        unseen = project(
            b"not received",
            b"invalid",
            symbol="TEST",
            received_at=SEEN,
            as_of="2026-11-08T18:59:59Z",
        )
        self.assertEqual(unseen["status"], "not_received")
        self.assertIsNone(unseen["facts_sha256"])
        self.assertFalse(unseen["quarters"] or unseen["origins"])
        f = self.filing(2025, 1)
        row = self.add(f, REV, 240, start="2025-01-01")
        row.update(filed="2025-04-29")
        self.assertEqual(self.run_projection()["quarters"], [])
        row.update(filed=f["filed"], accn="0000000001-22-654321")
        self.assertEqual(self.run_projection()["quarters"], [])
        row.update(accn=f["accn"])
        self.recent["acceptanceDateTime"][0] = "2025-04-30T16:00:00"
        self.assertIn("INVALID_FILING_CLOCK", self.run_projection()["gaps"])

    def test_symbols_companies_and_schema_are_checked(self):
        row = self.add(self.filing(2025, 1), REV, 25, start="2025-01-01")
        self.assertEqual(self.run_projection(symbol="TEST.A")["symbol"], "TEST.A")
        with self.assertRaisesRegex(ValueError, "SEC_SYMBOL_MISMATCH"):
            self.run_projection(symbol="TESTB")
        self.facts["cik"] = 8
        with self.assertRaisesRegex(ValueError, "SEC_CIK_MISMATCH"):
            self.run_projection()
        self.facts["cik"] = 7
        row["cik"] = "0000000008"
        with self.assertRaisesRegex(ValueError, "SEC_CIK_MISMATCH"):
            self.run_projection()
        self.recent["reportDate"].clear()
        with self.assertRaisesRegex(ValueError, "SEC_COLUMN_LENGTH"):
            self.run_projection()
        with self.assertRaisesRegex(ValueError, "SEC_JSON"):
            project(b'{"cik":1,"cik":7}', b"{}", symbol="TEST", received_at=SEEN, as_of=SEEN)

    def test_fiscal_off_cycle_and_53_week_boundaries(self):
        year = self.filing(2025, 4, end="2025-09-27")
        self.add(year, REV, 75, start="2025-06-22")
        following = self.filing(2026, 1, end="2025-12-27")
        self.add(following, REV, 90, start="2025-09-28", frame="CY2025Q4")
        prior = self.add(following, REV, 60, start="2024-09-29", end="2024-12-28")
        packet = self.run_projection()
        self.assertEqual([q["quarter"] for q in packet["quarters"]], ["2025Q4", "2026Q1"])
        self.assertEqual(packet["quarters"][-1]["growth_pct"], 50)
        self.assertEqual(packet["quarters"][-1]["prior_revenue"], "60")
        prior["end"] = "2025-09-27"
        self.assertIsNone(self.run_projection()["quarters"][-1]["prior_revenue"])

    def test_comparative_from_issuer_takes_precedence_without_rewriting_prior_filings(self):
        old = self.filing(2025, 1)
        self.add(old, REV, 80, start="2025-01-01")
        new = self.filing(2026, 1)
        self.add(new, REV, 125, start="2026-01-01")
        self.add(new, REV, 100, start="2025-01-01", end="2025-03-31")
        packet = self.run_projection()
        (q,) = packet["quarters"]
        self.assertEqual(q["prior_revenue"], "100")
        self.assertEqual(q["growth_pct"], 25)
        source = packet["origins"][q["source_ref"]]["fields"]["prior_revenue"]
        self.assertEqual(source["comparison"], "same_filing")
        self.assertEqual(source["components"][0]["accession"], new["accn"])
        self.assertIn("2025Q4.NONCONTIGUOUS_FISCAL", packet["gaps"])

    def test_late_prior_revision_cannot_restate_a_previously_disclosed_comparison(self):
        old = self.filing(2025, 1)
        self.add(old, REV, 80, start="2025-01-01")
        new = self.filing(2026, 1)
        self.add(new, REV, 125, start="2026-01-01")
        revised = self.filing(2025, 1, amendment=True, accepted="2026-05-28T18:00:00Z")
        self.add(revised, REV, 100, start="2025-01-01")
        packet = self.run_projection()
        self.assertIsNone(packet["quarters"][0]["prior_revenue"])
        self.assertIn("2026Q1.prior_revenue.LATER_COMPARISON_VERSION", packet["gaps"])

    def test_conflicting_duplicates_or_negative_outflow_are_not_resolved_by_order(self):
        f = self.filing(2025, 3)
        for val in (12, 12, 11):
            self.add(f, REV, val, start="2025-07-01")
        self.add(f, PPE, -4, start="2025-07-01")
        self.add(f, OPEX, -2.25, start="2025-07-01")
        self.add(f, "DebtCurrent", 19)
        result = self.run_projection()
        q = result["quarters"][0]
        self.assertIsNone(q["debt"])
        self.assertIsNone(q["revenue"])
        self.assertIsNone(q["capex"])
        self.assertEqual(q["operating_income"], "-2.25")
        self.assertIn("2025Q3.revenue.AMBIGUOUS_FACT", result["gaps"])
        self.assertIn("2025Q3.capex.NEGATIVE_CAPEX", result["gaps"])

    def test_annual_is_not_q4_and_missing_quarter_is_not_bridged(self):
        interim = self.filing(2025, 2)
        self.add(interim, REV, 220, start="2025-04-01")
        year = self.filing(2025, 4)
        self.add(year, REV, 943, start="2025-01-01")
        self.add(year, CASH, 0)
        packet = self.run_projection()
        self.assertEqual([q["quarter"] for q in packet["quarters"]], ["2025Q4"])
        self.assertIsNone(packet["quarters"][0]["revenue"])
        self.assertEqual(packet["quarters"][0]["cash"], "0")
        self.assertIn("2025Q3.NONCONTIGUOUS_FISCAL", packet["gaps"])

    def test_issuer_evidence_conflict_and_recorded_rename(self):
        self.facts["entityName"] = "Other Corporation"
        with self.assertRaisesRegex(ValueError, "SEC_NAME_MISMATCH"):
            self.run_projection()
        self.sub["formerNames"] = [{"name": "OTHER CORP."}]
        self.assertEqual(self.run_projection()["cik"], "0000000007")
        self.facts["symbol"] = "ANOTHER"
        with self.assertRaisesRegex(ValueError, "SEC_SYMBOL_MISMATCH"):
            self.run_projection()

    def test_conflicting_tag_and_disagreeing_cumulative_amounts_are_withheld(self):
        f = self.filing(2025, 2)
        self.add(f, REV, 10, start="2025-04-01")
        self.add(f, "Revenues", 11, start="2025-04-01")
        self.add(f, CFO, 15, start="2025-04-01")
        self.add(f, CFO, 20, start="2025-01-01")
        self.add(f, CFO, 8, start="2025-01-01", end="2025-03-31")
        q = self.run_projection()
        self.assertIn("2025Q2.revenue.CONFLICTING_TAGS", q["gaps"])
        self.assertIn("2025Q2.cash_from_operations.CONFLICTING_METHODS", q["gaps"])
        self.assertIsNone(q["quarters"][0]["revenue"])
        self.assertIsNone(q["quarters"][0]["cash_from_operations"])

    def test_preserves_exact_decimal_numbers_without_accepting_nonfinite_input(self):
        f = self.filing(2025, 1)
        self.add(f, REV, 1, start="2025-01-01")
        raw = canonical(self.facts).replace(b'"val":1', b'"val":123456789012345678.123456789012')
        q = project(canonical(self.sub), raw, symbol="TEST", as_of=SEEN, received_at=SEEN)
        self.assertEqual(q["quarters"][0]["revenue"], "123456789012345678.123456789012")
        invalid = canonical(self.facts).replace(b'"val":1', b'"val":NaN')
        with self.assertRaisesRegex(ValueError, "SEC_JSON"):
            project(canonical(self.sub), invalid, symbol="TEST", as_of=SEEN, received_at=SEEN)

    def test_accounting_clock_must_include_the_filing_day(self):
        f = self.filing(2025, 1, accepted="2025-05-01T22:30:00Z")
        self.recent["filingDate"][0] = "2025-05-02"
        self.add(f, REV, 1, start="2025-01-01", filed="2025-05-02")
        self.assertFalse(self.run_projection(received_at="2025-05-02T03:59:00Z")["quarters"])
        self.assertEqual(
            self.run_projection(received_at="2025-05-02T04:01:00Z")["quarters"][0]["revenue"], "1"
        )
