"""Isolated market tape, genuine six-minute issue path, no outcome data."""
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import instant
from trading_system.runtime import __main__ as cli
from trading_system.runtime import horizon_opening as opening, horizon_study as study, minute_bridge
from trading_system.runtime.book import Book, selection
from trading_system.runtime.clock import et
from trading_system.runtime.inputs import Feed, names
from trading_system.runtime.signal_factors import pin

from test_horizon_model import sample_slot
from test_signal import calendar, minutes

DAY, PRIOR = "2026-11-30", "2026-11-27"  # Monday following an early close.
SETTINGS = selection("TEST", "MKT", "SEC", minutes=2)
SESSIONS = {s["session_date"]: s for s in calendar()}


def tape(session, size):
    day = session["session_date"]
    data = minutes(session, size)
    for i, bar in enumerate(data["MKT"]):
        price = 100.0 if day == PRIOR else (102.0 if i < 29 else 100.98)
        bar.update(
            open=price,
            high=price,
            low=price,
            close=price,
            vwap=price,
            instrument_id="MKT",
            instrument_kind="market_index",
            venue_scope="fixture-index",
            price_basis="index_points",
            adjustment="index_points",
            currency="USD",
            adjustment_version=None,
            corporate_action_as_of=None,
            halt_status="not_applicable",
        )
    return data


def receipt(feed, trio, *, imported=True):
    """Simulate the typed projection and the receiver's separate import in a disposable book."""
    market = trio[1]
    for row in trio:
        feed.put(row)
    if imported:
        ref = minute_bridge._reference(names(SETTINGS)[:3], market["approval"], instant(market["end"]))
        feed.db.execute("INSERT INTO imports VALUES (?,?,?,?)", (ref, "minute", 3, None))
    feed._copy_market_receipt(feed, SETTINGS, market)


def source(day, size):
    data = tape(SESSIONS[day], size)
    for triple in zip(*data.values()):
        for b in triple:
            b.update(
                day=day,
                kind="minute",
                fixture=True,
                approval=pin(day),
                decision=pin(["decision", b["end"]]),
                receipt=pin(["receipt", b["end"]]),
                bar_hash=pin(b),
                envelope=pin(["envelope", b]),
                received_at=b["end"],
                upstream_at=b["end"],
                effective_from=b["end"],
                valid_until=None,
                stored_at=b["available_at"],
                checked_at=b["available_at"],
            )
    return list(zip(*data.values()))


