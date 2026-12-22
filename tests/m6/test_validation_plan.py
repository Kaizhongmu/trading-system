"""Public version pins and anonymous boundary arithmetic. No observations or fitted values."""
from datetime import date
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from trading_system.baseline import recent_third, sample_budget
from trading_system.core import canonical, decode, instant
from trading_system.review import status
from trading_system.validation_plan import (calendar_anchors, curve_boundary, read_plan,
                                            retention_boundary, slot_boundary, usage_boundaries)


FOLDER = Path(__file__).resolve().parents[2] / "config/parameters"


class Versions(TestCase):
    def test_exact_six_updates_only_and_no_runtime_values(self):
        before = decode((FOLDER / "registry.json").read_bytes())
        rows, report = read_plan(FOLDER)
        updates = {"S27": "R02", "S65": "S65", "S66": "S66",
                   "S70": "R03", "S71": "R03", "S72": "R03"}
        self.assertEqual(report["updated_parameters"], list(updates))
        self.assertEqual(len(rows), 73)
        for old, current in zip(before["parameters"], rows):
            self.assertIsNone(current["production_value"])
            self.assertEqual(current["status"], "validation_start")
            self.assertEqual((old["id"], old["name"]), (current["id"], current["name"]))
            if old["id"] in updates:
                self.assertEqual(current["decision"], updates[old["id"]])
                self.assertTrue(current["validation_text"].strip())
            else:
                self.assertEqual(old, current)
        report["decisions"].clear()
        rows[0].clear()
        self.assertEqual(len(status()["decisions"]), 7)
        self.assertEqual(before, decode((FOLDER / "registry.json").read_bytes()))

    def test_neither_configuration_can_silently_change_or_authorize_itself(self):
        base, overlay = FOLDER / "registry.json", FOLDER / "validation-v1.json"
        original = Path.read_bytes
        for target in (base, overlay):
            data = decode(target.read_bytes())
            data["production_enabled"] = True
            if target == overlay:
                data["decisions"]["S65"]["night_percent_of_week"] = 6
            for invalid in (b"", original(target) + b" ", canonical(data)):
                def altered(path):
                    return invalid if path == target else original(path)
                with patch.object(Path, "read_bytes", altered):
                    with self.assertRaisesRegex(ValueError, "^PARAMETER_VERSION$"):
                        status()
            with patch.object(Path, "is_symlink", lambda path: path == target):
                with self.assertRaisesRegex(ValueError, "^PARAMETER_FILE$"):
                    status()


