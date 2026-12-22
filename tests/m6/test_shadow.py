"""Isolated clock, set and no-evidence checks. No sample ledger or performance."""
from datetime import timedelta
import unittest

from trading_system.shadow import (
    _FIRST, _controls, _difference, _index, _leg, _paired, _safe, _timeline, _true_ofi, assess,
)


class ShadowBoundaries(unittest.TestCase):
    def test_unverified_inputs_do_not_reach_scoring(self):
        with self.assertRaisesRegex(ValueError, "SHADOW_BINDING"):
            assess(plan={}, ledger=[], sessions=[], as_of=None, verified_digest=None)

    def test_stable_version_cannot_drift_or_be_self(self):
        control = dict(mode="STABLE", version="a")
        link = dict(version="a", audit_ref="r", shadow_run_id="k")
        self.assertEqual(_controls("PART1", "b", control, {"stable": link}), ("stable",))
        with self.assertRaisesRegex(ValueError, "STABLE_VERSION"):
            _controls("PART2", "b", control, {"stable": dict(link, version="c")})
        with self.assertRaisesRegex(ValueError, "SHADOW_SELF_COMPARISON"):
            _controls("PART1", "a", control, {"stable": link})

    def test_first_release_needs_three_separate_comparators(self):
        self.assertEqual(set(_FIRST["PART1"]), {"zero_return", "previous_volatility", "market_beta"})
        self.assertEqual(set(_FIRST["PART2"]), {"zero_prediction", "market_beta", "ofi_only"})
        control = dict(mode="FIRST_RELEASE", safe_mode="NO_PREDICTION", baseline_set_ref="r")
        for part in _FIRST:
            links = {k: dict(version=k, audit_ref=k, shadow_run_id=k) for k in _FIRST[part]}
            self.assertEqual(_controls(part, "a", control, links), _FIRST[part])
            with self.assertRaisesRegex(ValueError, "FIRST_CONTROLS"):
                _controls(part, "a", control, dict(links, g_equal_one=None))
            with self.assertRaisesRegex(ValueError, "FIRST_CONTROLS"):
                _controls(part, "a", control, {"market_beta": None})
            with self.assertRaisesRegex(ValueError, "SHADOW_REPORT_ID"):
                _controls(part, "a", control, dict.fromkeys(links, links["market_beta"]))

    def test_no_proxy_or_score_for_safe_mode(self):
        for mode in ("MISSING", "SIGNED_VOLUME_PROXY"):
            self.assertFalse(_true_ofi(mode, False))
            with self.assertRaisesRegex(ValueError, "PROXY_AS_OFI"):
                _true_ofi(mode, True)
        self.assertTrue(_true_ofi("TRUE_OFI", True))
        receipt = dict(kind="NO_PREDICTION", input_snapshot_ref="a", receipt_ref="b")
        _safe(receipt, "a")
        for invalid in (None, dict(receipt, input_snapshot_ref="b"),
                        dict(receipt, log_score_nats_day=None)):
            with self.assertRaisesRegex(ValueError, "SHADOW_SAFE_MODE"):
                _safe(invalid, "a")

    def test_separate_legs_do_not_round_across_s39_amplitude(self):
        # Cancellation at the exact threshold and each side, before float output.
        for correction, expected in ((-2.8e-19, False), (-2.9e-19, False), (-2.7e-19, True)):
            differences = [_difference(-0.003, 2.8e-19), _difference(-0.007, correction)] * 5
            scores, alarm, _, _ = _paired(enumerate(differences), no_ofi=False)
            self.assertLess(scores["t"], -2)
            self.assertEqual(scores["rollback_alarm"], expected)
            self.assertEqual(alarm, expected)

    def test_missing_days_never_form_a_window_or_test(self):
        gaps = [(d, None) for d in range(11)]
        for no_ofi in (True, False):
            scores, alarm, window, missing = _paired(gaps, no_ofi=no_ofi)
            self.assertFalse(alarm or window)
            self.assertEqual(missing, list(range(11)))
            self.assertEqual(scores["status"], "UNAVAILABLE")
            self.assertEqual(scores["reason"] == "TRUE_OFI_UNAVAILABLE", no_ofi)

    def test_same_day_replay_wrong_plan_and_reused_evidence(self):
        keys = dict(session_date="a", plan_digest="p", input_snapshot_ref="i",
                    sample_set_ref="s", evaluation_ref="e")
        with self.assertRaisesRegex(ValueError, "REUSED_EVALUATION"):
            _index({"a","b"}, [keys, dict(keys, session_date="b", input_snapshot_ref="i2",
                                          sample_set_ref="s2")], "p")
        for bad, reason in ((keys, "SHADOW_DAY"), (dict(keys, session_date="c"), "SHADOW_DAY"),
                            (dict(keys, session_date="b", plan_digest="x"), "SHADOW_PLAN"),
                            (dict(keys, session_date="b"), "REUSED_SESSION")):
            with self.assertRaisesRegex(ValueError, reason):
                _index({"a", "b"}, [keys, bad], "p")

    def test_different_version_input_or_mask_rejected_before_scores(self):
        keys = dict(version="v", input_snapshot_ref="a", sample_set_ref="b")
        for field in keys:
            with self.assertRaisesRegex(ValueError, "SHADOW_PAIR"):
                _leg(dict(keys, **{field: "x"}), "v", keys, None, None, None, None, None)

    def test_precommit_maturity_and_availability_clocks(self):
        # Relative ordered boundaries, not an exchange calendar or actual observations.
        args = dict(locked=0, first=1, last=2, opening=3, close=6,
                    outcome=6, mature=7, available=8, cutoff=8, part="PART1")
        _timeline(**args)
        clock = {k:timedelta(minutes=v) for k,v in args.items() if k != "part"}
        clock.update(first=timedelta(minutes=4), last=timedelta(minutes=4, seconds=10),
                     close=timedelta(minutes=10), outcome=timedelta(minutes=10),
                     mature=timedelta(minutes=10), available=timedelta(minutes=10),
                     cutoff=timedelta(minutes=10), part="PART2")
        _timeline(**clock)
        tick = timedelta(microseconds=1)
        for change in (dict(last=clock["last"] + tick), dict(first=clock["first"] - tick),
                       dict(last=clock["close"] - tick), dict(outcome=clock["outcome"] - tick)):
            with self.assertRaisesRegex(ValueError, "SHADOW_GRID"):
                _timeline(**dict(clock, **change))
        for changes in ({"locked": 1}, {"opening": 2}, {"last": 6}, {"outcome": 7},
                        {"mature": 5}, {"available": 6}, {"cutoff": 7}, {"part": "PART2"}):
            with self.assertRaisesRegex(ValueError, "SHADOW_(CLOCK|ISSUE)"):
                _timeline(**dict(args, **changes))
