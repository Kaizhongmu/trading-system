"""Clock and opaque receipt boundaries. No business runs or received approvals."""
import unittest
from unittest.mock import patch

from trading_system.core import digest, canonical
from trading_system.operations import account_usage, fault_state, latency_summary, plan_night


def _pin(*args):
    return digest(canonical(args))


def _task(**kw):
    base = dict(task_id="a", owner_role="o", action="defer", input_versions=[], depends_on=[],
                priority=0, ready_at=None, deadline="2000-01-02T00:14:00-05:00",
                timeout_ms=900000, attempt=1, retry_limit=1, budget_ref="e",
                batch_night="2000-01-01", usage_window="w", usage_percent=1,
                usage_scope="account", cpu_core_hours=2, error_ref=None, notified_at=None)
    return {**base, **kw}


def _usage(*rows):
    return account_usage(receipts=rows, verified_digest=_pin(rows))


def _incident(**kw):
    data = dict(incident_id="i", scope="all", affected_refs=["a"], reason_codes=["b"],
                detected_at="2000-01-01T00:00:00Z", notified_at=None, last_valid_at=None,
                state="circuit_open", was_tripped=True, latency_ms=None,
                recovery_ref=None, mu_approval_ref=None)
    return {**data, **kw}


def _fault(rows, refs):
    now = "2000-01-01T00:01:00Z"
    return fault_state(incidents=rows, clearances=refs, as_of=now,
                       verified_digest=_pin(rows, refs, now))


