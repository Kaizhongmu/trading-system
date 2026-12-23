"""End-of-day target follows the published session, independently of delivery."""
from unittest import TestCase
from trading_system import desk_inputs, refresh_sources as source


class ReceiptSession(TestCase):
    def latest(self, stamp):
        return source._sessions(stamp, desk_inputs.settings()["calendar_version"])[-1]

    def test_early_session_uses_exchange_close_not_fixed_wall_hour(self):
        for day, prior, offset, utc in (
                ("2025-07-03", "2025-07-02", "-04:00", "17:00"),
                ("2026-11-27", "2026-11-25", "-05:00", "18:00"),
                ("2026-12-24", "2026-12-23", "-05:00", "18:00")):
            with self.subTest(day=day):
                self.assertEqual(self.latest(day+"T12:59:59.999999"+offset), prior)
                self.assertEqual(self.latest(day+"T13:00:00"+offset), day)
                self.assertEqual(self.latest(day+"T"+utc+":00Z"), day)
                self.assertEqual(self.latest(day+"T15:59:59"+offset), day)
                self.assertEqual(source._issue(dict(status="ok",bars=[dict(date=prior)]),
                                               [prior,day]),"TARGET_MISSING")

    def test_regular_session_and_closed_dates(self):
        self.assertEqual(self.latest("2026-12-23T15:59:59-05:00"), "2026-12-22")
        self.assertEqual(self.latest("2026-12-23T16:00:00-05:00"), "2026-12-23")
        for day in (25,26,27):
            self.assertEqual(self.latest("2026-12-%dT15:30:00-05:00" % day), "2026-12-24")
