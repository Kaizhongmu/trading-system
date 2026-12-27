"""Q31/S36 at the scheduler boundary. The tape and its approval live separately."""
from datetime import timedelta
from math import log
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system.core import canonical, instant
from trading_system.runtime import approved_view as view, approved_execution as execution
from trading_system.runtime.book import Book
from trading_system.runtime.outcomes import bind
from trading_system.shadow_exchange import store_new
from trading_system.slots import HORIZON

if __package__:
    from .approved_slot_fixture import Sample, DAY, et
    from .test_approved_cost import costs
else:
    from approved_slot_fixture import Sample, DAY, et
    from test_approved_cost import costs


def evidence(s, r, *, attest=True, at="17:05", alter=None, conflict=False, level=None):
    issue = r["forecast"]
    slot = r["slot"]
    session = s.e.dates[DAY]
    bar = r["anchors"]["equity"]
    (c,) = [p for p in s.e.feed.envelopes("cost_evidence", r["at"]) if p[1]["slot"] == slot]
    entry = instant(r["at"]) + timedelta(seconds=2)
    exit_at = entry + HORIZON
    levels = (100.0, 101.0, 99.0) if level is None else (level, level + 0.6 - 1 / 600, level + 0.6)
    points = [
        dict(at=t.isoformat(), adjusted_price=px, session="regular")
        for t, px in zip((entry, exit_at - timedelta(seconds=1), exit_at), levels)
    ]
    observed = et(DAY, at)
    when = observed.isoformat()
    proof_time = (observed + timedelta(seconds=2)).isoformat()
    item = dict(
        day=DAY,
        symbol="AA",
        slot=slot,
        verified_ref="run/" + str(slot),
        instrument_id="AA",
        venue_scope="A",
        source_ref="executable",
        currency=bar["currency"],
        adjustment="adjusted",
        adjustment_version=bar["adjustment_version"],
        forecast_id=issue["forecast_id"],
        issued_at=r["at"],
        opening_pin=s.op,
        minute_ref=bar["bar_hash"],
        costs=c[1]["costs"],
        samples=c[1]["samples"],
        corporate_action_as_of=session["open_at"],
        points=points,
        interruptions=[],
        complete_through=exit_at.isoformat(),
        available_at=when,
    )
    if alter:
        item.update(alter)
    s.e.feed.put(dict(kind="execution", fixture=True, record=item, available_at=when))
    if conflict:
        s.e.feed.put(
            dict(
                kind="execution", fixture=True, record=dict(item, verified_ref="other"), available_at=when
            )
        )
    if attest:
        tape = {
            k: item[k]
            for k in (
                "instrument_id",
                "source_ref",
                "adjustment_version",
                "corporate_action_as_of",
                "complete_through",
                "available_at",
                "interruptions",
                "points",
            )
        }
        tape.update(price_basis=item["adjustment"], session_date=DAY)
        receipt = bind(
            [issue, session, tape, item["costs"], item["samples"], str(slot), "linear", proof_time]
        )
        stamp = dict(
            schema="reviewed-control/1",
            fixture=True,
            opening_pin=s.op,
            day=DAY,
            symbol="AA",
            kind="execution",
            payload=bind(item),
            reviewer=s.plan["reviewer"],
            slot=slot,
            verified_at=proof_time,
            complete=True,
            review_ref=item["verified_ref"],
            execution_digest=receipt,
        )
        store_new(s.verifier / ("execution-" + str(slot) + ".json"), canonical(stamp))
    return item


