"""Anonymous preflight, with no clock, observations or approvals created by the review."""
from dataclasses import fields, replace
import unittest
from unittest.mock import patch

from trading_system.screen_summary import ScreenPermissionError, screen_summary

if __package__:
    from .budget_probe import _requests, _SOURCES
    from .test_screen_plan import FLAGS, request
else:
    from budget_probe import _requests, _SOURCES
    from test_screen_plan import FLAGS, request


SEPARATE = dict(independent=True, unstarted=True)


def review(rows, **changes):
    return screen_summary(rows, **(FLAGS | dict(approved=list(rows)) | changes))


class ScreenSummary(unittest.TestCase):
    def test_seven_publisher_workload_is_the_original_plan_without_identifiers(self):
        result = screen_summary(_requests(), approved=_requests(), **(FLAGS | dict(batch_ref="b")),
                                **SEPARATE)
        steps = tuple(dict(screen=i, requests=(2 * i, 2 * i + 1), action="search",
                           prior_screen=None, after=None) for i in range(21))
        self.assertEqual(result, dict(status="publisher_plan", requests=42, screens=21,
                                      publishers=7, sources=_SOURCES, steps=steps,
                                      authorized=False, delivered=False, coverage_verified=False))

    def test_scroll_preserves_the_named_member_of_the_previous_physical_step(self):
        for pos, prior in enumerate("abc"):
            rows = [request(x, shared="shared") for x in "abc"]
            rows.extend([request("d", "scroll", after=prior), request("e", "scroll", after="d"),
                         request("f", "rescan"), request("g", "scroll", after="f"),
                         request("h", publisher="other"), request("i", publisher="other")])
            report = review(rows, **SEPARATE)
            rows.clear()
            self.assertEqual(report["sources"], ((0, 1, 2, 3, 4), (5, 6)))
            self.assertEqual(report["steps"][0]["requests"], (0, 1, 2))
            self.assertEqual([(s["action"], s["prior_screen"], s["after"])
                              for s in report["steps"]], [
                ("search", None, None), ("scroll", 0, pos), ("scroll", 1, 3),
                ("rescan", None, None), ("scroll", 3, 5),
                ("search", None, None), ("search", None, None)])

    def test_missing_declarations_or_interleaving_keep_joint_order(self):
        rows = [request("a"), request("b", publisher="other")]
        for items, options in ((rows, {}), (rows, dict(independent=True)),
                               (rows, dict(unstarted=True)), (rows + [request("c")], SEPARATE)):
            summary = review(items, **options)
            self.assertEqual(summary["status"], "joint_required")
            self.assertEqual(summary["sources"], ())
            self.assertEqual(summary["publishers"], 2)
            self.assertEqual([s["requests"] for s in summary["steps"]],
                             [(i,) for i in range(len(items))])
        with patch("trading_system.screen_summary._blocks", side_effect=ValueError("OTHER")):
            with self.assertRaisesRegex(ValueError, "^OTHER$"):
                review(rows, **SEPARATE)

    def test_first_unmatched_application_even_in_a_shared_step(self):
        rows = [request(x, shared="same") for x in "abc"]
        other = request("b", shared="same", query="private")
        for allowed, index in ((rows[:1], 1), (rows[::-1], 0),
                               ([*rows[:2], request("c", shared="different")], 2),
                               ([rows[0], other, rows[2]], 1)):
            with self.assertRaises(ScreenPermissionError) as error:
                review(rows, approved=allowed, **SEPARATE)
            self.assertEqual(error.exception.position, index)
            self.assertEqual(str(error.exception), "SCREEN_PERMISSION")
        for allowed in (rows, rows + [request("d")]):
            with self.assertRaisesRegex(ValueError, "^SCREEN_PERMISSION$") as error:
                review(rows, approved=allowed)
            self.assertFalse(hasattr(error.exception, "position"))

    def test_equivalent_physical_plan_does_not_approve_another_scroll_dependency(self):
        same = [request(x, shared="same") for x in "ab"]
        rows = same + [request("c", "scroll", after="a")]
        other = same + [request("c", "scroll", after="b")]
        self.assertEqual(review(rows, **SEPARATE)["sources"], ((0, 1),))
        with self.assertRaises(ScreenPermissionError) as error:
            review(rows, approved=other)
        self.assertEqual(error.exception.position, 2)

    def test_never_downgrade_a_compiler_rejection_to_joint(self):
        rows = [request("a", shared="x"), request("b", publisher="other"), request("c")]
        for last, code in ((request("a"), "SCREEN_ORIGIN"),
                           (request("d", shared="x"), "SCREEN_SHARED_REF"),
                           (request("d", "scroll", after="a"), "SCREEN_PREDECESSOR"),
                           (request("d", tab_ref="other"), "HEADLINE_LANE"),
                           (replace(request("d"), batch_ref="other"), "SCREEN_BATCH")):
            with self.assertRaisesRegex(ValueError, "^" + code + "$"):
                review(rows + [last], **SEPARATE)

    def test_exact_flags_and_containers(self):
        rows = [request("a")]
        for key in ("draft", "untouched", "no_retries", "independent", "unstarted"):
            values = (1, 0, None, "yes") if key in SEPARATE else (False, 1, None, "yes")
            for value in values:
                with self.assertRaisesRegex(ValueError, "^[A-Z_]+$"):
                    review(rows, **{key: value})
        for value in ([], (), iter(rows), None, set(rows), "rows"):
            for left, right in ((value, rows), (rows, value)):
                with self.assertRaisesRegex(ValueError, "^SCREEN_REQUESTS$"):
                    screen_summary(left, approved=right, **FLAGS)

    def test_exact_fields_before_construction_or_equality_on_either_side(self):
        class Trap:
            def fail(*args):
                raise AssertionError("Untrusted input called")

            __hash__ = __eq__ = __iter__ = __repr__ = __bool__ = fail

        class Label(str):
            __eq__ = __hash__ = strip = Trap.fail

        def reject(bad):
            good = request("a")
            for left, right in ((good, bad), (bad, good)):
                with self.assertRaisesRegex(ValueError, "^SCREEN_REQUEST$"):
                    screen_summary([left], approved=[right], **FLAGS)

        for nested in (False, True):
            row = request("a")
            for field in fields(row.plan if nested else row):
                bad = request("a")
                vars(bad.plan if nested else bad)[field.name] = Trap()
                reject(bad)
            for extra in (False, True):
                bad = request("a")
                data = vars(bad.plan if nested else bad)
                if extra:
                    data["unknown"] = None
                else:
                    data.popitem()
                reject(bad)
        bad = request("a")
        vars(bad.plan)["channel"] = Label("apple_news")
        reject(bad)
