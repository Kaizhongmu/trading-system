"""Anonymous draft intents only. No observed screens, credentials or dispatch."""
from dataclasses import FrozenInstanceError, replace
import unittest

from trading_system.headlines import ScreenPlan
from trading_system.screen_plan import ScreenRequest, _compile


BASE = ScreenPlan("a", "apple_news", "p", "q", "s", "w", "t")
FLAGS = dict(batch_ref="batch", draft=True, untouched=True, no_retries=True)


def request(origin, action="search", shared=None, after=None, **fields):
    return ScreenRequest(replace(BASE, origin=origin, **fields), "batch", action, shared, after)


def compile_rows(rows, **changes):
    options = dict(FLAGS, approved=[replace(r, plan=replace(r.plan)) for r in rows])
    return _compile(rows, **(options | changes))


class ScreenPlans(unittest.TestCase):
    def test_share_only_one_observation_and_keep_all_application_positions(self):
        for prior in ("a", "b", "c"):
            rows = [request(x, shared="same") for x in "abc"]
            rows.extend([request("d", "scroll", after=prior), request("e", "scroll", after="d"),
                         request("f", "rescan"), request("g", "scroll", after="f"),
                         request("h", publisher="other"), request("i", publisher="other")])
            plans, permissions, positions, actions = compile_rows(tuple(rows))
            expected = tuple(rows[i].plan for i in (0, 3, 4, 5, 6, 7, 8))
            rows.clear()
            self.assertEqual((plans, permissions), (expected, expected))
            self.assertEqual(positions, ((0, 1, 2), (3,), (4,), (5,), (6,), (7,), (8,)))
            self.assertEqual(actions, ("search", "scroll", "scroll", "rescan",
                                       "scroll", "search", "search"))

    def test_unshared_and_distinct_intents_never_combined_or_sorted(self):
        refs = ("x", "x", "X", "X", "x ", None, None, "z")
        rows = [request(str(i), shared=ref) for i, ref in enumerate(refs)]
        self.assertEqual(compile_rows(rows)[2], ((0, 1), (2, 3), (4,), (5,), (6,), (7,)))
        for gap in (request("b"), request("b", shared="y"), request("b", "rescan"),
                    request("b", "scroll", after="a")):
            with self.assertRaises(ValueError):
                compile_rows([request("a", shared="x"), gap, request("c", shared="x")])

    def test_share_and_scroll_require_the_exact_same_scope(self):
        for changed in (dict(publisher="P"), dict(query="q "), dict(state_ref="S")):
            for row in (request("b", shared="x", **changed),
                        request("b", "scroll", after="a", **changed)):
                with self.assertRaises(ValueError):
                    compile_rows([request("a", shared="x"), row])
            self.assertEqual(compile_rows([request("a"), request("b", **changed)])[2],
                             ((0,), (1,)))
        for prefix, after in (([], "a"), ([request("a")], "unknown"),
                              ([request("a"), request("b")], "a"),
                              ([request("a"), request("b")], "c")):
            with self.assertRaises(ValueError):
                compile_rows(prefix + [request("c", "scroll", after=after)])

    def test_every_input_in_one_untouched_batch_and_lane(self):
        rows = [request("a"), request("b")]
        for field in ("draft", "untouched", "no_retries"):
            for value in (False, 1, "yes", None):
                with self.assertRaises(ValueError):
                    compile_rows(rows, **{field: value})
        for batch in (None, 1, " ", "other"):
            with self.assertRaises(ValueError):
                compile_rows(rows, batch_ref=batch)
        for row in (replace(rows[1], batch_ref="other"), request("b", window_ref="x"),
                    request("b", tab_ref="x"), request("a"), request("a", shared="x")):
            with self.assertRaises(ValueError):
                compile_rows([rows[0], row])
        with self.assertRaises(ValueError):
            compile_rows([request("a", shared="x"), request("a", shared="x")])

    def test_permission_covers_even_the_nonrepresentative_and_the_intent(self):
        rows = [request("a", shared="x"), request("b", shared="x")]
        self.assertEqual(compile_rows(rows, approved=tuple(rows))[2], ((0, 1),))
        for invalid in (rows, rows[:1], rows[::-1], rows + rows,
                        [rows[0], request("b", shared="x", query="other")],
                        [rows[0], request("c", shared="x")], [rows[0], request("b")],
                        [rows[0], replace(rows[1], batch_ref="other")],
                        [rows[0], request("b", "rescan")]):
            with self.assertRaises(ValueError):
                compile_rows(rows, approved=invalid)
        with self.assertRaises(ValueError):
            compile_rows(rows + [request("c", "scroll", after="b")],
                         approved=rows + [request("c", "scroll", after="a")])
        for invalid in ([], (), set(rows), iter(rows), "ab", [BASE], [None]):
            with self.assertRaises(ValueError):
                _compile(invalid, approved=rows, **FLAGS)
            with self.assertRaises(ValueError):
                _compile(rows, approved=invalid, **FLAGS)

    def test_exact_fields_and_valid_action_combinations_only(self):
        class Text(str):
            pass

        row = request("a", query="private-marker")
        self.assertNotIn("private-marker", repr(row))
        with self.assertRaises(FrozenInstanceError):
            row.action = "rescan"
        for value in ("", "  ", 1, Text("search"), []):
            for fields in (dict(batch_ref=value), dict(action=value), dict(shared_ref=value),
                           dict(action="scroll", after=value)):
                with self.assertRaises(ValueError):
                    replace(row, **fields)
        for fields in (dict(plan=vars(BASE)), dict(action="SEARCH"), dict(after="x"),
                       dict(action="scroll"), dict(action="scroll", after="x", shared_ref="y"),
                       dict(action="rescan", shared_ref="x"), dict(action="rescan", after="x")):
            with self.assertRaises(ValueError):
                replace(row, **fields)
        # Equal-by-value but malformed nested objects cannot authorize the plan.
        bad_plan, bad_action, extra, incomplete = [request("a") for _ in range(4)]
        object.__setattr__(bad_plan.plan, "query", Text("q"))
        object.__setattr__(bad_action, "action", Text("search"))
        object.__setattr__(extra.plan, "screen_ref", "observed")
        object.__delattr__(incomplete, "after")
        for invalid in (bad_plan, bad_action, extra, incomplete):
            with self.assertRaises(ValueError):
                _compile([request("a")], approved=[invalid], **FLAGS)
            with self.assertRaises(ValueError):
                _compile([invalid], approved=[request("a")], **FLAGS)
