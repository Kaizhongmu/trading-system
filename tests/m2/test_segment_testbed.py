"""Time ordering and return-decomposition tests without market files."""
from copy import deepcopy
from math import exp
from statistics import mean
import unittest

from test_segment_research import DAYS, bar, inputs
from trading_system.segment_testbed import _one, _summary


def experiment():
    setup = inputs("ab")
    dates = [*DAYS, "2026-03-31", "2026-04-01", "2026-04-02"]
    bars = setup["bars"]
    for s, prices in bars.items():
        prices[dates[-3]] = bar(1., 1.)
        prices[dates[-2]] = bar(exp(.0005), exp(.0008))
    return dict(bars=bars, groups=setup["groups"], market=setup["market"], sectors=setup["sectors"],
                calendar_available_at=setup["calendar_available_at"], dates=dates, i=23)


class SegmentTestbed(unittest.TestCase):
    def test_no_contemporaneous_factor_or_label_in_estimation(self):
        args = experiment()
        expected = _one(**args)
        day = args["dates"][23]
        self.assertEqual(expected["through"], DAYS[-1])
        self.assertEqual(expected["embargo"], args["dates"][22])
        self.assertEqual(expected["day"], day)
        a = expected["labels"]["a"]
        self.assertAlmostEqual(a["raw_on"], 5.)
        self.assertAlmostEqual(a["intraday"], 3.)
        self.assertAlmostEqual(a["residual_on"],
                               5*(1-expected["parameters"]["a"]["beta_market"]
                                  -expected["parameters"]["a"]["beta_sector"]))
        for s in ("M", "S", "a"):
            changed = deepcopy(args)
            changed["bars"][s][day] = bar(exp(.001), exp(.002))
            result = _one(**changed)
            self.assertEqual(result["parameters"], expected["parameters"])
            self.assertNotEqual(result["labels"]["a"]["residual_on"], a["residual_on"])
            self.assertEqual(result["labels"]["a"]["intraday"] == a["intraday"], s != "a")
        for prices in args["bars"].values():
            prices[args["dates"][-1]] = None
        self.assertEqual(_one(**args), expected)

    def test_only_previous_to_open_changes(self):
        args = experiment()
        before = _one(**args)
        args["bars"]["a"][before["embargo"]] = bar(1., exp(.0002))
        after = _one(**args)
        self.assertEqual(before["parameters"], after["parameters"])
        self.assertAlmostEqual(after["labels"]["a"]["raw_on"], 3.)
        self.assertEqual(before["labels"]["a"]["intraday"], after["labels"]["a"]["intraday"])
        self.assertEqual(before["labels"]["b"], after["labels"]["b"])
        with self.assertRaisesRegex(ValueError, "SEGMENT_WINDOW"):
            _one(**dict(args, i=22))

    def test_no_intraday_density_and_score_direction(self):
        row = _one(**experiment())
        result = _summary([row])
        self.assertEqual(result["observations"], 2)
        self.assertEqual(set(result["intraday"]), {"shrunk", "zero"})
        for s, label in row["labels"].items():
            sigma = row["parameters"][s]["sigma_on_bps"]
            self.assertAlmostEqual(label["residual_log_gain"],
                                   (label["residual_on"]**2-label["residual_on_error"]**2)/(2*sigma**2))
        self.assertAlmostEqual(result["intraday"]["zero"]["daily_mae_bps"], 3.)
        self.assertAlmostEqual(result["residual_on"]["daily_mean_log_gain_nats"],
                               mean(l["residual_log_gain"] for l in row["labels"].values()))


if __name__ == "__main__":
    unittest.main()
