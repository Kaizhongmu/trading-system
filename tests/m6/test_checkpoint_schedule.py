"""Read-only LIVE-01 estimates, with Monday closed for Labor Day."""
from datetime import date
import unittest

from trading_system.core import canonical, digest
from trading_system.operations import plan_night
from trading_system.trading_clock import calendar_rows


class CheckpointSchedule(unittest.TestCase):
    def setUp(self):
        self.rows = calendar_rows(date(2026, 9, 4), date(2026, 9, 8),
                                  available_at="2026-09-04T12:00:00Z")
        self.v2 = "2026-09-08T08:30:00-04:00"

    def plan(self, cutoff, weekly=False, now=None, frozen=None, reviewed=True):
        clock = dict(sessions=self.rows, cutoff_at=cutoff, frozen_at=frozen or cutoff)
        now = now or cutoff
        items = [now, self.rows[-1], weekly, True, reviewed, clock]
        return plan_night(now=now, session=self.rows[-1], weekly=weekly,
                          prior_baseline_verified=True, agent3_reviewed=reviewed,
                          verified_digest=digest(canonical(items)), clock=clock)

    def test_short_week(self):
        for d in (4, 6, 7):
            plan = self.plan(f"2026-09-0{d}T23:59:00-04:00", weekly=d == 4)
            self.assertEqual(plan["gaps"], [])
            self.assertFalse(plan["dispatched"])
            tasks = [t["task"] for t in plan["schedule"]]
            self.assertEqual("training" in tasks, d == 7)
            self.assertEqual("baseline" in tasks, d == 4)
        plan = self.plan(self.v2)
        self.assertEqual(plan["gaps"], [])
        self.assertEqual(plan["checks_only_from"], "2026-09-08T09:00:00-04:00")
        self.assertEqual([t["task"] for t in plan["schedule"]],
                         ["premarket_snapshot", "daily_prior", "prior_review"])
        self.assertIn("verified_v1", plan["schedule"][0]["depends"])
        self.assertEqual(self.plan(self.v2, reviewed=False)["first_deferred"], "agent3")
        self.assertEqual(self.plan(self.v2, now="2026-09-08T13:14:00Z")["gaps"], ["DEFER_AT_OPEN"])

    def test_no_downgrade_or_stale_schedule(self):
        day = dict(self.rows[-1], calendar_version="other")
        pin = digest(canonical([self.v2, day, False, True, True]))
        with self.assertRaisesRegex(ValueError, "CLOCK_REQUIRED"):
            plan_night(now=self.v2, session=day, weekly=False, prior_baseline_verified=True,
                       agent3_reviewed=True, verified_digest=pin)
        with self.assertRaisesRegex(ValueError, "STALE_CHECKPOINT"):
            self.plan("2026-09-07T23:59:00-04:00", now=self.v2)

    def test_no_rollover_or_backfill(self):
        last = "2026-09-08T12:30:59.999999Z"
        self.assertEqual(self.plan(self.v2, now=last, frozen=last)["gaps"], [])
        for bad in (dict(cutoff="2026-09-07T09:00:00-04:00"), dict(weekly=True),
                    dict(frozen="2026-09-08T13:00:01Z"),
                    dict(now="2026-09-08T12:32:00Z", frozen="2026-09-08T12:31:00Z")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.plan(**dict(dict(cutoff=self.v2), **bad))
        self.rows[0]["available_at"] = "2026-09-08T13:00:01Z"
        with self.assertRaisesRegex(ValueError, "FUTURE_CALENDAR"):
            self.plan(self.v2, now="2026-09-08T13:02:00Z")

    def test_live_fingerprints_and_retention_declaration(self):
        from trading_system.desk_inputs import settings
        from trading_system.live_policy import live_settings
        from trading_system.run_policy import decision_ref, overlay
        base, extra, live = settings(), overlay(), live_settings()
        self.assertEqual(live["version"], "LIVE-01")
        self.assertEqual(live["R03"], dict(prediction_log_retention="permanent",
                         event_library_retention="permanent", backup_rolling_days=30,
                         independent_copies=2, require_encrypted_media=True))
        for method in ("R02", "R03", "R05", "S22", "D129"):
            self.assertNotEqual(decision_ref(method), "sha256:" + digest(canonical([method, base, extra])))
            self.assertEqual(decision_ref(method),
                             "sha256:" + digest(canonical([method, base, extra, live])))
        for method in ("R01", "R04"):
            self.assertEqual(decision_ref(method), "sha256:" + digest(canonical([method, base, extra])))
