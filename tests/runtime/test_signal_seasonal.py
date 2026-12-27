"""Independent R02 equivalence and missing-history tests on synthetic values."""
from datetime import date
from importlib.util import find_spec
from unittest import TestCase, skipUnless

from trading_system import seasonality
from trading_system.core import instant
from trading_system.runtime.signal_factors import normalize, table
from trading_system.slots import MINUTE
from trading_system.trading_clock import calendar_rows


class Seasonal(TestCase):
    @classmethod
    def setUpClass(cls):
        cal = calendar_rows(date(2025, 1, 1), date(2026, 3, 31), available_at="2024-12-31T00:00:00Z")
        days = [s for s in cal if s["session_type"] == "regular"][:253]
        cls.target = days[-1]
        cls.sessions = [s for s in cal if s["session_date"] <= cls.target["session_date"]]
        cls.history = []
        cls.continuous, cls.binary = [], []
        for i, session in enumerate(days[:-1]):
            day = {}
            for group in range(13):
                slot = 5 * group
                x = (i % 7) * 0.1 + group * 0.024 if i != 248 else 300.0
                flag = (i + group) % 3 == 0
                day[slot] = dict(x=x, flag=flag, volume=100.0)
                end = instant(session["open_at"]) + (slot + 1) * 6 * MINUTE
                entry = dict(
                    session_date=session["session_date"],
                    series_ref="synthetic",
                    slot_minutes=6,
                    slot_end=end.isoformat(),
                    available_at=end.isoformat(),
                )
                cls.continuous.append(dict(entry, value=x))
                if i >= 232:
                    cls.binary.append(dict(entry, value=flag))
            cls.history.append(day)

    @skipUnless(find_spec("jsonschema") and find_spec("rfc3986_validator"), "Requires runtime schemas")
    def test_batched_tables_match_existing_point_calculation(self):
        prof = table(self.history, 390, 6, ["x", "flag"])
        slot = 20
        at = instant(self.target["open_at"]) + (slot + 1) * 6 * MINUTE
        values = dict(x=700.0, flag=True)
        z = normalize(prof, slot, values, values)
        for name, data, binary in (("x", self.continuous, False), ("flag", self.binary, True)):
            current = dict(
                session_date=self.target["session_date"],
                slot_minutes=6,
                slot_end=at.isoformat(),
                available_at=at.isoformat(),
                series_ref="synthetic",
                value=values[name],
            )
            expected = seasonality.normalize_seasonal(
                current,
                data,
                sessions=self.sessions,
                fit_at=self.target["open_at"],
                series_ref="synthetic",
                binary=binary,
            )
            self.assertIsNone(expected["reason"])
            self.assertAlmostEqual(z[name], expected["value"], places=14)

    def test_rule_windows_and_no_skipping_a_hole(self):
        names = ["x", "flag"]
        self.assertFalse(table(self.history[-19:], 390, 6, names)["slots"])
        just_twenty = table(self.history[-20:], 390, 6, names)
        self.assertEqual(set(just_twenty["slots"]["0"]), {"flag"})
        self.assertNotIn("x", table(self.history[1:], 390, 6, names)["slots"]["0"])
        gap = self.history[:-8] + [{}] + self.history[-7:]
        self.assertFalse(table(gap, 390, 6, names)["slots"])
