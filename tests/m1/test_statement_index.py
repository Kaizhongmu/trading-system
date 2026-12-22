"""Anonymous statement metadata only. No company data or financial values."""
from dataclasses import FrozenInstanceError, fields, replace
import unittest

from trading_system.statement_index import CellKey, _positions


KEY = CellKey("i", "m", "t", "r", "c", "2024-01-01", "2024-03-31",
              "quarter", "cc", "u", "b", "s")


def locate(keys, rows):
    return _positions(keys, rows, check_time=lambda: None)


class StatementIndexTests(unittest.TestCase):
    def test_every_field_distinguishes_cells(self):
        changes = dict(period_start="2024-01-02", period_end="2024-03-30", span="ytd")
        variants = [replace(KEY, **{f.name: changes.get(f.name, "other")}) for f in fields(KEY)]
        variants += [replace(KEY, metric_ref="M"), replace(KEY, metric_ref="m ")]
        self.assertEqual(locate([KEY], variants), ((),))
        self.assertEqual(locate(variants, reversed(variants)),
                         tuple((i,) for i in reversed(range(len(variants)))))
        with self.assertRaises(FrozenInstanceError):
            KEY.unit = "other"
        self.assertNotIn("2024-03-31", repr(KEY))

    def test_period_types_and_unequal_quarters_do_not_imply_each_other(self):
        point = replace(KEY, span="point", period_start=None)
        annual = replace(KEY, span="annual", period_start="2023-04-01")
        short = replace(KEY, period_start=KEY.period_end)
        long = replace(KEY, period_start="2023-12-25")
        leap = replace(KEY, period_start="2024-02-29")
        ytd = replace(KEY, span="ytd")
        self.assertEqual(locate((KEY, short, long, leap, point, annual, ytd),
                                [annual, point, ytd, short, long, leap]),
                         ((), (3,), (4,), (5,), (1,), (0,), (2,)))

    def test_reject_incomplete_or_invalid_periods(self):
        for bad in ("2024-02-29".replace("-", ""), "2024-2-29", "2024-02-29 ", "2023-02-29",
                    "2024-W02-1", "0000-01-01", None, 1, True):
            for key in ("period_start", "period_end"):
                with self.assertRaises(ValueError):
                    replace(KEY, **{key: bad})
        for change in (dict(period_start="2024-04-01"), dict(span="point"),
                       dict(span="point", period_start=""), dict(span="partial"),
                       dict(span="annual", period_start=None), dict(span="ytd", period_start=None)):
            with self.assertRaises(ValueError):
                replace(KEY, **change)
        for f in fields(KEY):
            for bad in (" ", 0, False, [], None):
                with self.assertRaises(ValueError):
                    replace(KEY, **{f.name: bad})

    def test_one_traversal_including_last_duplicate_and_shared_positions(self):
        other = replace(KEY, row_ref="other")
        absent = replace(KEY, column_ref="other")
        calls = []
        requests = [KEY, absent, other] + [KEY] * 100

        class Rows:
            def __iter__(self):
                calls.append(1)
                requests.clear()
                return iter([KEY, other] * 100 + [KEY])

        found = locate(requests, Rows())
        self.assertEqual(calls, [1])
        self.assertEqual(found[:3], (tuple(range(0, 201, 2)), (), tuple(range(1, 201, 2))))
        self.assertEqual(len(found), 103)
        self.assertTrue(all(hit is found[0] for hit in found[3:]))
        self.assertEqual(locate([KEY], []), ((),))

    def test_reject_bad_requests_before_observation_and_bad_final_row(self):
        visits = []

        def rows():
            visits.append(1)
            yield KEY

        for bad in ([], (KEY, None), {KEY}, iter([KEY]), ["x"]):
            with self.assertRaises(ValueError):
                locate(bad, rows())
        self.assertEqual(visits, [])
        for bad in (None, b"", "", {}, [KEY, None], [KEY, {"extra": "x"}]):
            with self.assertRaises(ValueError):
                locate([KEY], bad)

    def test_deduplicated_input_cannot_make_a_duplicate_cell_look_unique(self):
        cells = [KEY, KEY]
        self.assertEqual(locate([KEY], iter(cells)), ((0, 1),))
        keys = dict.fromkeys(cells)
        for collapsed in (set(cells), frozenset(cells), keys, keys.keys(), keys.items()):
            with self.assertRaisesRegex(ValueError, "CELL_ROWS"):
                locate([KEY], collapsed)

    def test_cutoff_at_iteration_row_or_end_never_releases_prefix(self):
        events = []

        class Rows:
            def __iter__(self):
                events.append("iter")
                return self

            def __next__(self):
                if "row" in events:
                    events.append("end")
                    raise StopIteration
                events.append("row")
                return KEY

        def check_time():
            if len(events) >= limit:
                raise TimeoutError

        for limit in range(4):
            events.clear()
            with self.assertRaises(TimeoutError):
                _positions([KEY], Rows(), check_time=check_time)
            self.assertEqual(events, ["iter", "row", "end"][:limit])

    def test_handoff_checks_clock_after_stream_and_before_return(self):
        calls = []
        _positions([KEY, KEY], [KEY], check_time=lambda: calls.append(1))
        for cutoff in (len(calls) - 1, len(calls)):
            checks = []

            def expire():
                checks.append(1)
                if len(checks) == cutoff:
                    raise TimeoutError

            with self.assertRaises(TimeoutError):
                _positions([KEY, KEY], [KEY], check_time=expire)
