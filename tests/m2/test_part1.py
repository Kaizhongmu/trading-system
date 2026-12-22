"""Clock, immutable reference, and layer checks. No production receipts."""
from pathlib import Path
import ast
import unittest

from trading_system.core import instant
from trading_system.part1 import _clock, _dependency, _responses, replay_weekly_to_daily


class PartOne(unittest.TestCase):
    def test_no_implicit_label_route(self):
        source = Path(__file__).resolve().parents[2] / "src/trading_system"
        todo, visited = ["part1", "prior_check"], set()
        while todo:
            name = todo.pop()
            if name in visited:
                continue
            self.assertNotIn(name, ("labels", "response", "monitoring"))
            visited.add(name)
            for node in ast.walk(ast.parse((source / (name + ".py")).read_bytes())):
                if isinstance(node, ast.ImportFrom) and node.level and node.module:
                    todo.append(node.module)
        self.assertTrue({"delivery", "prior", "baseline", "cohort"} <= visited)

    def test_separate_roles(self):
        with self.assertRaisesRegex(ValueError, "SEPARATE_ROLES"):
            replay_weekly_to_daily(roles=("a", "b", "b"), cohort=None, baseline=None,
                                   responses=(), pins={}, panel=None, cohort_audit={},
                                   baseline_audit={}, daily_args={})

    def test_handoff_clocks(self):
        t = ["2000-01-01T00:00:0%dZ" % i for i in range(7)]
        env = dict(as_of=t[0], ingested_at=t[1], generated_at=t[2],
                   available_at=t[3], effective_from=t[4], valid_until=t[5])
        _clock(env, instant(t[0]), instant(t[4]))
        for key, value in (("effective_from", t[3]), ("generated_at", t[0]),
                           ("available_at", t[1]), ("as_of", t[1]), ("valid_until", t[4])):
            consume = t[2] if key == "effective_from" else t[4]
            with self.assertRaises(ValueError):
                _clock(dict(env, **{key: value}), instant(t[0]), instant(consume))

    def test_unavailable_and_unlinked_cohort(self):
        at, later = "2000-01-01T00:00:00Z", "2000-01-01T00:00:01Z"
        parent = dict(payload_ref="a", as_of=at, effective_from=later, valid_until=None)
        child = dict(input_snapshot_refs=["a"], as_of=at, generated_at=later)
        _dependency(parent, child)
        for change in ({"input_snapshot_refs": ["b"]}, {"generated_at": at}):
            with self.assertRaisesRegex(ValueError, "PRIOR_DEPENDENCY"):
                _dependency(parent, dict(child, **change))

    def test_each_consumer_checks_expiry(self):
        start, end = "2000-01-01T00:00:00Z", "2000-01-01T00:00:01Z"
        parent = dict(payload_ref="a", as_of=start, effective_from=start, valid_until=end)
        child = dict(input_snapshot_refs=["a"], as_of=start)
        _dependency(parent, dict(child, generated_at="2000-01-01T00:00:00.999999Z"))
        for used in (end, "2000-01-01T00:00:01.000001Z"):
            with self.assertRaisesRegex(ValueError, "PRIOR_DEPENDENCY"):
                _dependency(parent, dict(child, generated_at=used))

    def test_no_unlinked_curves(self):
        _responses([], {})
        with self.assertRaisesRegex(ValueError, "CURVE_SET"):
            _responses([], {"r": b"x"})
        with self.assertRaisesRegex(ValueError, "CONFLICTING_CURVES"):
            _responses([{"response": {"response_id": "r", "revision": i}}
                        for i in (1, 2)], {})