class Execution(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve() / "fixture"
        self.b = Book(self.path, "fixture")
        self.addCleanup(lambda: self.b.close())
        self.s = Sample(self.b, alter=dict(controls={"execution": ["A", "executable"]}))
        self.day = self.s.activate()
        self.assertTrue(self.day["slot_ready"], self.day["gaps"])
        self.r = costs(self.s, 0, spread=0.01)
        self.assertEqual(self.r["forecast"]["cost"]["direction"], "DOWN")

    def read(self, time):
        return view.project(self.b, et(DAY, time).isoformat(), symbol="AA", day=DAY, slot=0)

    def test_execution_after_review_nightly_handoff_and_restart(self):
        s = self.s
        row = evidence(s, self.r)
        s.e.execute(s.jobs["review", ""])
        first = self.read("16:02")
        self.assertEqual(first["executions"]["revision"], "close")
        self.assertEqual(first["executions"]["execution"]["gaps"]["NO_EXECUTION"], 1)
        self.assertNotIn("execution", first)
        s.e.execute(s.jobs["intake", ""])
        s.e.execute(s.jobs["prepare", "v1"])
        result = self.read("23:59")
        self.assertEqual(result["issue"], first["issue"])
        self.assertIsNone(result["label"])
        self.assertEqual(result["executions"]["execution"]["completed"], 1)
        self.assertIsNone(result["executions"]["net_return"])
        self.assertEqual(result["executions"]["revision"], "night")
        trade = result["execution"]["outcome"]
        self.assertEqual(trade["status"], "MEASURED")
        self.assertEqual(trade["entry_at"], row["points"][0]["at"])
        self.assertEqual(trade["exit_at"], row["points"][2]["at"])
        self.assertAlmostEqual(trade["net_bps"], -1e4 * log(0.99) - 0.03)
        point = dict(
            slot=0,
            row=dict(
                features=dict(quality=dict(cost_receipt=self.r["cost_proof"])),
                prediction=dict(forecast_id=self.r["forecast"]["forecast_id"]),
            ),
        )
        execution.attach_training(self.b, self.day, [point], et(DAY, "23:59").isoformat())
        self.assertEqual(point["row"]["execution"], row)
        previous = self.b.verify()
        self.b.close()
        self.b = Book(self.path, "fixture")
        s.reopen(self.b)
        self.assertFalse(s.e.execute(s.jobs["prepare", "v1"]))
        self.assertEqual(self.b.verify(), previous)
        self.assertEqual(self.read("23:59"), result)
        self.assertEqual(self.read("16:02"), first)

    def test_no_permission_no_payoff(self):
        evidence(self.s, self.r, attest=False)
        self.s.e.execute(self.s.jobs["prepare", "v1"])
        report = self.read("23:59")
        self.assertNotIn("execution", report)
        self.assertEqual(report["executions"]["reasons"], {"NO_CONTROL_REVIEW": 1})

    def test_mismatched_issue_despite_witness(self):
        evidence(self.s, self.r, alter=dict(forecast_id="wrong"))
        self.s.e.execute(self.s.jobs["prepare", "v1"])
        report = self.read("23:59")
        self.assertNotIn("execution", report)
        self.assertEqual(report["executions"]["reasons"], {"SHADOW_EXECUTION_SCOPE": 1})

    def test_after_close_capture_when_review_arrives_later(self):
        e = self.s.e
        e.execute(self.s.jobs["review", ""])
        evidence(self.s, self.r, at="23:58:45")
        when = et(DAY, "23:58:45")
        e.clock = lambda: when
        key = DAY + "/0"
        self.assertIsNone(execution.poll(e, et(DAY, "15:59")))
        self.assertEqual(execution.poll(e, when, True), {"0": "SHADOW_CONTROL_REVIEW"})
        self.assertIsNone(self.b.read(execution.TRADE, key))
        when += timedelta(seconds=3)
        self.assertEqual(execution.poll(e, when), {})
        item = self.b.read(execution.TRADE, key)
        self.assertEqual(item["at"], when.isoformat())
        self.assertIsNone(execution.poll(e, when))
        when = et(DAY, "23:59:00.398")
        self.assertIsNone(execution.poll(e, when, True))
        e.execute(self.s.jobs["prepare", "v1"])
        result = self.read("23:59:05")
        self.assertEqual(result["execution"], item)
        self.assertEqual(result["executions"]["revision"], "night")
        self.assertNotIn("execution", self.read("23:58:55"))
        self.b.verify()

    def test_conflict_after_close_before_night(self):
        e = self.s.e
        original = evidence(self.s, self.r, at="16:00:20")
        e.execute(self.s.jobs["review", ""])
        first = self.read("16:02")
        self.assertIn("execution", first)
        e.feed.put(
            dict(
                kind="execution",
                fixture=True,
                available_at=et(DAY, "17:00").isoformat(),
                record=dict(original, verified_ref="conflict"),
            )
        )
        e.execute(self.s.jobs["prepare", "v1"])
        latest = self.read("23:59")
        self.assertEqual(latest["executions"]["reasons"], {"SHADOW_EXECUTION_CONFLICT": 1})
        self.assertNotIn("execution", latest)
        self.assertEqual(self.read("16:02"), first)
        self.assertIsNone(latest["executions"]["net_return"])

    def test_interruption_between_label_and_exit(self):
        item = evidence(self.s, self.r)
        observed = et(DAY, "17:06").isoformat()
        proof = execution.src._read(self.s.verifier / "execution-0.json", missing="ABSENT")
        start = instant(item["points"][-1]["at"]) - timedelta(seconds=1)
        self.assertGreater(start, instant(self.r["end"]) + HORIZON)
        with self.assertRaisesRegex(ValueError, "SHADOW_EXECUTION_INTERRUPTED"):
            execution._unpack(
                self.day, self.r, item, self.s.e.dates[DAY], observed, proof, [(start, None)]
            )

    def test_next_day_is_not_a_backdate_window(self):
        from trading_system.runtime.clock import Task
        from trading_system.runtime.approved_training import prepare
        from unittest.mock import patch

        e = self.s.e
        t = Task(et("2026-04-01", "23:59"), "prepare", "2026-04-01", "v1")
        self.assertFalse(execution.active(e, DAY, t.when))
        self.assertFalse(execution.active(e, "2026-04-04", t.when))
        # A holiday gap where the next open session is still the original target.
        days = {DAY: e.dates[DAY]}
        with patch("trading_system.runtime.signal_training.schedule", return_value=(days, t.target)):
            self.b.once(t.key, t.when.isoformat(), lambda: prepare(e, t))
        self.assertIsNone(self.b.read(execution.SUMMARY, DAY + "/night"))
        self.assertEqual(self.b.read("approved_training", t.key)["decision"], "RETAIN")

    def test_later_cost_conflict_keeps_close_and_price_but_excludes_execution_and_training_cost(self):
        from trading_system.core import decode
        from trading_system.runtime.approved_training import _current_inputs

        s = self.s
        evidence(s, self.r, at="16:00:20")
        s.e.execute(s.jobs["review", ""])
        first = self.read("16:02")
        self.assertEqual(first["execution"]["outcome"]["status"], "MEASURED")
        data = self.b.conn.execute("SELECT data FROM inputs WHERE kind='cost_evidence'").fetchone()
        receipt = decode(data[0])
        at = et(DAY, "17:00").isoformat()
        s.e.feed.put(dict(receipt, available_at=at, record=dict(receipt["record"], verified_ref="other")))
        s.e.execute(s.jobs["prepare", "v1"])
        self.assertEqual(self.read("16:02"), first)
        latest = self.read("23:59")
        self.assertEqual(first["issue"], latest["issue"])
        self.assertNotIn("execution", latest)
        self.assertEqual(latest["executions"]["reasons"], {"SHADOW_COST_CHANGED": 1})
        proof = self.r["cost_proof"]
        doc = dict(points=[dict(cost=proof, issued=self.r["at"], end=self.r["end"])])
        for time, valid in (("16:02", True), ("17:00", False)):
            stamp = et(DAY, time).isoformat()
            point = dict(
                slot=0,
                cost=proof["round_trip_bps"],
                row=dict(
                    features=dict(quality=dict(cost_receipt=proof)),
                    prediction=dict(forecast_id=self.r["forecast"]["forecast_id"]),
                ),
            )
            _current_inputs(s.e.feed, self.day, doc, [point], stamp, None)
            self.assertEqual(point["cost"] is not None, valid)
            execution.attach_training(self.b, self.day, [point], stamp)
            self.assertEqual("execution" in point["row"], valid)
        self.b.verify()

    def test_overlapping_positions_do_not_create_missing_fills(self):
        evidence(self.s, self.r)
        f = costs(self.s, 1, spread=0.01)["forecast"]
        self.assertEqual(f["cost"]["direction"], "DOWN")
        self.s.e.execute(self.s.jobs["prepare", "v1"])
        report = view.project(self.b, et(DAY, "23:59").isoformat(), symbol="AA", day=DAY, slot=1)
        self.assertEqual(report["excluded_execution"], "OVERLAP")
        self.assertEqual(report["executions"]["reasons"], {})
        self.assertEqual(report["executions"]["execution"]["counts"]["overlap_skipped"], 1)

    def test_overlapping_tapes_for_alternative_models_do_not_double_count(self):
        evidence(self.s, self.r)
        second = costs(self.s, 1, spread=0.01)
        evidence(self.s, second)
        self.s.e.execute(self.s.jobs["prepare", "v1"])
        report = view.project(self.b, et(DAY, "23:59").isoformat(), symbol="AA", day=DAY, slot=1)
        self.assertEqual(report["excluded_execution"], "OVERLAP")
        self.assertEqual(report["execution"]["forecast"], second["forecast"]["forecast_id"])
        self.assertEqual(report["executions"]["execution"]["completed"], 1)
        self.assertEqual(report["executions"]["execution"]["counts"]["overlap_skipped"], 1)

    def test_withdrawal_changes_next_revision_and_training_only(self):
        s = self.s
        evidence(s, self.r, at="16:00:20")
        s.e.execute(s.jobs["review", ""])
        first = self.read("16:02")
        self.assertEqual(first["execution"]["outcome"]["status"], "MEASURED")
        (s.verifier / "execution-0.json").rename(s.verifier / "withdrawn.snapshot")
        self.b.close()
        self.b = Book(self.path, "fixture")
        s.reopen(self.b)
        self.assertEqual(execution.poll(s.e, et(DAY, "17:00"), True), {"0": "NO_CONTROL_REVIEW"})
        s.e.execute(s.jobs["prepare", "v1"])
        report = self.read("23:59")
        self.assertEqual(self.read("16:02"), first)
        self.assertNotIn("execution", report)
        self.assertEqual(report["executions"]["reasons"], {"NO_CONTROL_REVIEW": 1})
        self.assertEqual(report["executions"]["execution"]["completed"], 0)
        point = dict(
            slot=0,
            row=dict(
                features=dict(quality=dict(cost_receipt=self.r["cost_proof"])),
                prediction=dict(forecast_id=self.r["forecast"]["forecast_id"]),
            ),
        )
        execution.attach_training(self.b, self.day, [point], et(DAY, "23:59").isoformat())
        self.assertNotIn("execution", point["row"])

    def test_late_night_job_uses_its_own_summary_without_moving_the_cutoff(self):
        from trading_system.runtime import approved_training
        from unittest.mock import patch

        s = self.s
        first = evidence(s, self.r, at="16:00:20")
        r2 = costs(s, 1, spread=0.01)
        second = evidence(s, r2, at="17:00:20")
        s.e.execute(s.jobs["review", ""])
        (s.verifier / "execution-0.json").rename(s.verifier / "withdrawn.snapshot")
        execution.poll(s.e, et(DAY, "17:01"), True)
        task = s.jobs["prepare", "v1"]
        s.e.clock = lambda: task.when + timedelta(milliseconds=398)

        def points():
            return [
                dict(
                    slot=i,
                    row=dict(
                        features=dict(quality=dict(cost_receipt=r["cost_proof"])),
                        prediction=dict(forecast_id=r["forecast"]["forecast_id"]),
                    ),
                )
                for i, r in enumerate((self.r, r2))
            ]

        inside = points()
        previous = approved_training._panels

        def probe(book, settings, dates, through, cutoff, root):
            execution.attach_training(book, root, inside, cutoff.isoformat())
            return previous(book, settings, dates, through, cutoff, root)

        with patch.object(approved_training, "_panels", side_effect=probe):
            s.e.execute(task)
        self.assertEqual([x["row"].get("execution") for x in inside], [None, second])
        historical = points()
        execution.attach_training(self.b, self.day, historical, task.when.isoformat())
        self.assertEqual([x["row"].get("execution") for x in historical], [first, None])
        night = self.b.read(execution.SUMMARY, DAY + "/night")
        self.assertEqual(self.b.read("approved_training", task.key)["execution_review"], night["version"])
        self.assertEqual(instant(night["at"]), s.e.clock())
        self.assertEqual(instant(night["cutoff"]), task.when)

    def test_only_overlap_receipt_withdrawn(self):
        s = self.s
        evidence(s, self.r, at="16:00:20")
        evidence(s, costs(s, 1, spread=0.01), at="16:00:20")
        s.e.execute(s.jobs["review", ""])
        (s.verifier / "execution-1.json").rename(s.verifier / "withdrawn.snapshot")
        s.e.execute(s.jobs["prepare", "v1"])

        def show(stamp):
            return view.project(self.b, et(DAY, stamp).isoformat(), symbol="AA", day=DAY, slot=1)

        first = show("16:02")
        second = show("23:59")
        self.assertIn("execution", first)
        self.assertNotIn("execution", second)
        self.assertEqual(second["excluded_tape"], "NO_CONTROL_REVIEW")
        self.assertEqual(second["excluded_execution"], "OVERLAP")
        self.assertEqual(first["executions"]["execution"], second["executions"]["execution"])
        self.assertEqual(first["executions"]["execution"]["counts"]["overlap_skipped"], 1)

    def test_two_channels_with_same_symbol_and_slot(self):
        from trading_system.runtime import review_io, signal_checks

        original = evidence(self.s, self.r, at="16:00:20")
        feed = self.s.e.feed
        at = et(DAY, "17:00").isoformat()
        self.assertFalse(review_io.executions(feed, "AA", at))
        f = dict(
            scope=["AA", "MB", "SC", 2],
            available_at=self.r["at"],
            quality=dict(cost_receipt=self.r["cost_proof"]),
        )
        p = dict(day=DAY, slot=0, cost=0.03, row=dict(execution=original, features=f))
        self.assertIsNone(
            signal_checks._execution(
                p, instant(self.r["at"]) - timedelta(seconds=1), et(DAY, "16:00"), instant(at)
            )
        )
        reserved = {"opening_pin", "forecast_id", "issued_at", "minute_ref", "venue_scope"}
        local = dict({k: v for k, v in original.items() if k not in reserved}, verified_ref="local")
        for k in reserved:
            self.assertTrue(review_io.reviewed_fill(dict(local, **{k: None})))
        feed.put(
            dict(
                kind="execution", fixture=True, record=local, available_at=et(DAY, "16:00:25").isoformat()
            )
        )
        self.assertEqual(review_io.executions(feed, "AA", at), {(DAY, 0): local})
        self.s.e.execute(self.s.jobs["review", ""])
        self.assertEqual(self.read("16:02")["executions"]["execution"]["completed"], 1)

    def test_withdrawn_before_close_review(self):
        e = self.s.e
        evidence(self.s, self.r, at="16:00:20")
        execution.poll(e, et(DAY, "16:00:40"), True)
        path = self.s.verifier / "execution-0.json"
        path.rename(self.s.verifier / "former.snapshot")
        e.execute(self.s.jobs["review", ""])
        self.assertEqual(self.read("16:02")["executions"]["reasons"], {"NO_CONTROL_REVIEW": 1})
        self.assertNotIn("execution", self.read("16:02"))
