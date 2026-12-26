"""Anonymous algebra and calendar boundaries, no market observations."""
import unittest
from datetime import date, timedelta
from math import cos, exp, log, sin, tau

from trading_system.core import ET, instant
from trading_system.seasonality import normalize_seasonal


def session(i, half=False):
    day = date(2000, 1, 1) + timedelta(days=i)
    local = day.isoformat()
    offset = "-04:00" if instant(local + "T15:00:00Z").astimezone(ET).dst() else "-05:00"
    return dict(exchange="NYSE", time_zone="America/New_York", session_date=local,
                open_at=local + "T09:30:00" + offset,
                close_at=local + ("T13:00:00" if half else "T16:00:00") + offset,
                session_type="early_close" if half else "regular",
                previous_session=(day - timedelta(days=1)).isoformat(),
                next_session=(day + timedelta(days=1)).isoformat(),
                calendar_version="v", calendar_source_ref="c", available_at="1999-01-01T00:00:00Z")


def point(day, bucket, value):
    end = (instant(day["open_at"]) + timedelta(minutes=30 * bucket + 6)).isoformat()
    return dict(session_date=day["session_date"], slot_minutes=3, slot_end=end,
                available_at=end, value=value, series_ref="s")


class SeasonalTests(unittest.TestCase):
    def setUp(self):
        days = [session(i) for i in range(253)]
        self.opts = dict(sessions=days, fit_at=days[-1]["open_at"], series_ref="s", binary=False)
        self.current = point(days[-1], 2, 100)
        self.rows = []
        for i in (0, 2, 5, 12):
            t = tau * (i + .5) / 13
            base = 20 + 3 * sin(t) - 4 * cos(t)
            for j, day in enumerate(days[:-1]):
                self.rows.append(point(day, i, base + j % 20))

    def test_irregular_phase_ewma_and_clipping(self):
        r = normalize_seasonal(self.current, reversed(self.rows), **self.opts)
        t = tau * 2.5 / 13
        base = 20 + 3 * sin(t) - 4 * cos(t)
        weights = [exp(-j * log(2) / 10) for j in range(20)]
        xs = [(251 - j) % 20 for j in range(20)]
        m = sum(w * x for w, x in zip(weights, xs)) / sum(weights)
        sd = (sum(w * (x - m)**2 for w, x in zip(weights, xs)) / sum(weights)) ** .5
        self.assertAlmostEqual(r["center"], base + m)
        self.assertAlmostEqual(r["scale"], sd)
        self.assertAlmostEqual(r["value"], (19 - m) / sd)
        self.assertEqual(r["phase_df"], 1)
        self.assertEqual(r["position"], (2, 3))
        self.assertEqual(r["missing_by_bucket"][1], 252)

    def test_three_phases_and_linear_percentile(self):
        rows = [dict(row, value=i % 252) for i, row in enumerate(self.rows[:756])]
        r = normalize_seasonal(dict(self.current, value=999), rows, **self.opts)
        self.assertEqual(r["phase_df"], 0)
        self.assertAlmostEqual(r["bounds"][0], 2.51)
        self.assertAlmostEqual(r["bounds"][1], 248.49)
        self.assertAlmostEqual(r["value"], (248.49 - r["center"]) / r["scale"])

    def test_no_imputation_or_silent_zero(self):
        for rows, reason in ((self.rows[:252] + self.rows[253:], "MISSING_OR_WARMUP"),
                             (self.rows[:504], "INSUFFICIENT_PHASES"),
                             ([dict(p, value=2) for p in self.rows], "ZERO_SCALE")):
            r = normalize_seasonal(self.current, rows, **self.opts)
            self.assertEqual(r["reason"], reason)
            self.assertIsNone(r["value"])
        r = normalize_seasonal(dict(self.current, value=None), self.rows, **self.opts)
        self.assertEqual(r["reason"], "MISSING_CURRENT")

    def test_binary_half_day(self):
        days = [session(i, half=True) for i in range(21)]
        opts = dict(self.opts, sessions=days, binary=True, fit_at=days[-1]["open_at"])
        rows = [point(day, 6, i == 19) for i, day in enumerate(days[:-1])]
        cur = point(days[-1], 6, True)
        r = normalize_seasonal(cur, rows, **opts)
        self.assertAlmostEqual(r["value"], 1 - 1 / sum(exp(-j * log(2) / 10) for j in range(20)))
        self.assertIsNone(r["scale"])
        self.assertEqual(normalize_seasonal(point(days[-1], 7, True), rows, **opts)["reason"],
                         "AFTER_CLOSE")
        with self.assertRaisesRegex(ValueError, "FACTOR_TYPE"):
            normalize_seasonal(dict(cur, value=1), rows, **opts)
        days[0] = session(0)
        with self.assertRaisesRegex(ValueError, "HISTORY_SCOPE"):
            normalize_seasonal(cur, rows, **opts)
        self.assertEqual(normalize_seasonal(cur, rows[1:], **opts)["observations"], 19)

    def test_fit_uses_no_unclosed_bar_and_still_checks_value_and_delay(self):
        from trading_system.seasonality import seasonal_fit

        target = {k: self.current[k] for k in ("session_date", "slot_end", "slot_minutes")}
        end = instant(target["slot_end"])
        fit = seasonal_fit(target, self.rows, **self.opts)
        for v in (-100, 23.5, 100, None):
            row = dict(self.current, value=v)
            ref = normalize_seasonal(row, self.rows, **self.opts)
            self.assertEqual(fit.apply(v, end, row["available_at"]), (ref["value"], ref["reason"]))
        with self.assertRaisesRegex(ValueError, "LATE_REFERENCE"):
            fit.apply(2, end, (end + timedelta(seconds=11)).isoformat())
        with self.assertRaisesRegex(ValueError, "FACTOR_TYPE"):
            fit.apply(True, end, self.current["available_at"])

    def test_scope_and_time(self):
        row = self.rows[0]
        end = instant(row["slot_end"])
        late = (end + timedelta(seconds=11)).isoformat()
        other = (end + timedelta(minutes=3)).isoformat()
        for bad, reason in ((self.current, "HISTORY_SCOPE"), (row, "DUPLICATE_SLOT"),
                            (dict(row, series_ref="b"), "HISTORY_SCOPE"),
                            (dict(row, slot_minutes=2), "HISTORY_SCOPE"),
                            (dict(row, available_at=late), "LATE_REFERENCE"),
                            (dict(row, slot_end=other, available_at=other), "WRONG_POSITION")):
            with self.assertRaisesRegex(ValueError, reason):
                normalize_seasonal(self.current, [row, bad], **self.opts)
        with self.assertRaisesRegex(ValueError, "FUTURE_FIT"):
            normalize_seasonal(self.current, [], **dict(self.opts, fit_at=self.current["slot_end"]))

    def test_live_ten_session_half_life_inside_finite_window(self):
        days = [session(i) for i in range(21)]

        def center(active):
            history = [point(day, 0, 19-i in active) for i, day in enumerate(days[:-1])]
            result = normalize_seasonal(point(days[-1], 0, False), history, sessions=days,
                                        fit_at=days[-1]["open_at"], series_ref="s", binary=True)
            self.assertEqual(result["method_version"], "LIVE-01")
            return result["center"]

        # Two ten-day blocks carry 2/3 and 1/3 of all mass respectively.
        self.assertAlmostEqual(center(range(10)), 2/3, places=14)
        self.assertAlmostEqual(center(range(10, 20)), 1/3, places=14)
        self.assertAlmostEqual(center({0}), 2 * center({10}), places=14)
        alpha = 1 - exp(-log(2) / 10)
        self.assertAlmostEqual(center({0}), alpha / .75, places=14)
        self.assertAlmostEqual(center(range(20)), 1., places=14)