class OpeningMarket(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.trios = [source(PRIOR, 210)[-1], *source(DAY, 30)]
        with patch("test_horizon_model.minutes", side_effect=tape):
            cls.slots = [sample_slot(DAY, n) for n in (358, 360, 384)]
            cls.short = [sample_slot(PRIOR, 204)]

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "run"

    def make(self, *, change=None, exclude=None, no_import=None, short=False):
        slots = self.short if short else self.slots
        daily = slots[0][1]
        day = daily["day"]
        with closing(Book(self.folder, "fixture")) as book:
            feed = Feed(book)
            with book.transaction():
                for i, triple in enumerate(deepcopy(self.trios) if not short else ()):
                    if i == exclude:
                        continue
                    if change:
                        change(i, triple[1])
                    receipt(feed, triple, imported=i != no_import)
            book.once(day, daily["at"], lambda: book.send("daily", day, daily))
            for row, _ in slots:
                key = f"{day}/{row['slot']}"
                book.once(key, row["at"], lambda: book.send("slot", key, row))
            book.verify()
        self.plan = dict(first=day, last=day, settings=SETTINGS, as_of=et(day, "17:00").isoformat())

    def read(self, day=DAY):
        with closing(Book(self.folder, "fixture", readonly=True)) as book, patch.object(
            study, "_mature", side_effect=AssertionError("no labels")
        ), patch.object(study, "_estimate", side_effect=AssertionError("no fitting")):
            before = book.verify()
            report = study.evaluate(
                book, self.plan, first=day, last=day, horizons=(6,), opening_market=True
            )
            self.assertEqual(book.verify(), before)
            self.assertNotIn("scores", report)
            self.assertFalse(report["promoted"] or report["production"] or report["live_shadow_days"])
            return report["days"][day]

    def test_signed_grid_prior_early_close_and_simple_return_decomposition(self):
        self.make()
        day = self.read()
        self.assertEqual((day["scheduled"], day["original_issued"]), (192, 3))
        self.assertEqual((day["tail_scheduled"], day["tail_issued"], day["available"]), (13, 2, 2))
        self.assertEqual(day["gaps"], {"PRIMARY_WITHHELD": 11})
        first, *missing, last = day["windows"]
        self.assertEqual(first["at"], et(DAY, "15:30").isoformat())
        self.assertEqual(last["horizon_end"], et(DAY, "16:00").isoformat())
        self.assertTrue(all(x["original_ref"] is None and x["feature"] is None for x in missing))
        for window, (row, _) in zip((first, last), self.slots[1:]):
            self.assertEqual(window["original_p_up"], row["prediction"]["p_up"])
            self.assertEqual(window["original_ref"], row["prediction"]["digest"])
        parts = first["feature"]
        self.assertEqual(parts, last["feature"])
        self.assertEqual(instant(parts["previous_close_at"]), et(PRIOR, "13:00"))
        self.assertEqual(instant(parts["available_at"]), et(DAY, "10:00:01"))
        self.assertAlmostEqual(parts["overnight"], 0.02)
        self.assertAlmostEqual(parts["open_to_1000"], -0.01)
        self.assertAlmostEqual(parts["previous_close_to_1000"], 0.0098)
        self.assertEqual(day, self.read())

    def test_clock_and_simulation_rejections(self):
        self.make()
        self.plan["initialization"] = {"bar_study": {"actual_latency": False}}
        self.assert_fallback("SIMULATED_BAR_CLOCK")
        with closing(Book(self.folder, "fixture", readonly=True)) as book:
            raw = self.slots[1][0]
            for change, reason in (
                (dict(input_cutoff=et(DAY, "09:59").isoformat()), "OPENING_NOT_CLOSED"),
                (
                    dict(
                        end=et(DAY, "15:56").isoformat(),
                        prediction=dict(horizon_end=et(DAY, "16:02").isoformat()),
                    ),
                    "OUTSIDE_TAIL",
                ),
            ):
                with self.assertRaisesRegex(ValueError, reason):
                    opening.opening_returns(Feed(book), SETTINGS, SESSIONS[DAY], dict(raw, **change))

    def assert_fallback(self, reason):
        item = self.read()
        self.assertEqual(item["available"], 0)
        self.assertEqual(item["gaps"], {"PRIMARY_WITHHELD": 11, reason: 2})
        first = item["windows"][0]
        self.assertIsNone(first["feature"])
        self.assertEqual(first["original_p_up"], self.slots[1][0]["prediction"]["p_up"])
        self.assertEqual(first["original_ref"], self.slots[1][0]["prediction"]["digest"])

    def test_prior_opening_clock_identity_and_import_fail_closed(self):
        folder = self.folder
        cases = (
            (dict(exclude=0), "MISSING_PREVIOUS_CLOSE"),
            (dict(exclude=1), "INCOMPLETE_OPENING"),
            (dict(exclude=23), "INCOMPLETE_OPENING"),
            (dict(no_import=29), "MISSING_OBSERVED_IMPORT"),
            (dict(change=lambda i, b: i == 0 and b.update(source="other")), "MARKET_SOURCE_CHANGED"),
            (
                dict(change=lambda i, b: b.update(instrument_kind="etf", halt_status="trading")),
                "MARKET_INDEX_REQUIRED",
            ),
            (dict(change=lambda i, b: b.update(instrument_kind="sector_index")), "MARKET_INDEX_REQUIRED"),
            (
                dict(change=lambda i, b: i == 30 and b.update(received_at=et(DAY, "10:05").isoformat())),
                "MARKET_RECEIPT_CLOCK",
            ),
            (
                dict(change=lambda i, b: i == 0 and b.update(available_at=et(DAY, "09:31").isoformat())),
                "PREVIOUS_CLOSE_LATE",
            ),
            (dict(change=lambda i, b: i == 30 and b.pop("checked_at")), "MARKET_RECEIPT_CLOCK"),
        )
        for i, (kwargs, reason) in enumerate(cases):
            with self.subTest(reason=reason, i=i):
                self.folder = folder / str(i)
                self.make(**kwargs)
                self.assert_fallback(reason)

    def test_revision_visible_only_after_first_issue_never_rewrites_that_window(self):
        self.make()
        original = self.read()
        correction = dict(self.trios[-1][1], close=200, high=200)
        with closing(Book(self.folder, "fixture")) as book:
            Feed(book).put(dict(correction, available_at=et(DAY, "16:12").isoformat()))
        self.assertEqual(self.read(), original)
        with closing(Book(self.folder, "fixture")) as book:
            Feed(book).put(dict(correction, available_at=et(DAY, "15:35").isoformat()))
        result = self.read()
        self.assertEqual(result["windows"][0], original["windows"][0])
        self.assertEqual(result["windows"][-1]["reason"], "SHADOW_MINUTE_CONFLICT")
        self.assertEqual(result["originals_ref"], original["originals_ref"])
        self.assertEqual(result["available"], 1)

    def test_previous_close_correction_only_vetoes_windows_that_know_it(self):
        self.make()
        before = self.read()
        with closing(Book(self.folder, "fixture")) as book:
            old = self.trios[0][1]
            Feed(book).put(dict(old, close=110, high=110, available_at=et(DAY, "15:44").isoformat()))
        after = self.read()
        self.assertEqual(after["windows"][0], before["windows"][0])
        self.assertEqual(after["windows"][-1]["reason"], "PREVIOUS_CLOSE_CONFLICT")

    def test_bridge_market_index_without_volume_requires_observed_copy(self):
        from test_minute_bridge import MinuteBridge, END, SECOND, SETTINGS as scope

        fixture = MinuteBridge()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.push()
        self.assertEqual(fixture.pull()["rows"], 3)
        bar = fixture.rows()["I"][0]
        self.assertIsNone(bar["volume"])
        with closing(Book(self.folder, "fixture")) as book:
            feed = Feed(book)
            feed.put(bar)
            with self.assertRaisesRegex(ValueError, "MISSING_OBSERVED_IMPORT"):
                opening._observed(feed, scope, bar, END + 8 * SECOND)
            with book.transaction():
                feed._copy_market_receipt(fixture.feed, scope, bar)
            opening._observed(feed, scope, bar, END + 8 * SECOND)
            with self.assertRaisesRegex(ValueError, "MISSING_OBSERVED_IMPORT"):
                opening._observed(feed, scope, dict(bar, close=1.5), END + 8 * SECOND)

    def test_early_close_no_shift(self):
        self.make(short=True)
        day = self.read(PRIOR)
        self.assertEqual(day["excluded"], "EARLY_CLOSE")
        self.assertEqual((day["scheduled"], day["original_issued"], day["available"]), (102, 1, 0))
        self.assertEqual(day["windows"], [])

    def test_cli_separates_only_the_existing_grid(self):
        args = [
            "trade",
            "horizon-study",
            "--run",
            "isolated",
            "--first",
            DAY,
            "--last",
            DAY,
            "--opening-market",
            "--horizons",
            "6",
        ]
        with patch("sys.argv", args), patch.object(study, "study", return_value={}) as run, patch.object(
            cli, "show"
        ):
            cli.main()
            self.assertTrue(run.call_args.kwargs["opening_market"])
        for invalid in (
            [*args, "15"],
            [*args, "--probability-mode", "residual-offset"],
            [*args, "--groups", "state"],
            ["trade", "start", "--opening-market"],
        ):
            with patch("sys.argv", invalid), patch.object(study, "study") as run, self.assertRaisesRegex(
                ValueError, "HORIZON_"
            ):
                cli.main()
            run.assert_not_called()
