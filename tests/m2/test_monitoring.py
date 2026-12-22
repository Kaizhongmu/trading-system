"""Scalar identities, coverage limits and negative audit probes only."""
import unittest

from trading_system import monitoring as m
from trading_system.core import canonical, digest


class MonitoringTests(unittest.TestCase):
    def test_pearson_support_and_degeneracy(self):
        x = (-1, 1) * 10
        self.assertIsNone(m._pearson(list(zip(x[:-1], x))))
        self.assertIsNone(m._pearson(list(zip(x, [0] * 20))))
        self.assertIsNone(m._pearson([(0.1, v) for v in x]))
        self.assertAlmostEqual(m._pearson([(v, -v) for v in x]), -1)
        self.assertAlmostEqual(m._pearson(list(zip(x, (-1, -1, 1, 1) * 5))), 0)

    def test_exclusions_and_duplicate_identity(self):
        marker = dict(company_id="excluded", membership="regular", score_state="PROVISIONAL")
        self.assertEqual(m._daily([marker]), ({"residual": (0, None), "error": (0, None)}, 1))
        for bad in ([marker, marker], [dict(marker, membership="start")],
                    [dict(marker, score_state="UNREVIEWED")]):
            with self.assertRaises(ValueError):
                m._daily(bad)

    def test_rolling_coverage_and_weighting(self):
        values = [(20, 1)] * 15 + [(20, -1)] * 30 + [(20, None)] * 15
        weights = [2] * 15 + [1] * 45
        full = m._rolling(values, weights)
        self.assertEqual(full["valid_days"], 45)
        self.assertEqual(full["correlation"], 0)
        self.assertIsNone(full["company_counts"][-1])
        self.assertEqual(full["pair_counts"][-1], 20)
        self.assertIsNone(full["fdr_q"])
        self.assertIsNone(full["exceeds"])
        self.assertIsNone(m._rolling(values[:-1], weights[:-1])["correlation"])
        self.assertIsNone(m._rolling(values[1:] + [(19, None)], weights)["correlation"])
        with self.assertRaisesRegex(ValueError, "DAY_WEIGHT"):
            m._rolling(values, weights[:-1])

    def test_step_up_bound_ties_and_named_method(self):
        # Arithmetic probes of reverse cumulative minima, no estimated probabilities.
        probs = dict(a=0.05, b=0.01, c=0.05, d=1)
        q = m.adjusted_q(tuple(probs), probs, method="BH")
        self.assertAlmostEqual(q["b"], 0.04)
        self.assertAlmostEqual(q["a"], 0.2 / 3)
        self.assertEqual(q["a"], q["c"])
        self.assertEqual(q["d"], 1)
        by = m.adjusted_q(tuple(probs), probs, method="BY")
        self.assertAlmostEqual(by["b"], q["b"] * (1 + 1/2 + 1/3 + 1/4))
        self.assertEqual(by["d"], 1)

    def test_incomplete_or_invalid_family(self):
        for keys in ((), ("a", "a"), ("a", "b"), ("b",)):
            with self.assertRaises(ValueError):
                m.adjusted_q(keys, {"a": 0}, method="BH")
        for value in (None, True, -0.1, 1.1, float("nan")):
            with self.assertRaises(ValueError):
                m.adjusted_q(("a",), {"a": value}, method="BH")
        with self.assertRaises(ValueError):
            m.adjusted_q(("a",), {"a": 0}, method=None)

    def test_future_audit_and_wrong_binding(self):
        report = {"as_of": "2026-11-27T13:00:00-05:00"}
        family = dict(report_hash=digest(canonical(report)),
                      available_at="2026-11-27T13:00:01-05:00")
        for sha, reason in (("invalid", "TEST_BINDING"), (digest(canonical(family)), "TEST_CLOCK")):
            with self.assertRaisesRegex(ValueError, reason):
                m.assess(report, family=family, approved_family_hash=sha, as_of=report["as_of"])

    def test_channel_mapping_and_no_weight_change(self):
        # Scalar endpoints only. No observations or result of an empirical test.
        clock = "2026-11-27T13:00:00-05:00"
        report = dict(as_of=clock, residual=m._rolling([(20, -1)] * 60, [1] * 60),
                      error=m._rolling([(20, 0)] * 60, [1] * 60))
        family = dict(report_hash=digest(canonical(report)), available_at=clock, method="BH",
                      hypotheses=["a", "b"], p_values={"a": 0, "b": 1},
                      channel_ids=dict(residual="b", error="a"))
        result = m.assess(report, family=family, approved_family_hash=digest(canonical(family)),
                          as_of=clock)
        self.assertTrue(result["residual"]["exceeds"])
        self.assertEqual(result["residual"]["fdr_q"], 1)
        self.assertFalse(result["error"]["exceeds"])
        self.assertEqual(result["error"]["fdr_q"], 0)
        self.assertNotIn("multiplier", result)
        self.assertIsNone(report["error"]["exceeds"])

    def test_c03_calendar_missing_day_and_future_material(self):
        d = "2026-11-27"
        session = dict(exchange="NYSE", session_date=d, session_type="early_close",
                       time_zone="America/New_York", previous_session="2026-11-25",
                       next_session="2026-11-30", open_at=d + "T09:30:00-05:00",
                       close_at=d + "T13:00:00-05:00", calendar_source_ref="C03",
                       calendar_version="v1", available_at=d + "T09:30:00-05:00")
        kwargs = dict(sessions=[session], basis_ref="clock", as_of=session["close_at"])
        report = m.monitor_window({}, approved={d: (None, 1)}, **kwargs)
        self.assertEqual(report["excluded_scores"], (None,))
        for key in m.CHANNELS:
            self.assertIsNone(report[key]["correlation"])
            self.assertEqual(report[key]["valid_days"], 0)
        pending = dict(session_date=d, basis_ref="clock", score_known_at=session["open_at"],
                       prediction_at=session["open_at"], target_start_at=session["open_at"],
                       target_end_at=session["close_at"], matured_at=session["close_at"],
                       available_at=d + "T13:00:01-05:00")
        with self.assertRaisesRegex(ValueError, "MONITOR_CLOCK"):
            m.monitor_window({d: pending}, approved={d: (digest(canonical(pending)), 1)}, **kwargs)
