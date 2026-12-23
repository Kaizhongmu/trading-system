"""Boundary arithmetic and content binding only. No stored issuer data or prices."""
from copy import deepcopy
from fractions import Fraction
from unittest import TestCase

from trading_system import replay_filings as filing, replay_financials as fiscal
from trading_system.core import canonical, digest, instant
from trading_system.research_scores import rule40


class ArchiveLimits(TestCase):
    checked = "2025-02-03T20:00:00Z"
    wire = "2025-02-03T09:00:00Z"

    def test_batch_start_never_substitutes_for_complete_version(self):
        batch, receipt = "2025-02-03T08:00:00Z", "2025-02-03T11:10:00Z"
        t = filing._clock(receipt, batch, self.wire, self.checked)
        self.assertEqual(instant(t), instant(receipt))
        self.assertEqual(filing._clock(receipt, batch, None, self.checked), receipt)
        for a, b, c in [(batch,receipt,self.checked),(receipt,batch,batch)]:
            with self.assertRaisesRegex(ValueError, "ARCHIVE_CLOCK"):
                filing._clock(a,b,self.wire,c)

    def test_precision_upper_bound(self):
        e = filing._clock(self.wire, self.wire, self.wire, self.checked)
        self.assertEqual(instant(e), instant("2025-02-03T09:01:00Z"))
        with self.assertRaisesRegex(ValueError, "WIRE_MINUTE"):
            filing._clock(self.wire,self.wire,"2025-02-03T10:00:01Z",self.checked)
        with self.assertRaisesRegex(ValueError, "WIRE_NOT_OBSERVED"):
            filing._clock(self.wire,self.wire,self.wire,"2025-02-03T09:00:59Z")

    def test_bound_window(self):
        # Isolate the calendar filter from network, ratings and archive intake.
        ix = filing._Index([], self.checked)
        end = "2025-02-03T10:00:00Z"
        def observation(i, when, release):
            return dict(ref=i, available_at=when, published_at=release, issuer=i,
                        facts=[], material=i, reviewed=release is not None, quarter=None)
        ix._archive = [observation(0, end, None),
                       observation(1, end, "2025-02-03T08:59:00Z"),
                       observation(2, end, self.wire),
                       observation(3, "2025-02-03T10:00:00.000001Z", self.wire)]
        result = ix.window(self.wire, end)
        self.assertEqual(result["untimed"], [0])
        self.assertEqual(result["earlier_release"], [1])
        self.assertEqual([v["ref"] for v in result["matches"]], [2])
        self.assertEqual(result["approved_events"], [])
        ix._archive[-1]["facts"].append("unavailable")
        self.assertEqual(ix.window(self.wire,end), result)
        with self.assertRaisesRegex(ValueError, "INVERTED_NEWS_CLOCK"):
            ix.window(end,self.wire)

    def test_cannot_use_offline_inputs_as_an_actual_receipt(self):
        day_pin = digest(canonical([]))
        payload = canonical(dict(mode="live", rows=[], checked_at=self.checked,
                                 calendar=day_pin, evidence=day_pin))
        for body, error in [(payload,"ARCHIVE_SCOPE"),(payload+b" ","FILING_PINS")]:
            with self.assertRaisesRegex(ValueError, error):
                filing.run(body, packet_pin=digest(payload), days=[], calendar_pin=day_pin,
                           as_of=self.checked)


class QuarterlyBindings(TestCase):
    def test_sixth_component_exact_boundaries(self):
        for pct, expected in ((0,1),(20,2),(40,3),(60,4),(61,5)):
            score, band = rule40(dict(revenue=["25"]*4, operating_income=[str(pct),"0","0","0"],
                                      prior_revenue=["100"]))
            self.assertEqual(score, Fraction(pct))
            self.assertEqual(band, expected)

    def test_reference_and_column_are_both_bound(self):
        b = "r | 2.5 | 2\nx | 1"
        self.assertEqual(fiscal.number("r | $ | 1,250 | 2", (0,0,"r")), "1250")
        for cell in [(-1,0,"r"), (1,0,"r"), (0,-1,"r"), (0,3,"r"), (0,True,"r")]:
            with self.assertRaises(ValueError):
                fiscal.number(b,cell)
        for raw in ["2%","X","—","1e1","02,1"]:
            with self.assertRaisesRegex(ValueError, "EXHIBIT_AMOUNT"):
                fiscal.number("r | "+raw, (0,0,"r"))
        p = digest(b.encode())
        exhibit = dict(text_hash=p, text=b, text_status="read")
        claim = dict(text_hash=p, unit="USD million", period_end="2024-12-31",
                     fields=dict(revenue=[0,0,"r"], operating_income=[1,0,"x"],
                                 prior_revenue=[0,1,"r"]),
                     wire_amounts=dict(revenue="2.5", operating_income="1", prior_revenue="2"))
        self.assertEqual(fiscal.compare(claim,exhibit)["proof"], digest(canonical(claim)))
        for x in [dict(exhibit,text=b+" "), dict(exhibit,text_status="unavailable")]:
            with self.assertRaisesRegex(ValueError, "QUARTER_EDITION"):
                fiscal.compare(claim,x)
        claim["fields"]["prior_revenue"][1] = 0
        with self.assertRaisesRegex(ValueError, "QUARTER_FIELDS"):
            fiscal.compare(claim,exhibit)
        claim["fields"]["prior_revenue"][1] = 1
        claim["wire_amounts"]["operating_income"] = "0"
        with self.assertRaisesRegex(ValueError, "WIRE_COMPARISON"):
            fiscal.compare(claim,exhibit)

    def test_no_gap_fill_or_mixed_units(self):
        seq = self._quarters()
        self.assertIsNone(fiscal.component(seq[1:]))
        self.assertIsNone(fiscal.component(seq[:3]+[dict(seq[3],period=4)]))
        seq[-1]["unit"] = "USD thousand"
        with self.assertRaisesRegex(ValueError, "MIXED_UNITS"):
            fiscal.component(seq)

    @staticmethod
    def _quarters():
        return [dict(unit="USD million",period=i,end=str(i),bridge=None,proof=str(i),
                     values=dict(revenue="25",prior_revenue="25",operating_income="2"))
                for i in range(4)]

    def test_later_presentation_does_not_rewrite_or_double_count(self):
        seq = self._quarters()
        first = fiscal.component(seq)
        bridge = [dict(end=str(i),comparison=["2","1","3"] if i==0 else ["1","1","2"])
                  for i in range(4)]
        changed = deepcopy(seq)
        changed[-1]["bridge"] = bridge
        now = fiscal.component(changed)
        self.assertEqual(first, fiscal.component(seq))
        self.assertEqual(now["as_presented_pct"], 9)
        self.assertEqual(now["original_pct"], 8)
        self.assertEqual(now["sensitivity"]["before_pct"], 5)
        self.assertFalse(now["precision_eligible"])
        self.assertIsNone(now["rank"])
        bridge[0]["comparison"] = ["1","3","4"]
        with self.assertRaisesRegex(ValueError, "BRIDGE_BASE"):
            fiscal.component(changed)
        bridge[0]["end"] = "4"
        with self.assertRaisesRegex(ValueError, "BRIDGE_ORDER"):
            fiscal.component(changed)