class Receipts(unittest.TestCase):
    def test_cross_midnight_count_once_and_account_is_not_attribution(self):
        one, two = _task(), _task(attempt=2, action="complete")
        report = _usage(one, one, two)
        self.assertEqual(report["attempts"], 2)
        self.assertTrue(report["nights"]["2000-01-01"]["cpu_limit_reached"])
        self.assertEqual(report["milestone"]["cpu_core_hours"], 4)
        self.assertFalse(report["milestone"]["cpu_limit_reached"])
        self.assertIsNone(report["milestone"]["usage_percent"])
        self.assertFalse(report["resumed"])
        self.assertIsNone(_usage()["milestone"]["cpu_core_hours"])
        self.assertEqual(_usage(_task(usage_scope="attributable"))["milestone"]["usage_percent"], 1)

    def test_retry_must_not_restart_clock_or_reassign_the_batch(self):
        for overrides in (dict(batch_night="2000-01-02"), dict(deadline="2000-01-02T00:15:00-05:00"),
                          dict(timeout_ms=1), dict(input_versions=["x"]), dict(retry_limit=0),
                          dict(depends_on=["x"])):
            with self.assertRaises(ValueError):
                _usage(_task(), _task(attempt=2, **overrides))
        with self.assertRaises(ValueError):
            _usage(_task(), _task(cpu_core_hours=0))
        with self.assertRaises(ValueError):
            _usage(_task(action="complete"), _task(attempt=2))
        with self.assertRaises(ValueError):
            account_usage(receipts=[_task()], verified_digest=_pin([]))

    def test_per_window_attribution_including_retry_and_unassigned(self):
        a = _task(usage_scope="attributable", usage_window="w1", usage_percent=0.1)
        b = dict(a, attempt=2, usage_percent=0.2)
        self.assertEqual(_usage(a, b)["milestone"]["usage_percent"], 0.3)
        split = _usage(a, dict(b, usage_window="w2"))
        for scope in (split["milestone"], split["nights"]["2000-01-01"]):
            self.assertIsNone(scope["usage_percent"])
            self.assertEqual(scope["usage_by_window"], {"w1": 0.1, "w2": 0.2})
        for gap in (dict(usage_scope="account"), dict(usage_scope="unknown"),
                    dict(usage_percent=None)):
            same = _usage(a, dict(b, **gap))["milestone"]
            self.assertIsNone(same["usage_percent"])
            self.assertEqual(same["usage_by_window"], {"w1": None})
        scope = _usage(a, dict(b, usage_window=None))["milestone"]
        self.assertEqual(scope["unwindowed_attempts"], 1)
        self.assertIsNone(scope["usage_percent"])
        self.assertEqual(_usage()["milestone"]["usage_by_window"], {})

    def test_cpu_complete_vs_known_lower_bound(self):
        missing = _task(cpu_core_hours=None)
        for result in (_usage(), _usage(missing)):
            self.assertIsNone(result["milestone"]["cpu_known_core_hours"])
            self.assertIsNone(result["milestone"]["cpu_limit_reached"])
        for hours, night, ring in ((0, None, None), (3.9, None, None), (4, True, None),
                                   (40, True, True)):
            result = _usage(_task(cpu_core_hours=hours), dict(missing, attempt=2))
            for item, limit in ((result["nights"]["2000-01-01"], night),
                                (result["milestone"], ring)):
                self.assertEqual(item["cpu_known_core_hours"], hours)
                self.assertIsNone(item["cpu_core_hours"])
                self.assertIs(item["cpu_limit_reached"], limit)
        self.assertIs(_usage(_task(cpu_core_hours=0))["milestone"]["cpu_limit_reached"], False)

    def test_circuit_and_warning_are_not_cleared_by_a_fresh_read(self):
        x = _incident()
        y = _incident(incident_id="j", was_tripped=False, state="paused")
        result = _fault([x, y], {})
        self.assertEqual(result["blocking"], ("i", "j"))
        self.assertEqual(result["notify"], ("i", "j"))
        self.assertFalse(result["production_changed"])
        with self.assertRaises(ValueError):
            _fault([x, _incident(was_tripped=False, state="gap")], {})

    def test_recovery_then_confirmation_specific_to_a_single_incident(self):
        t = "2000-01-01T00:00:01Z"
        done = _incident(notified_at=t, state="cleared", recovery_ref="r", mu_approval_ref="m")
        proof = dict(recovery_ref="r", mu_approval_ref="m", recovered_at=t, approved_at=t)
        pair = [_incident(), done]
        remaining = _incident(incident_id="other", scope="instrument")
        result = _fault([*pair, remaining], {"i": proof})
        self.assertEqual(result["blocking"], ("other",))
        for change in ({"approved_at":"2000-01-01T00:00:00Z"}, {"recovery_ref":"other"},
                       {"approved_at":"2000-01-01T00:01:01Z"}, {"mu_approval_ref":"other"}):
            with self.assertRaises(ValueError):
                _fault(pair, {"i":proof | change})
        with self.assertRaises(ValueError):
            _fault([done], {"i":proof})
        with self.assertRaises(ValueError):
            _fault([*pair, done], {"i":proof})

    def test_pause_requires_recovery_or_stays_blocked_on_escalation(self):
        paused = _incident(was_tripped=False, state="paused")
        for state in ("gap", "degraded"):
            with self.assertRaisesRegex(ValueError, "PAUSE_DOWNGRADE"):
                _fault([paused, dict(paused, state=state)], {})
        for state in ("circuit_open", "awaiting_confirmation"):
            self.assertEqual(_fault([paused, _incident(state=state)], {})["blocking"], ("i",))
        t = "2000-01-01T00:00:01Z"
        cleared = dict(paused, state="cleared", recovery_ref="r", notified_at=t)
        proof = dict(recovered_at=t, recovery_ref="r")
        with self.assertRaisesRegex(ValueError, "MISSING_PAUSE_NOTICE"):
            _fault([paused, dict(cleared, notified_at=None)], {"i": proof})
        self.assertFalse(_fault([paused, cleared], {"i": proof})["blocking"])
        for evidence in ({}, {"i": None}, {"i": {}}, {"i": dict(proof, incident_id="j")},
                         {"i": dict(proof, approved_at=t)}, {"i": dict(proof, mu_approval_ref="m")}):
            with self.assertRaises(ValueError):
                _fault([paused, cleared], evidence)

    def test_distinct_recovery_and_approval_proofs_per_incident(self):
        t = "2000-01-01T00:00:01Z"
        first = _incident(state="cleared", notified_at=t, recovery_ref="r", mu_approval_ref="m")
        proof = dict(recovery_ref="r", mu_approval_ref="m", recovered_at=t, approved_at=t)
        rows = [_incident(), first, _incident(incident_id="j")]
        for recovery, mu in (("r", "y"), ("x", "m"), ("m", "x"), ("x", "r")):
            keys = dict(recovery_ref=recovery, mu_approval_ref=mu)
            with self.assertRaisesRegex(ValueError, "REUSED_CLEARANCE"):
                _fault([*rows, dict(first, incident_id="j", **keys)],
                       {"i": proof, "j": dict(proof, **keys)})
        for field in proof:
            with self.assertRaises(ValueError):
                _fault(rows[:2], {"i": {k:v for k, v in proof.items() if k != field}})

    def test_reserve_is_not_extra_training_time(self):
        # Isolate clock arithmetic from calendar admission (tested separately).
        session = dict(open_at="2026-11-27T09:30:00-05:00", session_type="early_close",
                       session_date="2026-11-27", previous_session="2026-11-25")
        def plan(wall, weekly=False, baseline=True, reviewed=True):
            now = "2026-11-27T" + wall + "-05:00"
            with patch("trading_system.operations.validate_session") as verify:
                result = plan_night(now=now, session=session, weekly=weekly,
                                    prior_baseline_verified=baseline, agent3_reviewed=reviewed,
                                    verified_digest=_pin(now, session, weekly, baseline, reviewed))
                verify.assert_called_once_with(session, now)
            self.assertFalse(result["dispatched"])
            return result
        self.assertEqual(plan("08:44:00")["first_deferred"], "learning")
        self.assertEqual(plan("08:44:00.000001")["first_deferred"], "prior_review")
        self.assertEqual(plan("09:00:00", reviewed=False)["first_deferred"], "agent3")
        self.assertIn("R05_UNRESOLVED", plan("00:00:00", weekly=True)["gaps"])
        self.assertIn("NO_REVIEWED_BASELINE", plan("00:00:00", baseline=False)["gaps"])
        self.assertIsNone(plan("00:00:00")["first_deferred"])
        self.assertIn("R05_UNRESOLVED", plan("00:00:00")["gaps"])

    def test_ordinary_batch_cannot_begin_before_cutoff(self):
        day = dict(open_at="2026-11-25T09:30:00-05:00", session_type="regular",
                   session_date="2026-11-25", previous_session="2026-11-24")
        now = "2026-11-24T20:00:00-05:00"
        def plan(done):
            return plan_night(now=now, session=day, weekly=False, prior_baseline_verified=True,
                              agent3_reviewed=done, verified_digest=_pin(now, day, False, True, done))
        with patch("trading_system.operations.validate_session"):
            self.assertEqual(plan(False)["schedule"][0]["start"], "2026-11-24T23:59:00-05:00")
            with self.assertRaisesRegex(ValueError, "EARLY_REVIEW"):
                plan(True)

    def test_daily_latency_missing_stop_and_late_forecast_are_distinct(self):
        def et(wall):
            return "2026-11-27T" + wall + "-05:00"
        day = dict(session_type="early_close", open_at=et("09:30:00"), close_at=et("13:00:00"))
        end, now = et("12:54:00"), et("13:00:00")
        def inspect(expected, rows):
            with patch("trading_system.operations.validate_session"):
                return latency_summary(session=day, expected=expected, readings=rows, as_of=now,
                                       verified_digest=_pin(day, expected, rows, now))
        report = inspect({"x": end}, {})
        self.assertEqual(report["missing"], 1)
        self.assertIsNone(report["worst_ms"])
        stop = dict(kind="NO_PREDICTION", slot_end=end, displayed_at=et("12:54:20"))
        report = inspect({"x": end}, {"x": stop})
        self.assertEqual((report["stopped"], report["forecasts"], report["at_least_twenty_seconds"]),
                         (1, 0, 1))
        clock = dict(kind="PREDICTION", slot_end=end, converted_at=et("12:54:07"),
                     issued_at=et("12:54:08"), displayed_at=et("12:54:10"))
        report = inspect({"x": end}, {"x": clock})
        self.assertEqual(report["stage_warnings"], dict(conversion=0, kernel=0, display=1))
        with self.assertRaisesRegex(ValueError, "LATE_PREDICTION"):
            inspect({"x": end}, {"x": dict(clock, displayed_at=et("12:54:10.000001"))})
        with self.assertRaisesRegex(ValueError, "LATENCY_TAIL"):
            inspect({"x": et("12:56:00")}, {})
