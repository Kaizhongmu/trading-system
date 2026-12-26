"""Synthetic Part 1 trials. No local-mode journals, receipts or release calls."""
from importlib.util import find_spec
from math import exp, sin
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from trading_system.runtime import daily_shadow as trial
from trading_system.runtime.book import Book, selection
from trading_system.runtime.clock import et
from trading_system.runtime.daily_data import pin
from trading_system.runtime.engine import Engine
from trading_system.runtime.inputs import names

DEPS = all(find_spec(mod) for mod in ("mpmath", "jsonschema", "rfc3986_validator"))
START, FRI, MON, TUE = "2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08"
SETTINGS = selection("AA", "MB", "SC", ("PD", "PE"))


class JournalTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "case"
        self.book = Book(self.path, "fixture")
        self.addCleanup(lambda: self.book.close())
        self.engine = Engine(self.book, START, TUE)
        self.book.select(et(START, "00:00").isoformat(), **SETTINGS)

    def fill(self, late=False):
        calendar = [r for r in self.engine.calendar if r["open_at"] and r["session_date"] <= TUE][-74:]
        with self.book.transaction():
            for j, row in enumerate(calendar):
                d = row["session_date"]
                for i, s in enumerate(names(SETTINGS)):
                    opening = 70 + 3 * i + sin((i + 1) * j)
                    close = opening * exp(0.005 * sin(j * (2 + i) + 0.25))
                    if d == START and s == "AA":
                        close = opening
                    if d == FRI and s == "AA":
                        close = opening * 0.995
                    known = et(START, "18:00").isoformat() if late and d == START else row["close_at"]
                    self.engine.feed.put(
                        dict(
                            symbol=s,
                            fixture=True,
                            day=d,
                            kind="daily",
                            open=opening,
                            close=close,
                            high=max(opening, close) + 0.1,
                            low=min(opening, close) - 0.1,
                            volume=1000 + j,
                            source="synthetic",
                            available_at=known,
                            adjustment="adjusted",
                            adjustment_version="fixture-1",
                            pre_bps=2.0 + i,
                            pre_volume=100,
                            rv_bps2=80.0 + j,
                        )
                    )

    def tick(self, day, until="23:59", *, skip=()):
        for task in self.engine.tasks(day, SETTINGS):
            if (
                task.name in ("prepare", "activate", "review", "intake")
                and task.part not in skip
                and task.when <= et(day, until)
            ):
                self.engine.execute(task)
        return trial.summary(self.book, SETTINGS, et(day, until).isoformat())

    def test_registered_then_pair_sealed_no_shadow_credit(self):
        self.fill()
        reg = self.tick(START, "16:01")
        self.assertEqual(
            reg["status"],
            "REGISTERED",
            self.book.latest("part1_trial_error", et(START, "16:01").isoformat()),
        )
        self.assertEqual(reg["issued_days"], 0)
        self.assertIsNone(self.book.read("part1_candidate_issue", START))
        first = self.tick(START)
        self.assertEqual(first["status"], "FORWARD", first)
        self.assertTrue(first["card_ref"], first)
        current = self.tick(FRI, "09:00")
        self.assertEqual(current["issued_days"], 1, current)
        row = self.book.read("daily", FRI)
        issued = self.book.read("part1_candidate_issue", FRI)
        self.assertEqual(issued["current"], pin(row))
        self.assertEqual(issued["cost_gap"], "MISSING_DAILY_COST")
        self.assertIsNone(issued["direction"])
        self.assertEqual(row["settings"], SETTINGS)
        self.assertIsNone(trial.evidence(self.book, SETTINGS, FRI, row["at"])["samples"])
        after = self.tick(FRI)
        self.assertEqual(after["paired_days"], 1, after)
        self.assertEqual(after["oos_days"], 0)
        self.assertEqual(after["live_streak"], 0)
        self.assertEqual(after["shadow_days"], 0)
        self.assertIn("NON_LIVE_NO_CREDIT", after["reasons"])
        self.assertIn("MISSING_DAILY_COST", after["reasons"])
        seal = self.book.read("part1_candidate_evaluation", reg["candidate"] + "/" + FRI)
        self.assertEqual(seal["scores"]["trial"], seal["scores"]["stable"])
        self.assertIsNone(seal["admission"])
        self.assertIsNone(seal["net"])
        self.assertNotEqual(first["parent_baseline"], after["parent_baseline"])
        self.assertEqual(self.book.read("daily", FRI), row)
        self.assertIsNone(trial.research_card(self.book, SETTINGS, FRI, et(FRI, "23:59").isoformat()))
        expected = self.book.verify()
        self.book.close()
        self.book = Book(self.path, "fixture")
        self.engine = Engine(self.book, START, TUE)
        self.assertEqual(after, self.tick(FRI))
        self.assertEqual(self.book.verify(), expected)

    def test_late_review_waits_for_subsequent_v1(self):
        self.fill(late=True)
        before = self.tick(START, "16:01")
        self.assertIsNone(before["candidate"])
        self.assertEqual(self.book.read("review", START)["intraday"]["model"]["n"], 0)
        registered = self.tick(START)
        self.assertEqual(registered["status"], "REGISTERED", registered)
        self.assertIsNone(registered["card_ref"])
        self.tick(FRI)
        self.assertIsNone(self.book.read("part1_candidate_issue", FRI))
        self.assertEqual(self.tick("2026-12-06")["status"], "FORWARD")
        seen = self.tick(MON, "09:00")
        self.assertEqual(seen["issued_days"], 1, seen)
        self.assertEqual(seen["candidate"], registered["candidate"])
        self.assertEqual(seen["paired_days"], 0)
        self.assertEqual(self.book.read("review", START)["intraday"]["model"]["n"], 0)
        cp = self.book.read("daily", MON)
        issue = self.book.read("part1_candidate_issue", MON)
        self.assertEqual(cp["revision"], issue["revision"])
        self.assertEqual(cp["checkpoint"]["research"], issue["research"])
        alt = self.book.read("part1_candidate_card", issue["trial_ref"])
        self.assertEqual(alt["mu_id"], cp["card"]["mu_id"])
        self.assertNotEqual(alt["sigma_day"], cp["card"]["sigma_day"])

    def test_candidate_exception_cannot_affect_main(self):
        self.fill()
        self.tick(START, "16:01")
        with patch.object(trial, "_matching", side_effect=RuntimeError("sensitive context")):
            result = self.tick(START)
        self.assertIn("TRIAL_INPUT_ERROR", result["reasons"])
        self.assertIsNone(result["card_ref"])
        self.assertFalse(list(self.book.rows("part1_candidate_fit", et(FRI, "00:00").isoformat())))
        self.tick(FRI, "09:00")
        self.assertTrue(self.book.read("daily", FRI)["issued"])
        self.assertIsNone(self.book.read("part1_candidate_issue", FRI))
        self.book.verify()

    def receipt(self, kind, row, when=None):
        self.engine.feed.put(
            dict(fixture=True, kind=kind, record=row, available_at=when or row["available_at"])
        )

    def cost(self, day=FRI):
        at = et(day, "08:20").isoformat()
        common = dict(
            instrument_id="AA",
            time_bucket="OPEN_CLOSE",
            spread_bps=0.01,
            as_of=at,
            entry_slippage_bps=0.01,
            exit_slippage_bps=0.01,
            sample_count=1,
            sample_ref="case",
            cost_version="test",
            round_trip_bps=0.03,
            missing_reason=None,
        )
        costs = [dict(common, method=m) for m in ("historical_median", "stress_p75")]
        samples = [
            dict(
                id="x",
                instrument_id="AA",
                time_bucket="OPEN_CLOSE",
                available_at=at,
                entry_slippage_bps=0.01,
                exit_slippage_bps=0.01,
            )
        ]
        return dict(
            symbol="AA",
            day=day,
            instrument_id="AA",
            time_bucket="OPEN_CLOSE",
            verified_ref="cost/" + day,
            available_at=at,
            costs=costs,
            samples=samples,
        )

    def trade(self, day=FRI):
        clock = trial._session(day)
        return dict(
            symbol="AA",
            day=day,
            instrument_id="AA",
            time_bucket="OPEN_CLOSE",
            verified_ref="execution/" + day,
            source_ref="case",
            adjustment="adjusted",
            adjustment_version="fixture-1",
            cost_ref="cost/" + day,
            interruptions=[],
            available_at=clock["close_at"],
            entry=dict(executable=True, at=clock["open_at"], adjusted_price=50.0),
            exit=dict(executable=True, at=clock["close_at"], adjusted_price=50.2),
        )

    @unittest.skipUnless(DEPS, "cost schema dependencies")
    def test_actual_cost_trade_and_late_revision(self):
        self.fill()
        self.receipt("daily_cost", self.cost())
        self.receipt("daily_execution", self.trade())
        self.tick(START)
        self.tick(FRI, "09:00")
        issue = self.book.read("part1_candidate_issue", FRI)
        self.assertEqual(issue["cost_gap"], None)
        self.assertAlmostEqual(issue["cost"]["cost"], 0.03)
        self.assertIn(issue["direction"], (-1, 0, 1))
        self.receipt("daily_cost", dict(self.cost(), verified_ref="late"), et(FRI, "09:01").isoformat())
        self.tick(FRI, "16:01")
        proof = trial.evidence(self.book, SETTINGS, FRI, et(FRI, "16:01").isoformat())
        self.assertTrue(proof["samples"], proof)
        self.assertEqual(proof["cost_ref"], "cost/" + FRI)
        self.assertEqual(proof["execution_ref"], "execution/" + FRI)
        self.assertEqual(proof["net"], proof["stress"])
        self.assertIn("DIAGNOSTIC_INPUTS", proof["reasons"])
        self.receipt(
            "daily_execution", dict(self.trade(), verified_ref="later"), et(FRI, "23:59:01").isoformat()
        )
        state = self.tick(FRI)
        self.assertEqual(state["oos_days"], 0)
        self.assertEqual(state["shadow_days"], 0)
        later = trial.evidence(self.book, SETTINGS, FRI, et(MON, "12:00").isoformat())
        self.assertEqual(later, proof)
        with self.assertRaisesRegex(ValueError, "NON_LIVE_NO_CREDIT"):
            trial._attest(self.book, SETTINGS, state, proof, et(FRI, "23:59").isoformat())

    @unittest.skipUnless(DEPS, "cost schema dependencies")
    def test_invalid_execution_and_tampered_costs_have_no_net(self):
        clock = trial._session(FRI)
        cost = self.cost()
        cost["samples"][0]["entry_slippage_bps"] = 99.0
        self.receipt("daily_cost", cost)
        self.assertEqual(
            trial._cost(self.book, "AA", clock, et(FRI, "09:00").isoformat()),
            (None, "INVALID_DAILY_COST"),
        )
        issue = dict(
            cost=dict(ref="cost/" + FRI, cost=0.1, stress=0.2),
            symbol="AA",
            direction=1,
            at=et(FRI, "09:00").isoformat(),
        )
        self.receipt("daily_execution", self.trade())
        with self.assertRaisesRegex(ValueError, "DAILY_EXECUTION_SCOPE"):
            trial._trade(self.book, issue, clock, clock["close_at"], {"adjustment_version": "other"})
        self.receipt("daily_execution", dict(self.trade(), verified_ref="conflict"))
        with self.assertRaisesRegex(ValueError, "CONFLICTING_TRIAL_EVIDENCE"):
            trial._trade(self.book, issue, clock, clock["close_at"], {"adjustment_version": "fixture-1"})

    def test_late_cost_and_unissued_sessions_break_pairing(self):
        self.fill()
        self.receipt("daily_cost", self.cost(), et(FRI, "09:00:01").isoformat())
        self.tick(START)
        self.tick(FRI, "09:00")
        issue = self.book.read("part1_candidate_issue", FRI)
        self.assertEqual(issue["cost_gap"], "MISSING_DAILY_COST")
        self.tick(FRI)
        self.tick("2026-12-06", skip=("v1",))
        absent = self.tick(MON)
        self.assertIn("MISSING_PAIRED_ISSUE", absent["reasons"])
        self.assertEqual(absent["paired_days"], 1)
        self.assertEqual(absent["live_streak"], 0)
        self.assertFalse(absent["ready"])
        self.assertFalse(absent["orders"] or absent["production"])
        other = dict(SETTINGS, minutes=3)
        self.assertIsNone(trial.summary(self.book, other, et(MON, "23:59").isoformat())["candidate"])

    def test_warmup_ignores_trigger_and_rejects_unpinned_review(self):
        self.fill()
        self.book.initializing = True
        self.assertIsNone(self.tick(START)["candidate"])
        self.book.initializing = False
        review = self.book.read("review", START)
        review["part1_review"]["tasks"].append({"id": "unsupported"})
        result = []
        at = et(FRI, "00:00").isoformat()
        self.book.once(
            "altered",
            at,
            lambda: result.append(
                trial.register(book=self.book, settings=SETTINGS, at=at, review=review)
            ),
        )
        self.assertEqual(result[0]["status"], "ISOLATED_ERROR")
        self.assertEqual(result[0]["reasons"], ["TRIAL_REVIEW"])
        self.assertFalse(list(self.book.rows("part1_registration", at)))
        self.book.verify()


