"""Post-issue primary observations, separate trial clocks and historical costs."""
from collections import defaultdict
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import instant
from trading_system.costs import cost_display
from trading_system.runtime import evaluation, result, signal
from trading_system.runtime.book import Book
from trading_system.runtime.engine import Engine
from trading_system.runtime.signal_factors import _get_cost
from trading_system.runtime.signal_plan import comparison_plan, frozen_plan

import test_application as app
from test_signal_plan import seal
from test_signal_review import example


class IssueDetails(TestCase):
    def test_bad_candidate_clock_does_not_hide_primary_on_maturity(self):
        day, settings = app.FIRST, app.SETTINGS
        with TemporaryDirectory() as tmp:
            book = Book(Path(tmp) / "fixture", "fixture")
            try:
                book.select(app.et(day, "00:00").isoformat(), **settings)
                e = Engine(book, day, app.LAST)
                app.fill(e, n=10)
                original, send = signal.train, book.send

                def trial(**kw):
                    model = original(**kw)
                    model["shadow"] = dict(
                        candidate_id="seed",
                        version="fixture",
                        started_at=model["fit_at"],
                        effective_from=day,
                        comparison_plan=comparison_plan([], 2),
                        fit=dict(factors=[]),
                        incumbent=None,
                        ledger={},
                        validation=dict(common_sessions=60),
                    )
                    model["warmup_plan"] = frozen_plan({}, model["shadow"], 2)
                    return seal(model)

                def issue(topic, key, record):
                    if topic == "slot" and key == day + "/1":
                        record = deepcopy(record)
                        p = record["prediction"]
                        p["shadow"]["issued_at"] = (
                            instant(p["issued_at"]) + timedelta(microseconds=1)
                        ).isoformat()
                        seal(p["shadow"])
                        seal(p)
                    return send(topic, key, record)

                early = app.et(day, "09:34:08").isoformat()
                settled = app.et(day, "09:40:08").isoformat()
                with patch.object(signal, "train", trial), patch.object(book, "send", issue):
                    e.run(through=settled)

                def read(t):
                    return result.project(book, t, symbol=settings["symbol"], day=day, slot=1)

                before, after = read(early), read(settled)
                self.assertEqual((before["status"], after["status"]), ("pending", "mature"))
                self.assertEqual(before["prediction_ref"], after["prediction_ref"])
                for snap in (before, after):
                    self.assertEqual(snap["candidate"], dict(status="invalid"))
                    self.assertFalse(snap["direction_allowed"])
                    self.assertEqual(snap["cost_coverage"]["outcome"], "UNKNOWN")
                self.assertIsNone(before["points"][0]["actual_bps"])
                a = after["points"][0]
                self.assertAlmostEqual(a["actual_bps"] - a["model"]["mean_bps"], a["model"]["error_bps"])
                rec = book.read("slot", day + "/1")
                label = book.recorded("slot", day + "/1", settled)
                with self.assertRaisesRegex(ValueError, "AUDIT_SLOT_CLOCK"):
                    evaluation._minute(e.feed, book, rec, label, defaultdict(list))
                missing = deepcopy(rec)
                del missing["prediction"]["shadow"]["issued_at"]
                seal(missing["prediction"]["shadow"])
                seal(missing["prediction"])
                with self.assertRaisesRegex(ValueError, "AUDIT_SLOT_CLOCK"):
                    evaluation._minute(e.feed, book, missing, label, defaultdict(list))
                evaluation._primary_minute(e.feed, book, missing, label, defaultdict(list))
                # The whole report still rejects a stale binding on the separate drift comparison.
                with self.assertRaisesRegex(ValueError, "AUDIT_DRIFT_BINDING"):
                    evaluation._audit_drift(book, rec)
                original_read = book.read
                for edit in (
                    dict(day=app.LAST),
                    dict(slot=2),
                    dict(slot_end=app.et(day, "09:32").isoformat()),
                    dict(available_at=settled),
                ):
                    mixed = deepcopy(rec)
                    mixed["features"].update(edit)
                    mixed["prediction"]["features_digest"] = seal(mixed["features"])["digest"]
                    seal(mixed["prediction"])

                    def changed(topic, key, *args, **kwargs):
                        if topic == "slot" and key == day + "/1":
                            return mixed
                        return original_read(topic, key, *args, **kwargs)

                    with patch.object(book, "read", changed):
                        with self.assertRaisesRegex(ValueError, "SAMPLE_BINDING|FEATURE_CUTOFF"):
                            read(settled)
                from trading_system.runtime.signal_training import _check_sample

                sample = next(r for r in e._samples(settings, settled) if r["slot"] == 1)
                close = instant(e.dates[day]["close_at"])
                _check_sample(sample, e.dates[day], settings, close)
                sample["prediction"]["standardized"]["c2_doji_body_ratio"] = 1.0
                seal(sample["prediction"])
                with self.assertRaisesRegex(ValueError, "FROZEN_FACTOR_MISMATCH"):
                    _check_sample(sample, e.dates[day], settings, close)
                for edits in (
                    dict(slot=2),
                    dict(day=app.LAST),
                    dict(slot_end=app.et(day, "09:36").isoformat()),
                ):
                    mixed = deepcopy(rec)
                    mixed["prediction"].update(edits)
                    seal(mixed["prediction"])

                    def misplaced(topic, key, *args, **kwargs):
                        if topic == "slot" and key == day + "/1":
                            return mixed
                        return original_read(topic, key, *args, **kwargs)

                    with patch.object(book, "read", misplaced):
                        for t in (early, settled):
                            with self.assertRaisesRegex(ValueError, "SLOT_BINDING"):
                                read(t)
                # The same primary checks still reject a modified issue time.
                rec["at"] = (instant(early) + timedelta(milliseconds=20)).isoformat()
                with self.assertRaisesRegex(ValueError, "AUDIT_SLOT_CLOCK"):
                    evaluation._primary_minute(e.feed, book, rec, label, defaultdict(list))
                self.assertEqual(book.verify()["pending"], 5)
            finally:
                book.close()

    def test_original_coverage_does_not_accept_a_different_receipt(self):
        end = app.et(app.FIRST, "09:34")
        asof = (end + timedelta(seconds=8)).isoformat()
        execution = example(app.FIRST, dict(open_at=app.et(app.FIRST, "09:30").isoformat()), 1, index=1)[
            "row"
        ]["execution"]
        proof = dict(
            verified_ref="unit",
            instrument_id="TEST",
            source="unit",
            slot=1,
            slot_end=end.isoformat(),
            available_at=asof,
            effective_at=asof,
            valid_until=(end + timedelta(minutes=1)).isoformat(),
            costs=execution["costs"],
            samples=execution["samples"],
        )
        bar = dict(end=end.isoformat(), close=100.0, cost_evidence=proof)
        cost, receipt = _get_cost(bar, "TEST", 1, end, instant(asof))
        self.assertEqual(cost, 0.3)
        f = dict(close=100.0, cost_bps=cost, quality=dict(cost_receipt=receipt))
        p = dict(issued_at=asof, cost_bps=cost)
        sample = dict(
            features=f, prediction=p, symbol="TEST", slot=1, input_cutoff=asof, end=end.isoformat()
        )
        for amount, state in [(0.3, "BELOW_COST"), (-0.2999, "BELOW_COST"), (-0.3001, "COVERED")]:
            display = cost_display(amount, cost, "unit")
            p.update(mean_bps=amount, cost=display, direction=display["direction"])
            shown = result._issue_cost(sample, [bar])
            self.assertEqual(shown["outcome"], state)
            self.assertEqual(shown["basis"]["sample_count"], 1)
            self.assertNotIn("direction", shown)
        for key, value in (
            ("slot", 2),
            ("verified_ref", "other"),
            ("available_at", proof["valid_until"]),
        ):
            other = deepcopy(bar)
            other["cost_evidence"][key] = value
            self.assertEqual(result._issue_cost(sample, [other])["outcome"], "UNKNOWN")
        p["issued_at"] = proof["valid_until"]
        self.assertEqual(result._issue_cost(sample, [bar])["outcome"], "UNKNOWN")
        p["cost_bps"] = None
        f["quality"]["cost_expired"] = True
        self.assertEqual(result._issue_cost(sample, [bar])["reason"], "COST_EXPIRED_AT_ISSUE")
