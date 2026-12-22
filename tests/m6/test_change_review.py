"""Change gate boundaries only. No approval, portfolio, scores or deployment."""
import unittest
from unittest.mock import patch

from trading_system.change_review import (
    _WEIGHTS, _artifacts, _day, _duration, _effective, _regression, _rollback,
    _single, _versions, _weights, _winner, _calendar_scope, _part2_gate, preflight,
)
from trading_system.core import instant


class ChangeReviewBoundaries(unittest.TestCase):
    def test_no_proof_no_preflight(self):
        with self.assertRaisesRegex(ValueError, "CHANGE_BINDING"):
            preflight(change={}, manifest={}, sessions=[], as_of="", verified_digest=None)
        for kind in ("model", "weights", "rollback"):
            with self.assertRaisesRegex(ValueError, "CHANGE_EVIDENCE"):
                _artifacts(dict(kind=kind), {}, {}, "", None)

    def test_unit_gate_reuses_m3_and_only_accepts_verified_fallback_without_win(self):
        training = dict(disposition="PROPOSE_SHADOW", g=dict(mode="LOOKUP"))
        pin = dict(training=training, family={}, verified_digest="p")
        report = dict(blockers=(), comparisons=dict(g_equal_one=False))
        with patch("trading_system.change_review.inspect_candidate", return_value=report) as check:
            with self.assertRaisesRegex(ValueError, "OOS_UNIT_GATE"):
                _part2_gate({}, pin, None)
            check.assert_called_once_with(training, {}, family={}, verified_digest="p", t22=None)
            training["g"] = dict(mode="FALLBACK", value=1)
            _part2_gate({}, pin, None)
            training["g"]["value"] = 2
            with self.assertRaisesRegex(ValueError, "OOS_FALLBACK"):
                _part2_gate({}, pin, None)
            report["blockers"] = ("ofi_only",)
            with self.assertRaisesRegex(ValueError, "OOS_TRAINING"):
                _part2_gate({}, pin, None)

    def test_claim_cannot_exceed_completed_sessions_in_test_window(self):
        day = "2026-11-27"
        end = day + "T13:00:00-05:00"
        rows = [dict(session_type="early_close", close_at=end)]
        with patch("trading_system.change_review.trading_days", return_value=(day,)):
            _calendar_scope(day, day, 1, rows, instant(end))
            with self.assertRaisesRegex(ValueError, "OOS_CALENDAR"):
                _calendar_scope(day, day, 60, rows, instant(end))
            with self.assertRaisesRegex(ValueError, "OOS_CALENDAR"):
                _calendar_scope(day, day, 1, rows, instant(day + "T12:59:59-05:00"))

    def test_no_batch_even_when_versions_match(self):
        _single(["x@1"], "x@1")
        for refs in ([], "x@1", ["x@2"], ["x@1", "x@1"], ["x@1", "y@1"]):
            with self.assertRaisesRegex(ValueError, "SINGLE_CHANGE"):
                _single(refs, "x@1")

    def test_preview_and_rejection_are_never_release_requests(self):
        for decision in ("preview", "pending", "rejected"):
            with self.assertRaisesRegex(ValueError, "CHANGE_SCOPE"):
                _versions(dict(kind="weights", decision=decision), None, None)

    def test_six_fractions_exactly_one(self):
        values = dict.fromkeys(_WEIGHTS, 0)
        values.update(barrier=0.7, demand_fit=0.2, growth=0.1)
        _weights(values)
        for invalid in ({}, dict(values, growth=0.1000000000000001),
                        dict(values, growth=True), dict(values, x=0),
                        dict(values, growth=-0.1, maturity=0.2)):
            with self.assertRaises(ValueError):
                _weights(invalid)

    def test_next_open_session_brackets_et_decision_including_closed_days(self):
        self.assertEqual(_day(instant("2000-01-02T01:00:00Z")), "2000-01-01")
        for d in (4, 5, 6):
            _effective("weights", d, 4, 7)
        for d in (3, 7, 8):
            with self.assertRaises(ValueError):
                _effective("weights", d, 4, 7)
        with self.assertRaisesRegex(ValueError, "BACKDATED_CHANGE"):
            _effective("rollback", 8, 4, 7)

    def test_regression_must_have_run_against_exact_pair(self):
        for previous, proposed, count, failed in (
            ("a", "c", 1, 0), ("x", "b", 1, 0), ("a", "b", 0, 0),
            ("a", "b", True, 0), ("a", "b", 1, False), ("a", "b", 1, 1)
        ):
            with self.assertRaisesRegex(ValueError, "CHANGE_REGRESSION"):
                _regression(dict(previous_version=previous, candidate_version=proposed,
                                 tests=count, failures=failed), "a", "b")

    def test_duration_is_neither_a_win_nor_a_substitute_for_approval(self):
        _duration(10, True, False)
        for args in ((9, True, False), (10, False, False), (60, True, True), (10.0, True, False)):
            with self.assertRaisesRegex(ValueError, "SHADOW_DURATION"):
                _duration(*args)
        with self.assertRaisesRegex(ValueError, "SHADOW_WIN"):
            _winner(dict(shadow_action="CONTINUE", paired_scores=dict(status="UNAVAILABLE")), {})

    def test_rollback_cannot_substitute_candidate_or_skip_existing_stable_target(self):
        keys = dict(from_version="a", target_ref="x", target_version="b",
                    recovery_test_ref="r", registry_ref="k", last_stable_ref="y")
        for bad in (dict(keys, mode="STABLE"), dict(keys, mode="NO_PREDICTION"),
                    dict(keys, mode="STABLE", target_version="c")):
            with self.assertRaisesRegex(ValueError, "ROLLBACK_"):
                _rollback(bad, dict(version="a"), dict(ref="x", version="b"))