@unittest.skipUnless(DEPS, "paired significance dependencies")
class StatisticsTests(unittest.TestCase):
    """Pure arithmetic only. No journal, review file or signed evidence is created."""

    def data(self, n=60):
        d, rows = "2026-04-01", []
        for j in range(n):
            rows.append(
                dict(
                    day=d,
                    scores=dict(trial=0.05 + j / 1000, **{k: 0.0 for k in trial.CONTROLS}),
                    net=0.1 + j / 100,
                    stress=-0.1 + j / 100,
                )
            )
            d = trial._session(d)["next_session"]
        return rows

    def test_reserved_set_and_gate(self):
        rows = self.data()
        for bad in (rows[:-1], rows + rows[:1]):
            with self.assertRaisesRegex(ValueError, "OOS_WINDOW"):
                trial._screen(bad)
        with self.assertRaisesRegex(ValueError, "DUPLICATE_TRIAL_DAY"):
            trial._screen(rows[:-1] + rows[-2:-1])
        with self.assertRaisesRegex(ValueError, "OOS_ORDER"):
            trial._screen(list(reversed(rows)))
        summary = trial._screen(rows)
        self.assertFalse(summary["blockers"])
        self.assertEqual(set(summary["tests"]), set(trial.CONTROLS))
        self.assertEqual(summary["net"]["net_lift_bps"], 0.0)
        self.assertTrue(all(v["paired_sessions"] == 60 and v["t"] > 2 for v in summary["tests"].values()))
        for r in rows:
            r["scores"]["stable"] = r["scores"]["trial"]
        self.assertEqual(trial._screen(rows)["blockers"], ["OOS_STABLE"])
        for j, r in enumerate(rows):
            r["net"] = -0.5 - j / 100
        self.assertIn("OOS_T22", trial._screen(rows)["blockers"])
        for r in rows:
            r["net"] = 0.0
        self.assertFalse(trial._net_test(rows)["passed"])

    def test_shadow_requires_each_control_and_consecutive_sessions(self):
        rows = self.data(11)
        with self.assertRaisesRegex(ValueError, "SHADOW_SEQUENCE"):
            trial._shadow_check(rows[1:-1])
        with self.assertRaisesRegex(ValueError, "SHADOW_SEQUENCE"):
            trial._shadow_check(rows[:3] + rows[4:])
        self.assertFalse(trial._shadow_check(rows[1:])["blockers"])
        for row in rows:
            row["scores"]["market_beta"] = 0.2
        self.assertEqual(trial._shadow_check(rows[1:])["blockers"], ["S39_MARKET_BETA"])
        rows = self.data(10)
        for row in rows:
            row["scores"]["zero_return"] = row["scores"]["trial"]
        self.assertEqual(trial._shadow_check(rows)["blockers"], ["SHADOW_ZERO_RETURN"])

    def test_missing_resets_only_current_streak_and_withdraws_research_card(self):
        state = dict(
            status="VALIDATED_RESEARCH",
            live_streak=10,
            shadow_days=10,
            oos_days=60,
            effective_from=MON,
            ready=True,
            _last=FRI,
            _run=self.data(10),
            gap_counts={},
        )
        record = dict(day=MON, reasons=["NO_INDEPENDENT_DAILY_PIN"])
        trial._advance(state, record, TUE)
        self.assertFalse(state["ready"])
        self.assertEqual(state["live_streak"], 0)
        self.assertEqual(state["shadow_days"], 10)
        self.assertEqual(state["oos_days"], 60)
        self.assertEqual(state["status"], "SHADOW")
        self.assertFalse(state["_run"])
        with self.assertRaisesRegex(ValueError, "TRIAL_SEQUENCE"):
            trial._advance(state, record, TUE)

    def test_disjoint_windows_next_issue_only_and_rollback(self):
        rows = self.data(80)
        state = dict(
            status="FORWARD",
            _oos=[],
            _run=[],
            oos_days=0,
            shadow_days=0,
            live_streak=0,
            ready=False,
            effective_from=None,
        )
        for j, row in enumerate(rows):
            if j >= 70:
                row["scores"]["stable"] = 1.0
            target = trial._session(row["day"])["next_session"]
            trial._apply_sample(state, row, target)
            if j < 59:
                self.assertEqual(state["status"], "FORWARD")
            if j == 59:
                self.assertEqual(state["oos_days"], 60)
                self.assertEqual(state["shadow_days"], 0)
                self.assertFalse(state["_oos"])
                self.assertEqual(state["status"], "SHADOW")
            if j == 68:
                self.assertFalse(state["ready"])
            if j == 69:
                self.assertEqual(state["status"], "VALIDATED_RESEARCH")
                self.assertEqual(state["live_streak"], 10)
                self.assertLess(state["oos"]["last"], state["shadow"]["first"])
                self.assertEqual(state["effective_from"], rows[70]["day"])
            if state["status"] in trial.END:
                break
        self.assertIn(state["status"], trial.END)
        self.assertFalse(state["ready"])
        self.assertIsNone(state["effective_from"])

    def test_mismatch_makes_holdout_terminal(self):
        rows = self.data()
        state = dict(status="FORWARD", _oos=[], oos_days=0, ready=False, shadow_days=0)
        for row in rows:
            row["scores"]["market_beta"] = 0.5
            trial._apply_sample(state, row, trial._session(row["day"])["next_session"])
        self.assertEqual(state["status"], "REJECTED")
        self.assertIn("OOS_MARKET_BETA", state["reasons"])
        self.assertEqual(state["shadow_days"], 0)
        self.assertNotIn("shadow", state)
