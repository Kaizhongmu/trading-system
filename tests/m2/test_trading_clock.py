"""Structural tests only. No business snapshots or review receipts."""
from datetime import date
from unittest import TestCase
from unittest.mock import patch

from trading_system import trading_clock as clock
from trading_system.core import instant
from trading_system.sessions import trading_days

STAMP = "2025-01-01T00:00:00Z"  # simulated clock


def rows(left, right, exchange="NYSE"):
    return clock.calendar_rows(date.fromisoformat(left), date.fromisoformat(right),
                               available_at=STAMP, exchange=exchange)


def plan(calendar):
    return clock.version_plan(date.fromisoformat(calendar[-1]["session_date"]),
                              calendar, as_of=STAMP)


class CalendarTests(TestCase):
    def test_prior_checkpoint_and_delivery_have_identical_boundaries(self):
        from trading_system.delivery import _clock
        from trading_system.prior import premarket_clock
        previous, target = "2026-12-24", "2026-12-28"
        versions = plan(rows(previous, target))
        first, second = versions[-2:]
        for point, source in ((first, previous), (second, target)):
            cut = point.cutoff_at
            self.assertEqual(_clock(cut, previous, target, cut), point)
            premarket_clock(source, source+"T08:29:59-05:00", cut, cut, checkpoint=point)
            other = target if source == previous else previous
            with self.assertRaisesRegex(ValueError, "PREMARKET_CLOCK"):
                premarket_clock(other, other+"T08:29:59-05:00", cut, cut, checkpoint=point)
        with self.assertRaisesRegex(ValueError, "PREMARKET_CLOCK"):
            premarket_clock(target, cut, cut, cut, checkpoint=second)

    def test_all_dates(self):
        for exchange in ("NYSE", "NASDAQ"):
            calendar = rows("2025-01-01", "2027-12-31", exchange)
            self.assertEqual(len(calendar), 1095)
            days = trading_days(calendar, STAMP)
            self.assertEqual([sum(d.startswith(y) for d in days)
                              for y in ("2025", "2026", "2027")], [250, 251, 251])
            self.assertEqual(calendar[0]["previous_session"], "2024-12-31")
            self.assertEqual(calendar[-1]["next_session"], "2028-01-03")
            self.assertEqual(calendar[8]["session_type"], "closed")
            self.assertEqual(calendar[7]["next_session"], "2025-01-10")
            self.assertEqual([r["session_date"] for r in calendar
                              if r["close_at"] and "T13:" in r["close_at"]],
                             ["2025-07-03", "2025-11-28", "2025-12-24", "2026-11-27",
                              "2026-12-24", "2027-11-26"])

    def test_invalid_calendar(self):
        calendar = rows("2026-01-16", "2026-01-20")
        for bad in ([], calendar[:-1], calendar[1:], calendar[:1] + calendar[2:],
                    calendar + calendar[-1:], calendar[:-1] + [dict(calendar[-1],
                    calendar_source_ref="other")]):
            with self.assertRaises(ValueError):
                clock.version_plan(date(2026, 1, 20), bad, as_of=STAMP)
        with self.assertRaises(ValueError):
            rows("2027-12-31", "2028-01-01")
        with self.assertRaises(ValueError):
            rows("2027-12-31", "2027-12-31", "other")

    def test_holidays(self):
        for left, right, names in [
            ("2026-01-16", "2026-01-20", ["friday", "sunday", "v1", "v2"]),
            ("2026-04-02", "2026-04-06", ["initial", "friday", "v1", "v2"]),
            ("2025-01-08", "2025-01-10", ["initial", "v1"]),
            ("2026-12-22", "2026-12-23", ["v1"]),
        ]:
            points = plan(rows(left, right))
            self.assertEqual([p.version for p in points], names)
            for p in points:
                self.assertEqual(clock.check_batch_clock(p.cutoff_at, left, right,
                                                         p.cutoff_at), p)

    def test_dst(self):
        for left, right, offsets in [("2026-03-06", "2026-03-09", ["-05:00", "-04:00"]),
                                     ("2026-10-30", "2026-11-02", ["-04:00", "-05:00"])]:
            friday, v1, v2 = plan(rows(left, right))
            self.assertEqual([p.cutoff_at[-6:] for p in (friday, v1)], offsets)
            self.assertEqual(v2.cutoff_at, right + "T08:30:00" + offsets[-1])

    def test_live_clock(self):
        calendar = rows("2026-03-06", "2026-03-09")
        for at in ("08:29:59", "08:31:00", "09:00:00", "09:30:00", "08:30:30"):
            now = instant("2026-03-09T" + at + "-04:00")
            with patch.object(clock, "_now", return_value=now):
                if at == "08:30:30":
                    self.assertEqual(clock.live_checkpoint(date(2026, 3, 9), calendar),
                                     plan(calendar)[-1])
                else:
                    with self.assertRaises(ValueError):
                        clock.live_checkpoint(date(2026, 3, 9), calendar)

    def test_closed_bars_only(self):
        _, v1, v2 = plan(rows("2026-03-06", "2026-03-09"))
        bar = dict(instrument_id="test", kind="equity", session_date=v2.target_session,
                   session="premarket", bar_start="2026-03-09T08:29:00-04:00",
                   bar_end=v2.cutoff_at, received_at=v2.cutoff_at, available_at=v2.cutoff_at,
                   source_ref="test", venue_scope="test", open=1, high=1, low=1, close=1,
                   volume=1, vwap=1, spread_bps=1, missing_fields=[], price_basis="raw",
                   adjustment_version=None, corporate_action_as_of=None, currency="USD",
                   halt_status="trading")

        def checked(point, bars):
            return clock.premarket_inputs(point, bars, instrument_id="test", kind="equity",
                                          approved_sources={"test"})

        self.assertIsInstance(checked(v2, [bar])[0], bytes)
        late = "2026-03-09T08:30:01-04:00"
        for point, bars in [(v1, [bar]), (v2, []), (v2, [bar, bar])] + [
            (v2, [dict(bar, **diff)]) for diff in [
                dict(session="regular"), dict(source_ref="unknown"), dict(halt_status="halted"),
                dict(bar_start="2026-03-09T03:59:59-04:00"), dict(available_at=late),
                dict(bar_end=late), dict(received_at=late), dict(corporate_action_as_of=late)]]:
            with self.assertRaises(ValueError):
                checked(point, bars)

    def test_live_prior_is_selected_by_its_own_freeze(self):
        days = rows("2026-03-06", "2026-03-09")
        target = date(2026, 3, 9)
        friday, first, second = plan(days)
        self.assertEqual(first.cutoff_at, "2026-03-08T23:59:00-04:00")
        for point in (second, first):
            self.assertEqual(clock.prior_checkpoint(target, days, cutoff_at=point.cutoff_at), point)
        for stamp in (friday.cutoff_at, "2026-03-09T09:00:00-04:00", "2026-03-09T12:30:01Z"):
            with self.assertRaisesRegex(ValueError, "PRIOR_CHECKPOINT"):
                clock.prior_checkpoint(target, days, cutoff_at=stamp)
        with self.assertRaisesRegex(ValueError, "BATCH_CLOCK"):
            clock.check_batch_clock(second.cutoff_at, "2026-03-06", "2026-03-09",
                                    "2026-03-09T12:31:00Z")

    def test_holiday_shift_and_ordinary_day(self):
        tuesday = plan(rows("2026-09-04", "2026-09-08"))
        self.assertEqual([p.cutoff_at for p in tuesday],
                         ["2026-09-04T23:59:00-04:00", "2026-09-06T23:59:00-04:00",
                          "2026-09-07T23:59:00-04:00", "2026-09-08T08:30:00-04:00"])
        with self.assertRaisesRegex(ValueError, "PRIOR_CHECKPOINT"):
            clock.prior_checkpoint(date(2026, 9, 9), rows("2026-09-08", "2026-09-09"),
                                   cutoff_at="2026-09-09T08:30:00-04:00")
