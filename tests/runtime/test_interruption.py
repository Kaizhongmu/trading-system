"""QA23. Received-time minute versions in temporary, synthetic journals."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system.core import canonical, digest
from trading_system.runtime import restrictions, signal
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et
from trading_system.runtime.engine import Engine
from trading_system.slots import MINUTE
from test_application import FIRST, LAST, SETTINGS, fill
from test_signal import prior
from test_signal_review import example


class Interruption(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.open = et(FIRST, "09:30")

    def start(self, case="default"):
        self.book = Book(self.root / case, "fixture")
        self.addCleanup(self.book.close)
        self.book.select(et(FIRST, "00:00").isoformat(), **SETTINGS)
        self.engine = Engine(self.book, FIRST, LAST)
        self.feed = self.engine.feed
        fill(self.engine, n=16)

    def at(self, n, seconds=0):
        return (self.open + n * MINUTE + timedelta(seconds=seconds)).isoformat()

    def original(self, symbol, n):
        return self.feed.price(symbol, FIRST, self.at(n, 2), end=self.at(n))

    def interrupt(self, symbol, n, lag=3, *, flag=None):
        bar = self.original(symbol, n)
        notice = dict(
            kind="minute",
            fixture=True,
            symbol=symbol,
            day=FIRST,
            source="exchange-notice",
            start=self.at(n - 1),
            end=self.at(n),
            available_at=self.at(n, lag),
            **(flag or dict(halt_status="halted")),
        )
        self.feed.put(notice)
        self.feed.put(dict(bar, available_at=self.at(n, lag + 0.5)))
        return notice

    def slot(self, i):
        return self.book.read("slot", FIRST + "/" + str(i))

    def run_slot(self, i):
        self.engine.run(through=self.at(i * 2))
        task = next(
            t for t in self.engine.tasks(FIRST, SETTINGS) if t.name == "slot" and int(t.part) == i
        )
        ticks = iter((task.when, task.when + timedelta(seconds=1.9)))
        self.engine.clock = lambda: next(ticks)
        self.engine.execute(task)
        return self.slot(i)

    def test_halt_and_resume_survive_corrections_and_block_crossing_labels(self):
        self.start()
        self.interrupt("AAA", 4)
        self.interrupt("AAA", 5, flag=dict(halt_status="resumed"))
        self.engine.run(through=self.at(16, 8))
        at = self.at(16, 8)
        self.assertEqual(len(restrictions.trade_spans(self.feed, "AAA", FIRST, at)), 2)
        for n in (4, 5):
            self.assertIsNotNone(self.original("AAA", n))
            self.assertIsNone(self.feed.price("AAA", FIRST, at, end=self.at(n)))
        for i in (1, 2):
            self.assertEqual(self.slot(i)["prediction"]["gaps"], ["SYMBOL_HALTED_OR_WARMUP"])
        self.assertEqual(self.slot(3)["prediction"]["status"], "RESEARCH_DRIFT")
        self.assertEqual(self.slot(3)["features"]["quality"]["restart_minute"], 5)
        self.assertIsNone(self.slot(3)["features"]["raw"]["momentum_5m"])
        self.assertIsNotNone(self.slot(4)["features"]["raw"]["momentum_5m"])
        self.assertFalse(self.book.latest("incident", at))
        labels = {k for k, _, _ in self.book.rows("slot", at, labeled=True)}
        self.assertNotIn(FIRST + "/0", labels)
        from trading_system.runtime.result import project

        crossed = project(self.book, at, symbol="AAA", day=FIRST, slot=0)
        self.assertEqual(crossed["reason"], "WINDOW_INTERRUPTED")
        self.assertIsNone(crossed["prices"])
        self.assertIn(FIRST + "/3", labels)

    def test_later_anchor_notice_excludes_only_the_affected_pair_after_restart(self):
        from trading_system.runtime.result import project

        for code, index, reason in (
            ("AAA", 1, None),
            ("AAA", 2, "ANCHOR_INTERRUPTED"),
            ("BBB", 2, "ANCHOR_INTERRUPTED"),
            ("CCC", 2, "ANCHOR_INTERRUPTED"),
            ("AAA", 3, "WINDOW_INTERRUPTED"),
        ):
            with self.subTest(symbol=code, index=index):
                self.start(code + str(index))
                self.engine.run(through=self.at(2, 8))
                issued = self.slot(0)
                self.assertIsNotNone(issued["prediction"]["mean_bps"])
                self.interrupt(code, index, lag=(8 - index) * 60 + 4)
                at = self.at(8, 8)
                self.engine.run(through=at)
                expected = project(self.book, at, symbol="AAA", day=FIRST, slot=0)
                self.assertEqual(expected["reason"], reason)
                self.assertEqual(expected["points"][0]["actual_bps"] is None, bool(reason))
                self.assertEqual(self.book.recorded("slot", FIRST + "/0", at) is None, bool(reason))
                self.assertEqual(self.slot(0), issued)
                saved = self.book.verify()
                self.book.close()
                self.book = Book(self.root / (code + str(index)), "fixture")
                self.addCleanup(self.book.close)
                Engine(self.book, FIRST, LAST).run(through=at)
                self.assertEqual(expected, project(self.book, at, symbol="AAA", day=FIRST, slot=0))
                self.assertEqual(saved, self.book.verify())

    def test_training_drops_a_late_disputed_anchor_without_overwriting_the_label(self):
        self.start()
        at = self.at(10, 8)
        self.engine.run(through=at)
        ids = lambda clock: [x["slot"] for x in self.engine._samples(SETTINGS, clock)]
        key = FIRST + "/0"
        label = self.book.recorded("slot", key, at)
        self.assertIsNotNone(label)
        self.assertEqual(ids(at), [0, 1])
        self.interrupt("BBB", 2, lag=8 * 60 + 9)
        self.assertEqual(ids(at), [0, 1])
        self.assertEqual(ids(self.at(10, 9)), [1])
        self.assertEqual(self.book.recorded("slot", key, self.at(10, 10)), label)

    def test_label_uses_the_issued_series_and_never_a_faster_unrelated_print(self):
        from math import log
        from trading_system.runtime.result import project

        self.start()
        original = self.original("AAA", 8)
        other = dict(
            original,
            source="another-series",
            open=88,
            high=89,
            low=87,
            close=88,
            available_at=self.at(8, 1),
        )
        self.feed.put(other)
        self.engine.run(through=self.at(8, 8))
        key = FIRST + "/0"

        def view(at):
            return project(self.book, at, symbol="AAA", day=FIRST, slot=0)

        self.assertIsNone(view(self.at(7))["reason"])
        self.assertFalse(view(self.at(7))["window_ended"])
        self.assertTrue(view(self.at(8))["window_ended"])
        self.assertEqual(view(self.at(8))["reason"], "MINUTE_WINDOW_GAP")
        self.assertEqual(view(self.at(8, 1))["reason"], "LABEL_BASIS_MISMATCH")
        settled = view(self.at(8, 8))
        self.assertIsNone(settled["reason"])
        self.assertEqual(settled["prices"]["last"]["source"], original["source"])
        self.assertEqual(settled["prices"]["last"]["close"], original["close"])
        expected = 10000 * log(original["close"] / self.slot(0)["features"]["close"])
        self.assertAlmostEqual(settled["points"][0]["actual_bps"], expected)
        self.assertAlmostEqual(self.book.recorded("slot", key, self.at(8, 8))["actual_bps"], expected)
        self.book.verify()

    def test_single_competing_vendor_cannot_break_the_three_confirmed_prefixes(self):
        from trading_system.runtime.result import project

        for symbol, lag in [("AAA", 1), ("AAA", 3), ("BBB", 3), ("CCC", 3), ("AAA", 11)]:
            with self.subTest(symbol=symbol, lag=lag):
                self.start(symbol + str(lag))
                bar = self.original(symbol, 8)
                self.feed.put(
                    dict(
                        bar,
                        source="alternate",
                        open=90,
                        close=91,
                        low=89,
                        high=92,
                        available_at=self.at(8, lag),
                    )
                )
                self.engine.run(through=self.at(16, 8))
                self.assertEqual(
                    sum(self.slot(i)["prediction"]["mean_bps"] is not None for i in range(8)), 8
                )
                for i in (0, 3):
                    data = project(self.book, self.at(16, 8), symbol="AAA", day=FIRST, slot=i)
                    self.assertEqual(data["status"], "mature")
                    self.assertTrue(all(x["source"] == "fixture" for x in data["input_bars"]))
                    self.assertEqual(data["prices"]["last"]["source"], "fixture")
                self.assertFalse(self.book.latest("incident", self.at(16, 8)))
                self.book.verify()

    def test_two_complete_unbound_vendor_feeds_refuse_ambiguous_selection(self):
        self.start()
        for n in (1, 2):
            self.feed.put(dict(self.original("BBB", n), source="another", available_at=self.at(n, 3)))
        self.engine.run(through=self.at(2, 8))
        self.assertIn("MARKET_MINUTE_BASIS", self.slot(0)["prediction"]["gaps"])
        self.assertIn("HOLD_ALL", self.slot(0)["prediction"]["gaps"])
        self.assertIsNone(self.slot(0)["prediction"]["mean_bps"])

    def test_only_a_true_upstream_duplicate_keeps_the_first_receipt(self):
        from unittest.mock import patch
        from trading_system.runtime.inputs import Feed

        for different in (False, True):

            def mark(adapter, row, **kwargs):
                if row["kind"] == "minute":
                    row = dict(row, upstream_at=row["available_at"])
                return put(adapter, row, **kwargs)

            put = Feed.put
            with patch.object(Feed, "put", mark):
                self.start("change" if different else "repeat")
            self.engine.run(through=self.at(8, 8))
            original = self.original("AAA", 8)
            new = dict(original, available_at=self.at(8, 11))
            if different:
                new["close"] -= 0.001
            self.feed.put(new)
            self.engine.run(through=self.at(16, 8))
            slots = [self.slot(i)["prediction"] for i in range(8)]
            self.assertEqual(sum(s["mean_bps"] is not None for s in slots), 4 if different else 8)
            self.assertEqual("SYMBOL_MINUTE_LATE" in slots[-1]["gaps"], different)
            visible = self.feed.minutes(SETTINGS, self.at(16, 8), FIRST, self.at(16))["AAA"][7]
            self.assertEqual(visible, new if different else original)
            self.book.verify()

    def test_stop_after_target_end_does_not_cancel_the_closed_window(self):
        from trading_system.runtime import outcomes

        self.start()
        self.engine.run(through=self.at(2, 8))
        self.interrupt("AAA", 9)
        points, reason = outcomes.minute_targets(self.feed, self.slot(0), SETTINGS["peers"], self.at(11))
        self.assertIsNone(reason)
        self.assertEqual(len(points), 6)

    def test_open_cannot_be_replaced_and_indices_stop_globally(self):
        self.start()
        self.interrupt("AAA", 1, flag=dict(halted=True))
        self.interrupt("BBB", 6)
        self.interrupt("CCC", 6, flag=dict(halt_status="resumed"))
        self.engine.run(through=self.at(8, 8))
        self.assertIn("SYMBOL_OPEN_UNAVAILABLE", self.slot(1)["prediction"]["gaps"])
        self.assertIsNone(self.slot(1)["prediction"]["mean_bps"])
        for slot in (2, 3):
            rec = self.slot(slot)
            self.assertTrue(rec["features"]["quality"]["global_stop"])
            self.assertTrue(
                {"MARKET_HALT_STATUS", "SECTOR_HALT_STATUS", "HOLD_ALL"}.issubset(
                    rec["prediction"]["gaps"]
                )
            )

    def test_input_to_issue_veto_on_all_legs_with_exact_clocks(self):
        for symbol, cause, lag in (
            ("AAA", "SYMBOL_HALTED_OR_WARMUP", 9),
            ("BBB", "MARKET_HALT_STATUS", 9.9),
            ("CCC", "SECTOR_HALT_STATUS", 8.001),
            ("AAA", None, 9.901),
        ):
            with self.subTest(symbol=symbol, lag=lag):
                self.start(symbol + str(lag))
                self.interrupt(symbol, 2, lag)
                rec = self.run_slot(0)
                self.assertEqual(rec["input_cutoff"], self.at(2, 8))
                self.assertEqual(rec["at"], self.at(2, 9.9))
                self.assertFalse(rec["features"]["gaps"])
                p = rec["prediction"]
                self.assertEqual(p["mean_bps"] is None, bool(cause))
                self.assertEqual(self.book.verify()["pending"], int(not cause))
                self.assertEqual(len(list(self.engine._observed(SETTINGS, rec["at"]))), int(not cause))
                if cause:
                    self.assertIn(cause, p["gaps"])
                    self.assertIn("ISSUE_INTERRUPTION", p["gaps"])
                    self.assertIsNone(p["cost_bps"])
                    self.assertIsNone(rec["frozen"])
                    self.assertEqual("HOLD_ALL" in p["gaps"], symbol != "AAA")

    def test_repeated_old_minute_cannot_restart_a_recovered_window(self):
        self.start()
        notice = self.interrupt("AAA", 4)
        for lag in (7, 9):
            self.feed.put(dict(notice, available_at=self.at(8, lag)))
        rec = self.run_slot(3)
        self.assertIsNotNone(rec["prediction"]["mean_bps"])
        self.assertEqual(rec["features"]["quality"]["restart_minute"], 4)
        self.assertEqual(len(restrictions.trade_spans(self.feed, "AAA", FIRST, rec["at"])), 1)
        rows = self.feed.minutes(SETTINGS, rec["at"], FIRST, self.at(8))
        self.assertEqual(rows["AAA"][3]["available_at"], notice["available_at"])

    def test_notice_is_not_a_price_source_but_trading_basis_must_survive_the_reset(self):
        self.start()
        self.interrupt("AAA", 4)
        self.feed.put(dict(self.original("AAA", 8), source="other", available_at=self.at(8, 3)))
        self.engine.run(through=self.at(8, 8))
        self.assertIsNotNone(self.slot(2)["prediction"]["mean_bps"])
        self.assertIn("SYMBOL_MINUTE_BASIS", self.slot(3)["prediction"]["gaps"])
        self.assertIsNone(self.slot(3)["prediction"]["mean_bps"])

    def test_cost_and_flow_never_attach_to_a_disputed_price(self):
        self.start()
        session = self.engine.dates[FIRST]
        card = dict(prior(FIRST, 210, 2), symbol="AAA")
        tape = example(FIRST, session, 1)["row"]["execution"]
        for item in tape["costs"] + tape["samples"]:
            item["instrument_id"] = "AAA"
        cost = dict(
            verified_ref="unit",
            source="unit",
            instrument_id="AAA",
            slot=0,
            slot_end=self.at(2),
            effective_at=self.at(2),
            valid_until=self.at(3),
            available_at=self.at(2, 2),
            costs=tape["costs"],
            samples=tape["samples"],
        )
        base = dict(self.original("AAA", 2), spread_bps=0.1, available_at=self.at(2, 3))
        self.feed.put(base)
        self.feed.put(
            dict(
                kind="cost_evidence",
                fixture=True,
                available_at=self.at(2, 4),
                minute_ref=digest(canonical(base)),
                record=cost,
            )
        )
        self.feed.put(
            dict(
                base,
                available_at=self.at(2, 6),
                halted=True,
                flow_evidence={"bad": True},
                cost_evidence=cost,
            )
        )
        self.feed.put(dict(base, available_at=self.at(2, 7), cost_evidence=cost))
        for lag in (8, 6, 5):
            at = self.at(2, lag)
            rows = self.feed.minutes(SETTINGS, at, FIRST, self.at(2))
            final = rows["AAA"][-1]
            f = signal.features(settings=SETTINGS, at=at, session=session, minutes=rows, card=card)
            if lag < 6:
                self.assertEqual(f["cost_bps"], 0.3)
                self.assertFalse(f["gaps"])
            else:
                self.assertFalse(
                    {"close", "flow_evidence", "cost_evidence", "spread_bps"}.intersection(final)
                )
                self.assertIsNone(f["cost_bps"])
                self.assertEqual(f["gaps"], ["SYMBOL_HALTED_OR_WARMUP"])