class Boundaries(TestCase):
    def setUp(self):
        self.rules = status()["decisions"]

    def test_r01_maturity_before_expectation_pooling_and_separate_scaling(self):
        rule = self.rules["R01"]
        self.assertEqual((rule["choice"], rule["fallback_sessions"],
                          rule["half_life_sessions"]), ("B", 3, 0.9))

        def sample(group, stock=0, days=60, **extra):
            return curve_boundary(rule, mature_sessions=days, group_events=group,
                                  instrument_events=stock, **extra)

        self.assertEqual(sample(0)["shape"], "no_inference")
        self.assertEqual(sample(100, 100, 59, existing_signal=True),
                         dict(shape="decay_only", scale_sample_met=False))
        self.assertEqual(sample(29, pooled_events=30)["shape"], "no_inference")
        self.assertEqual(sample(29, pooled_events=29, pool_verified=True,
                                existing_signal=True)["shape"], "decay_only")
        self.assertEqual(sample(29, pooled_events=30, pool_verified=True)["shape"], "pooled")
        self.assertEqual(sample(30, pooled_events=40, pool_verified=True)["shape"], "group")
        self.assertFalse(sample(100, 99)["scale_sample_met"])
        self.assertTrue(sample(100, 100)["scale_sample_met"])
        with self.assertRaises(ValueError):
            sample(100, True)

    def test_r02_reference_is_exact_and_does_not_fall_back_to_twenty(self):
        rule = self.rules["R02"]
        self.assertEqual((rule["comparison_only_sessions"], rule["volume_ratio_sessions"],
                          rule["bucket_minutes"], rule["winsor_sessions"],
                          rule["winsor_percentiles"]), (20, 20, 30, 252, [1, 99]))
        good = dict(completed_sessions=40, same_bucket=True, includes_today=False,
                    positive_variance=True)
        self.assertEqual(slot_boundary(rule, **good), "primary_sample")
        for change in (dict(completed_sessions=39), dict(completed_sessions=20),
                       dict(includes_today=True), dict(same_bucket=False),
                       dict(positive_variance=False)):
            self.assertEqual(slot_boundary(rule, **(good | change)), "missing")

    def test_r03_exceeding_a_window_never_permits_upload_or_deletion(self):
        rule = self.rules["R03"]
        self.assertEqual(rule["remote_copy"], "deferred")
        self.assertEqual(rule["archive"], "independent_encrypted_local")
        self.assertEqual(rule["credential_holder"], "Mu")
        for key in ("dual_copy_implemented", "transfer_allowed", "deletion_allowed"):
            self.assertIs(rule[key], False)
        for day, query, restore in ((90, True, True), (91, True, False),
                                    (365, True, False), (366, False, False)):
            self.assertEqual(retention_boundary(rule, day_number=day),
                             dict(quick_query=query, quick_restore=restore,
                                  transfer_allowed=False, deletion_allowed=False))

    def test_r04_existing_sample_budget_counts_the_intercept_and_excludes_bars(self):
        rule = self.rules["R04"]
        full = tuple(range(rule["window_sessions"]))
        recent = recent_third(full)
        self.assertEqual((len(full), len(recent), rule["recent_sessions"],
                          rule["volatility_only_sessions"]), (21, 7, 7, 22))
        for days, expected in ((recent, 0), (full, 2)):
            limit = rule["daily_free_parameters"][str(len(days))]
            self.assertEqual(limit, expected)
            options = dict(observed_bars=1000, effective_bars=500, intraday_free_parameters=0)
            sample_budget(days, days, daily_free_parameters=limit, **options)
            with self.assertRaisesRegex(ValueError, "^DAILY_BUDGET$"):
                sample_budget(days, days, daily_free_parameters=limit + 1, **options)

    def test_r05_previous_session_and_previous_civil_day_are_distinct(self):
        rule = self.rules["R05"]
        self.assertEqual((rule["prior_sessions"], rule["previous_session_from_et"],
                          rule["checks_only_minutes"]), (3, "07:00:00", 30))
        for previous, target, initial, cutoff in (
                (date(2026, 12, 24), date(2026, 12, 28),
                 "2026-12-24T23:59:00-05:00", "2026-12-27T23:59:00-05:00"),
                (date(2026, 3, 6), date(2026, 3, 9),
                 "2026-03-06T23:59:00-05:00", "2026-03-08T23:59:00-04:00")):
            anchors = calendar_anchors(rule, previous_session=previous, target_session=target)
            self.assertEqual(anchors, dict(initial=initial, freeze=cutoff,
                                           premarket_session=previous.isoformat()))
            self.assertLess(instant(initial), instant(cutoff))
        with self.assertRaises(ValueError):
            calendar_anchors(rule, previous_session=target, target_session=target)

    def test_budget_either_limit_holds_and_unknown_is_never_available(self):
        for night, total, expected in ((4.99, 24.99, "below_limit"), (5, 24, "limit_reached"),
                                       (4, 25, "limit_reached"), (6, None, "limit_reached"),
                                       (None, 24, "unknown"), (4, None, "unknown")):
            usage = dict(nights={0: dict(usage_percent=night)}, milestone=dict(usage_percent=total))
            self.assertEqual(usage_boundaries(self.rules, usage)["combined"], "unknown")
            result = usage_boundaries(self.rules, usage, weekly_basis_verified=True)
            self.assertEqual(result["combined"], expected)
            self.assertFalse(result["resumed"])
