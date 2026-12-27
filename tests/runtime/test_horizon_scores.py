"""Synthetic paths only, with no fitted model or runtime ledger."""
import unittest

from trading_system.core import canonical
from trading_system.runtime.horizon_scores import factor_pairs, summarize


HORIZONS = (4, 6, 17)


def slot(minute="10:01", *, day="2026-12-21", symbol="ZZZ", horizons=HORIZONS, **kw):
    row = dict(
        at=f"{day}T{minute}:00-05:00", day=day, symbol=symbol, p_up=0.9, actual_bps=1, prior_p_up=0.4
    )
    row.update(kw)
    return [dict(row, horizon=h) for h in horizons]


class HorizonScoresTest(unittest.TestCase):
    def test_joint_grid_preserves_withheld_missing_halted_flat_and_neutral(self):
        cells = [slot(f"10:{i:02}") for i in range(7)]
        cells[0][0]["p_up"] = None
        cells[1][1]["actual_bps"] = None
        cells[2][2]["halted"] = True
        cells[3][2]["actual_bps"] = 0
        cells[4][0]["p_up"] = 0.5
        cells[5][1].update(actual_bps=-1, original_p_up=0.1)
        cells[6][1]["w6_p_up"] = 0.8
        rows = sum(cells, [])
        result = summarize(rows, horizons=HORIZONS)
        self.assertEqual(result, summarize(reversed(rows), horizons=HORIZONS))
        common = result["common"]
        expected = dict(
            planned=7,
            issued=6,
            stopped=1,
            labeled=5,
            missing_label=1,
            halted=1,
            halted_labeled=1,
            flat=1,
            probability_n=3,
            neutral=1,
            votes=2,
            coverage=3 / 7,
            issue_coverage=6 / 7,
        )
        self.assertEqual({k: common[k] for k in expected}, expected)
        six = common["horizons"]["6"]
        self.assertEqual((six["hits"], six["up"], six["up_votes"]), (1, 2, 2))
        self.assertEqual(result["horizons"]["6"]["probability_n"], 6)
        self.assertEqual(common["horizons"]["4"]["hits"], 2)
        self.assertEqual(common["paired"]["original"]["baseline_hits"], 1)
        self.assertEqual(common["paired"]["original"]["hits"], 0)
        self.assertEqual(common["paired"]["w6"]["probability_n"], 1)
        self.assertIsNone(six["half"]["se"])

    def test_daily_weighting_and_paired_loss_differences(self):
        rows = slot() + slot("10:03") + slot(day="2026-12-22", actual_bps=-1)
        result = summarize(rows, horizons=HORIZONS)
        half = result["common"]["horizons"]["17"]["half"]
        self.assertEqual(
            (half["probability_n"], half["days"], half["wins"], half["losses"]), (3, 2, 1, 1)
        )
        self.assertAlmostEqual(half["brier"], (0.01 + 0.81) / 2)
        self.assertAlmostEqual(half["gain"], -0.16)
        self.assertAlmostEqual(half["skill"], -0.64)
        self.assertAlmostEqual(half["se"], 0.40)
        self.assertIsNone(half["direction"])
        self.assertEqual([r["day"] for r in result["daily"]], ["2026-12-21", "2026-12-22"])
        self.assertEqual([r["common"]["horizons"]["6"]["direction"] for r in result["daily"]], [1, 0])

    def test_missing_control_or_prior_cannot_be_filled_from_other_symbols(self):
        a = slot(symbol="AAA", original_p_up=0.6)
        b = slot(symbol="BBB", prior_p_up=None, w6_p_up=0.3)
        a[2]["p_up"] = None
        result = summarize(a + b, horizons=HORIZONS)
        self.assertEqual(result["paired"]["original"]["probability_n"], 1)
        self.assertEqual(result["common"]["paired"]["original"]["probability_n"], 0)
        self.assertEqual(result["common"]["paired"]["w6"]["probability_n"], 1)
        for score in result["common"]["horizons"].values():
            self.assertIsNone(score["prior"]["gain"])
            self.assertEqual(score["half"]["probability_n"], 1)
        self.assertIsNone(summarize([], horizons=(6,))["common"]["coverage"])

    def test_exchange_close_determines_planned_set(self):
        for day, time in (("2026-12-21", "15:54"), ("2026-12-24", "12:54")):
            rows = slot(time, day=day)
            with self.assertRaisesRegex(ValueError, "HORIZON_ELIGIBILITY"):
                summarize(rows, horizons=HORIZONS)
            rows[-1]["eligible"] = False
            with self.assertRaisesRegex(ValueError, "HORIZON_OVERRUN"):
                summarize(rows, horizons=HORIZONS)
            rows[-1].update(p_up=None, actual_bps=None)
            result = summarize(rows, horizons=HORIZONS)
            self.assertEqual(result["horizons"]["6"]["issued"], 1)
            self.assertEqual(result["common"]["outside"], 1)
            self.assertEqual(result["common"]["stopped"], 0)
            self.assertIsNone(result["common"]["horizons"]["6"]["brier"])

    def test_reject_invalid_grid_and_moving_prior(self):
        cases = [
            (slot()[:-1], "GRID"),
            (slot() + [dict(slot()[0], at="2026-12-21T15:01:00Z")], "DUPLICATE"),
            (slot() + slot("10:03", prior_p_up=0.41), "PRIOR_CHANGED"),
            (slot(day="2026-12-20"), "CLOSED"),
            (slot(at="2026-12-22T10:01:00-05:00"), "CLOCK"),
            (slot(p_up=float("nan")), "PROBABILITY"),
            (slot(actual_bps=float("inf")), "LABEL"),
        ]
        for rows, code in cases:
            with self.subTest(code=code), self.assertRaisesRegex(ValueError, "HORIZON_" + code):
                summarize(rows, horizons=HORIZONS)
        for horizons in ((4, 17), (6, True), (6, 0), (6, 6)):
            with self.assertRaises(ValueError):
                summarize([], horizons=horizons)

    def test_factor_pair_has_its_own_comparable_rows(self):
        rows = [slot(f"10:0{i}", horizons=(17,), with_news=0.6, base=1)[0] for i in range(6)]
        rows[0]["with_news"] = None
        rows[1]["base"] = None
        rows[2]["actual_bps"] = 0
        rows[3]["halted"] = True
        rows[4]["with_news"] = 0.5
        pair = factor_pairs(rows, horizons=(17,), candidate="with_news", baseline="base")["17"]
        self.assertEqual(
            (pair["probability_n"], pair["votes"], pair["hits"], pair["baseline_hits"]), (2, 1, 1, 1)
        )
        self.assertEqual(
            (pair["planned"], pair["issued"], pair["baseline_issued"], pair["joint_issued"]), (6, 5, 5, 4)
        )
        self.assertEqual(pair["score_coverage"], 2 / 6)
        self.assertAlmostEqual(pair["gain"], -(0.25 + 0.16) / 2)
        self.assertIsNone(pair["skill"])
        canonical(pair)
