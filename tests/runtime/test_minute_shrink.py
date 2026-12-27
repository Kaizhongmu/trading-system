"""A frozen prior is independent of W6 availability. No real data or replay credentials."""
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from statistics import NormalDist
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system.core import canonical
from trading_system.runtime import minute_shrink as shrink
from trading_system.runtime.book import Book
from trading_system.runtime.engine import Engine
from test_application import FIRST, LAST, SETTINGS, fill
from test_minute_residual import reseal
from test_recovery import stamp

THIRD = "2026-12-01"


class FrozenWeight(TestCase):
    def test_day_weighting_flat_and_missing_window(self):
        points = [
            (FIRST, 2, 0, 2, 2),
            (FIRST, 0, 0, 2, 2),
            (FIRST, 3, 0, 2, None),
            (LAST, -1, 0, 4, 2),
        ]
        state = shrink.fit_points(points)
        # Day 1 gives (xx,xy)=(1,.5), day 2 gives (.25,-.125).
        expected = 0.1875 / (0.625 + 0.01)
        self.assertAlmostEqual(state["coefficient"], expected)
        self.assertEqual(state["prior_up"], 0.5)
        self.assertEqual((state["samples"], state["prior_samples"]), (3, 3))
        issue = shrink.apply(1, 2, -3, state)
        self.assertAlmostEqual(issue["mean_bps"], 1 - 4 * expected)
        self.assertAlmostEqual(issue["p_up"], NormalDist().cdf((1 - 4 * expected) / 2))
        self.assertEqual(shrink.apply(1, 2, None, state)["mean_bps"], 1)
        missing = shrink.fit_points([*points[:3], (LAST, -1, 0, 4, None)])
        self.assertEqual(missing["prior_up"], 0.5)
        self.assertIsNone(missing["coefficient"])
        self.assertEqual(shrink.apply(1, 2, -3, missing)["status"], "fallback")
        for actual, expected in [(-5, 0), (100, 1)]:
            fit = shrink.fit_points([(d, actual, 0, 1, 1) for d in (FIRST, LAST)])
            self.assertEqual(fit["coefficient"], expected)
        for invalid in [(FIRST, 2, 0, 0, 1), (FIRST, float("nan"), 0, 1, 1), (LAST, 2, 0, 1, True)]:
            with self.assertRaises(ValueError):
                shrink.fit_points([invalid])

    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name) / "fixture"
        with closing(Book(cls.root, "fixture")) as book:
            book.select(stamp(), **SETTINGS)
            engine = Engine(book, FIRST, THIRD)
            fill(engine, n=16)
            # Extend only the synthetic opening rows. Keep the Friday short day and weekend.
            with book.transaction():
                for day in (LAST, THIRD):
                    for i in range(9 if day == LAST else 1, 17):
                        for symbol in ("AAA", "BBB", "CCC"):
                            row = engine.feed.price(
                                symbol, FIRST, stamp(t="10:00"), end=stamp(t=f"09:{30+i}")
                            )
                            engine.feed.put(
                                {
                                    k: v.replace(FIRST, day) if isinstance(v, str) else v
                                    for k, v in row.items()
                                }
                            )
            cls.past = []
            for day in (FIRST, "2026-11-28", "2026-11-29", LAST, THIRD):
                # Only preparation and the opening eight task slots per session.
                for task in engine.tasks(day, SETTINGS):
                    if task.name in ("calendar", "prepare", "activate", "intake") or (
                        task.name == "slot" and int(task.part) < 8
                    ):
                        engine.execute(task)
                daily = book.read("daily", day)
                if not daily:
                    continue
                rows = [book.read("slot", f"{day}/{i}") for i in range(8)]
                if day == THIRD:
                    cls.current = daily
                    cls.rows = rows
                else:
                    cls.past.extend(
                        (daily, row, book.recorded("slot", f"{day}/{i}", stamp(day, "09:46:08")))
                        for i, row in enumerate(rows)
                    )
            cls.frozen = shrink.freeze(book, cls.current)

    def test_reopen_and_recompute_from_same_prefix(self):
        frozen = self.frozen
        self.assertEqual(frozen, shrink.fit("fixture", self.current, self.past))
        self.assertEqual(frozen["dates"], [FIRST, LAST])
        self.assertEqual((frozen["samples"], frozen["prior_samples"]), (6, 10))
        with closing(Book(self.root, "fixture", readonly=True)) as book:
            self.assertEqual(frozen, shrink.freeze(book, self.current))
            book.initializing = True
            self.assertIsNone(shrink.freeze(book, self.current))
        no_windows = [
            (d, {k: v for k, v in r.items() if k != "window_comparison"}, y) for d, r, y in self.past
        ]
        prior = shrink.fit("fixture", self.current, no_windows)
        self.assertEqual(prior["prior_samples"], 10)
        self.assertEqual(prior["prior_up"], frozen["prior_up"])
        self.assertIsNone(prior["coefficient"])

    def test_cutoff_warmup_and_ineligible_labels(self):
        now = self.current
        first, row, label = self.past[2]
        past = [*self.past[:2], *self.past[3:]]
        without = shrink.fit("fixture", now, [*past, (first, row, None)])
        self.assertEqual((without["samples"], without["prior_samples"]), (5, 9))
        for invalid in (
            dict(label, available_at=now["at"]),
            dict(label, available_at=stamp(THIRD, "10:00")),
            dict(label, available_at=row["at"]),
            dict(label, end=row["end"]),
            dict(label, input_cutoff=row["at"]),
            dict(label, actual_bps=float("inf")),
        ):
            self.assertEqual(shrink.fit("fixture", now, [*past, (first, row, invalid)]), without)
        bootstrap = shrink.fit("fixture", now, self.past[:8])
        self.assertEqual(bootstrap["gap"], "SHORT_SHRINK_HISTORY")
        self.assertIsNone(bootstrap["prior_up"])
        self.assertEqual(
            shrink.fit("fixture", now, [*self.past, (now, self.rows[2], label)]), self.frozen
        )
        warm = deepcopy(row)
        warm["prediction"]["model_used"] = "WARMUP_DRIFT"
        reseal(warm["prediction"])
        for d, r in (
            (first, warm),
            (first, dict(row, symbol="XXX")),
            (first, dict(row, selection="invalid")),
            (first, dict(row, day=LAST)),
            (dict(first, initialization=True), row),
            (dict(first, card=dict(first["card"], version="other")), row),
        ):
            self.assertEqual(shrink.fit("fixture", now, [(d, r, label)])["prior_samples"], 0)

    def test_current_issue_binds_activation_and_rechecks_window(self):
        daily = dict(self.current, minute_shrink_fit=self.frozen)
        row = self.rows[2]
        previous = self.rows[:2]
        before = canonical([daily, row, previous])
        trial = shrink.comparison("fixture", row, daily, previous)
        self.assertEqual(trial["status"], "research")
        self.assertEqual(trial["fit_digest"], self.frozen["digest"])
        self.assertEqual(canonical([daily, row, previous]), before)
        signed = dict(row, shrink_comparison=trial)
        self.assertEqual(shrink.recorded("fixture", signed, daily, previous), trial)
        blocked = shrink.comparison("fixture", self.rows[0], daily, [])
        self.assertEqual(blocked["status"], "fallback")
        self.assertEqual(blocked["prior_up"], trial["prior_up"])
        self.assertEqual(blocked["mean_bps"], self.rows[0]["prediction"]["mean_bps"])
        self.assertIsNone(shrink.recorded("fixture", signed, daily, previous[::-1]))
        self.assertIsNone(
            shrink.recorded("fixture", dict(signed, shrink_comparison=None), daily, previous)
        )
        for mode, d, r in (
            ("replay", daily, signed),
            ("local", daily, signed),
            ("fixture", dict(daily, minute_residual_parameters=None), signed),
            ("fixture", dict(daily, minute_shrink_fit=None), signed),
            ("fixture", dict(daily, minute_shrink_fit=dict(self.frozen, prior_up=0.123)), signed),
            ("fixture", dict(daily, day=LAST), signed),
            ("fixture", daily, dict(signed, symbol="XXX")),
            (
                "fixture",
                daily,
                dict(signed, window_comparison=dict(row["window_comparison"], p_up=0.123)),
            ),
            ("fixture", daily, dict(signed, shrink_comparison=dict(trial, mean_bps=3123))),
        ):
            self.assertIsNone(shrink.recorded(mode, r, d, previous))

    def test_known_interruption_removes_pair_but_not_later_receipts(self):
        from trading_system.runtime.inputs import Feed
        from trading_system.runtime.minute_resume import record_veto
        from trading_system.core import instant

        # Independent synthetic journal. No mutation of the original activation.
        with TemporaryDirectory() as folder, closing(
            Book(self.root, "fixture", readonly=True)
        ) as src, closing(Book(Path(folder) / "alerts", "fixture")) as b:
            src.conn.backup(b.conn)
            feed = Feed(b)

            def interrupt(n, when):
                feed.put(
                    dict(
                        kind="minute",
                        fixture=True,
                        day=FIRST,
                        symbol=SETTINGS["market"],
                        source="exchange-notice",
                        start=stamp(FIRST, f"09:{29+n}"),
                        end=stamp(FIRST, f"09:{30+n}"),
                        available_at=when,
                        halt_status="halted",
                    )
                )

            key = FIRST + "/0"
            label = b.recorded("slot", key, self.current["at"])
            self.assertIsNotNone(label)
            interrupt(4, stamp(THIRD, "09:01"))
            self.assertEqual(shrink.freeze(b, self.current), self.frozen)
            # Friday's 09:32 market anchor is withdrawn after grading and before lock.
            # That costs one direction label and the 09:36 W6 fit, not the 09:36 prior.
            interrupt(2, stamp(THIRD, "08:50"))
            filtered = shrink.freeze(b, self.current)
            self.assertEqual((filtered["prior_samples"], filtered["samples"]), (9, 5))
            self.assertEqual(b.recorded("slot", key, self.current["at"]), label)
            record_veto(b, instant(stamp(FIRST, "09:34")), stamp(THIRD, "08:55"), "LATE_CORRECTION")
            kept = shrink.freeze(b, self.current)
            self.assertEqual((kept["prior_samples"], kept["samples"]), (5, 3))
            self.assertIsNone(kept["prior_up"])
            self.assertIsNone(kept["coefficient"])
