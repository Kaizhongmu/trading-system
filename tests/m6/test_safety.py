"""Scalar identities, empty evidence and slot clock boundaries only."""
import unittest

from trading_system.core import canonical, digest
from trading_system.safety import _counts, _coverage, _quality, _windows, diagnose, slot_block


def _trial(**changes):
    return dict(version="v", T16_gap_pp=10, T16_min_days=60, T17_windows=2, T17_t=-2,
                T18_missing_pct=1, T18_inclusive=True) | changes


def _inspect(rows, trial):
    return diagnose(part="PART2", daily=rows, candidate=trial,
                    verified_digest=digest(canonical(["PART2", rows, trial])))


def _windows_for(values, trial):
    return _windows(list(enumerate(values)), trial)


class SafetyChecks(unittest.TestCase):
    def test_pending_limits_are_never_implied_and_inputs_are_bound(self):
        report = _inspect([], None)
        self.assertIsNone(report["candidate_digest"])
        self.assertFalse(report["production_changed"] or report["cleared"] or report["released"])
        self.assertIsNone(_coverage([(0, 1)] * 120, None)["would_alert"])
        self.assertIsNone(_quality(0, (1, 1), None)["would_alert"])
        self.assertIsNone(_windows_for([-1, -2] * 10, None)["windows"][-1]["would_alert"])
        trial = _trial()
        pinned = _inspect([], trial)
        self.assertEqual(pinned["candidate_digest"], digest(canonical(trial)))
        self.assertIsNone(pinned["T16"]["would_alert"])
        for change in (dict(version="b"), dict(T17_windows=3)):
            with self.assertRaisesRegex(ValueError, "SAFETY_BINDING"):
                diagnose(part="PART2", daily=[], candidate=trial | change,
                         verified_digest=pinned["verified_digest"])

    def test_trial_must_be_explicit_and_in_range(self):
        for key in _trial():
            trial = _trial()
            del trial[key]
            with self.assertRaisesRegex(ValueError, "TRIAL_FIELDS"):
                _inspect([], trial)
        for trial in (_trial(version=" "), _trial(T16_gap_pp=4.99), _trial(T16_gap_pp=21),
                      _trial(T16_min_days=1), _trial(T17_windows=2.0), _trial(T17_windows=7),
                      _trial(T17_t=-1), _trial(T18_missing_pct=0.49), _trial(T18_missing_pct=6),
                      _trial(T18_missing_pct=True), _trial(T18_inclusive=1), _trial(approved=True)):
            with self.assertRaises(ValueError):
                _inspect([], trial)

    def test_coverage_counts_days_before_dropping_gaps_and_pools_counts(self):
        trial = _trial()
        short = [(0, 1000)] + [(0, 1)] * 59 + [None] * 60 + [(0, 0)]
        result = _coverage(short, trial)
        self.assertEqual((result["sessions"], result["mature_sessions"]), (120, 59))
        self.assertIsNone(result["would_alert"])
        boundary = [(0, 1)] * 59 + [(236, 236)]
        self.assertEqual(_coverage(boundary, trial)["coverage_pct"], 80)
        self.assertFalse(_coverage(boundary, trial)["would_alert"])
        self.assertTrue(_coverage(boundary + [(0, 1)], trial)["would_alert"])
        self.assertTrue(_coverage(boundary, _trial(T16_gap_pp=5))["would_alert"])

    def test_quality_denominator_and_equality_are_explicit(self):
        for invalid in ((True, 1), (-1, 1), (1, 0), (2, 1), (0, 1.0), [0], {}):
            with self.assertRaisesRegex(ValueError, "SAFETY_COUNTS"):
                _counts(invalid)
        for gap in (None, (0, 0)):
            result = _quality(0, gap, _trial())
            self.assertIsNone(result["missing_pct"])
            self.assertIsNone(result["would_alert"])
        self.assertTrue(_quality(0, (1, 100), _trial())["would_alert"])
        self.assertFalse(_quality(0, (1, 100), _trial(T18_inclusive=False))["would_alert"])
        self.assertFalse(_quality(0, (1, 101), _trial())["would_alert"])
        self.assertTrue(_quality(0, (1, 99), _trial())["would_alert"])

    def test_same_control_complete_disjoint_windows_and_strict_t(self):
        loss = [-1, -2] * 5
        partial = _windows_for(loss + loss[:9], _trial())
        self.assertEqual(partial["pending_sessions"], tuple(range(10, 19)))
        self.assertEqual(len(partial["windows"]), 1)
        self.assertFalse(partial["windows"][0]["would_alert"])
        full = _windows_for(loss * 2, _trial())["windows"]
        self.assertEqual([(w["start"], w["end"]) for w in full], [(0, 9), (10, 19)])
        self.assertTrue(full[-1]["would_alert"])
        # The S39 absolute-amplitude gate belongs only to shadow rollback.
        tiny = _windows_for([-0.001, -0.002] * 10, _trial())["windows"][-1]
        self.assertTrue(tiny["would_alert"])
        # Sample standard error equals half the absolute mean, exactly t=-2.
        for scale in ([-5, 1], [-0.0105, 0.0021]):
            boundary = _windows_for(loss + scale * 5, _trial())["windows"][-1]
            self.assertEqual(boundary["t"], -2)
            self.assertFalse(boundary["below"] or boundary["would_alert"])

    def test_gaps_and_zero_variance_never_complete_a_streak(self):
        loss = [-1, -2] * 5
        for middle, why in ((loss[:-1] + [None], "MISSING_PAIRS"), ([-1] * 10, "NO_STANDARD_ERROR")):
            result = _windows_for(loss + middle + loss, _trial())
            windows = result["windows"]
            self.assertEqual(windows[1]["reason"], why)
            self.assertIsNone(windows[1]["would_alert"])
            self.assertIsNone(windows[1]["below"])
            self.assertFalse(windows[-1]["would_alert"])

    def test_no_proxy_as_true_ofi_or_repeated_session(self):
        gaps = dict(market_beta=None, zero_prediction=None, ofi_only=None)
        row = dict(session_date="2026-11-27", ofi_mode="SIGNED_VOLUME_PROXY",
                   coverage90=None, quality=None, deltas=gaps)
        report = _inspect([row], _trial())
        self.assertEqual(set(report["T17"]), set(gaps))
        for branch in report["T17"].values():
            self.assertEqual(branch["missing_sessions"], (row["session_date"],))
            self.assertFalse(branch["windows"])
        with self.assertRaisesRegex(ValueError, "SAFETY_ORDER"):
            _inspect([row, row], _trial())
        with self.assertRaisesRegex(ValueError, "PROXY_AS_OFI"):
            _inspect([dict(row, deltas=dict(gaps, ofi_only=0))], _trial())
        with self.assertRaisesRegex(ValueError, "SAFETY_CONTROLS"):
            _inspect([dict(row, deltas={})], _trial())

    def test_no_part_two_comparator_in_part_one(self):
        controls = dict(zero_return=None, previous_volatility=None, market_beta=None)
        row = dict(session_date="2026-11-27", coverage90=None, quality=None, deltas=controls)
        for deltas in (controls, dict(controls, ofi_only=None)):
            rows = [dict(row, deltas=deltas)]
            args = dict(part="PART1", daily=rows, candidate=None,
                        verified_digest=digest(canonical(["PART1", rows, None])))
            if deltas is controls:
                self.assertEqual(set(diagnose(**args)["T17"]), set(controls))
            else:
                with self.assertRaisesRegex(ValueError, "SAFETY_CONTROLS"):
                    diagnose(**args)

    def test_required_source_faults_do_not_wait_for_a_daily_limit(self):
        t = "2026-11-27T12:54:00-05:00"
        ready = dict(status="READY", end=t, available_at=t)
        health = dict.fromkeys(("equity", "market", "sector"), ready)

        def probe(states, at=t):
            return slot_block(health=states, slot_end=t, at=at, slot_minutes=2)

        clean = probe(health, "2026-11-27T12:54:10-05:00")
        self.assertIsNone(clean["affected_scope"])
        self.assertFalse(clean["production_changed"] or clean["cleared"])
        self.assertEqual(probe(health, "2026-11-27T12:54:10.000001-05:00")["reason_codes"],
                         ("LATENCY", "STOP"))
        for source, scope in (("market", "ALL"), ("sector", "ALL"), ("equity", "INSTRUMENT")):
            missing = {k: v for k, v in health.items() if k != source}
            self.assertEqual(probe(missing)["affected_scope"], scope)
            self.assertEqual(probe(missing)["reason_codes"], (source + "_UNAVAILABLE",))
            stale = dict(ready, end="2026-11-27T12:52:00-05:00")
            self.assertEqual(probe({**missing, source: stale})["reason_codes"], (source + "_STALE",))
        all_down = probe(None)
        self.assertEqual(all_down["affected_scope"], "ALL")
        self.assertEqual(all_down["instrument_reasons"], ("equity_UNAVAILABLE",))
        self.assertNotIn("equity_UNAVAILABLE", all_down["reason_codes"])
