"""SV138. Issue, label and comparison denominators use distinct clocks."""
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from statistics import NormalDist, mean
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.runtime import evaluation, metrics, minute_shrink, shrink_scores
from trading_system.runtime.book import Book
from trading_system.runtime.engine import Engine
from test_application import FIRST, LAST, SETTINGS, fill
from test_recovery import stamp
import test_minute_shrink as fixture


class ShrinkMetrics(TestCase):
    def test_preopening_fit_through_report_readback_and_export(self):
        # The existing three-day fixture executes only the first eight slots each session.
        fixture.FrozenWeight.setUpClass()
        self.addCleanup(fixture.FrozenWeight.doClassCleanups)
        at = stamp(fixture.THIRD, "09:46:08")
        with closing(Book(fixture.FrozenWeight.root, "fixture", readonly=True)) as book:
            result = metrics.report(book, FIRST, fixture.THIRD, at)
            context = evaluation.audit(book, result)
            self.assertEqual(context["accuracy"], result["accuracy"])
            block = context["accuracy"]["six_minutes"]["shrink_comparison"]
            self.assertEqual(block["version"], "SV138-S6")
            total = block["totals"]
            self.assertEqual(
                (total["planned"], total["fitted"], total["changed"], total["fallback"]), (486, 6, 6, 18)
            )
            for key, issued, labeled in [
                ("model", 24, 15),
                ("window", 18, 9),
                ("shrink", 24, 15),
                ("prior", 8, 5),
            ]:
                full = total["full"][key]
                self.assertEqual(
                    (full["issued"], full["labeled"], full["missing"]), (issued, labeled, 486 - issued)
                )
            self.assertEqual((total["pair"]["probability_n"], total["common"]["probability_n"]), (9, 3))
            self.assertIsNone(block["days"][1]["fit"]["prior_up"])
            self.assertEqual(block["days"][2]["fit"]["prior_samples"], 10)
            self.assertEqual(block["days"][2]["fit"]["samples"], 6)
            self.assertEqual(block["deltas"]["window"]["days"], 1)
            self.assertIsNone(block["deltas"]["window"]["se"])
            rendered = "\n".join(evaluation._accuracy_tables(context["accuracy"]))
            self.assertIn("SV138-S6", rendered)
            self.assertIn("训练方向先验", rendered)

            edited = deepcopy(result)
            edited["accuracy"]["six_minutes"]["shrink_comparison"]["totals"]["fallback"] += 1
            with self.assertRaisesRegex(ValueError, "AUDIT_ACCURACY"):
                evaluation.audit(book, edited)
            with patch.object(minute_shrink, "freeze", return_value=None):
                with self.assertRaisesRegex(ValueError, "AUDIT_SHRINK_PREFIX"):
                    evaluation.audit(book, result)
            with patch.object(minute_shrink, "recorded", return_value=None):
                with self.assertRaisesRegex(ValueError, "SHRINK_RECEIPT"):
                    metrics.report(book, FIRST, fixture.THIRD, at)

    def test_legacy_activations_are_not_backfilled(self):
        with TemporaryDirectory() as temp, closing(Book(Path(temp) / "fixture", "fixture")) as book:
            book.select(stamp(), **SETTINGS)
            engine = Engine(book, FIRST, LAST)
            fill(engine, n=12)
            at = stamp(t="09:42:08")
            with patch.object(minute_shrink, "freeze", return_value=None):
                engine.run(through=at)
            result = metrics.report(book, FIRST, FIRST, at)
            minute = evaluation.audit(book, result)["accuracy"]["six_minutes"]
            self.assertNotIn("shrink_comparison", minute)
            self.assertNotIn("shrink_counts", result["days"][0])
            self.assertEqual(minute["window_comparison"]["labeled"], 1)

    def test_flat_neutral_warmup_missing_and_unequal_date_sizes(self):
        def point(day, actual, incumbent, window):
            f = dict(model=(incumbent, 1), shrink=(incumbent, 1))
            if window is not None:
                f["alternative"] = (window, 1)
            return day, actual, f

        def line(day, issued, windows, warm):
            count = issued - warm
            return dict(
                day=day,
                session="regular",
                planned=192,
                issued=issued,
                window_issued=windows,
                clock_warmup=warm,
                clock_warmup_labeled=warm,
                shrink_counts=dict(prior=count, fitted=windows, fallback=count - windows, changed=0),
            )

        def activation(prior):
            return dict(
                minute_shrink_fit=dict(
                    minute_shrink.fit_points([]), digest="fixture", at=stamp(t="09:00"), prior_up=prior
                )
            )

        points = [
            point(FIRST, 1, -1, 1),
            point(FIRST, -1, 0, 1),
            point(FIRST, 1, 2, None),
            point(FIRST, 0, -1, -1),
            point(LAST, -1, -1, 1),
        ]
        result = shrink_scores.summary(
            points,
            [line(FIRST, 5, 3, 1), line(LAST, 1, 1, 0)],
            {FIRST: activation(0.5), LAST: activation(0.2)},
        )
        first, last = result["days"]
        self.assertEqual(first["warmup_labeled"], 1)
        self.assertEqual((first["full"]["model"]["labeled"], first["full"]["model"]["flat"]), (5, 1))
        self.assertEqual(first["full"]["prior"]["neutral"], 3)
        self.assertEqual((first["pair"]["votes"], first["common"]["votes"]), (1, 0))
        self.assertEqual((first["common"]["probability_n"], last["common"]["probability_n"]), (2, 1))
        self.assertEqual(last["common"]["hits"]["prior"], 1)
        self.assertEqual(first["common"]["brier"]["prior"], 0.25)
        for key in ("direction", "brier"):
            decomposition = first["coverage"][key]
            self.assertAlmostEqual(
                decomposition["total"],
                sum(decomposition[k] for k in ("paired", "window_selection", "model_selection")),
            )
        self.assertAlmostEqual(first["coverage"]["direction"]["model_selection"], -0.5)
        p = NormalDist().cdf(1)
        up_error = p**2 - (1 - p) ** 2
        neutral_error = 0.5**2 - p**2
        deltas = [(up_error + neutral_error) / 2, -up_error]
        self.assertAlmostEqual(result["deltas"]["window"]["mean"], mean(deltas))
        self.assertAlmostEqual(result["deltas"]["window"]["se"], abs(deltas[0] - deltas[1]) / 2)
        self.assertEqual(result["totals"]["changed"], 0)
