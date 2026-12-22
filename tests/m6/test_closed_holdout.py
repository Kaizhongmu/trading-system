"""Arithmetic, clock and evidence boundaries only. No research dataset."""
import copy
from datetime import date
from math import exp
from pathlib import Path
import tempfile
import unittest

from trading_system.closed_holdout import (
    _LOCKED, _evaluate, _file, _guard_lock, _guard_time, _prefix,
)
from trading_system.core import canonical, digest
from trading_system.shadow_exchange import private_read, store_new
from trading_system import holdout_custody as ledger
from trading_system.trading_clock import calendar_rows


def pin(x):
    return digest(canonical(x))


class HoldoutChecks(unittest.TestCase):
    def setUp(self):
        seen = "2025-10-01T12:00:00Z"
        rows = calendar_rows(date(2025, 11, 26), date(2025, 12, 1), available_at=seen)
        days = [r for r in rows if r["open_at"]]
        self.days = days
        t, b, d = self.t, self.b, self.d = [r["session_date"] for r in days]
        m = dict(through=t, estimates={"a": dict(mean_bps=2., sigma_bps=4.),
                                       "b": dict(mean_bps=-1., sigma_bps=8.)})
        self.report = dict(day_credit=0, released=False, eligible=False, latest_fit=m,
                           as_of="2025-11-28T14:30:00Z", protocol_sha256="f"*64,
                           protocol=dict(locked_at="2025-11-28T14:31:00Z",
                                         classes={"a": "one", "b": "one"}))
        self.qa = dict(reviewed_sha="a"*40, merged="b"*40, release="R",
                       checked_at="2025-11-28T16:59:00Z", approved_for_signals=False,
                       technical_go="INTERNAL_RESEARCH_ONLY", day_credit=0)
        self.lock = dict(_LOCKED, training_through=t, boundary=b, due=d, calendar=rows,
                         calendar_available_at=seen, tag="R", protocol_sha256="f"*64,
                         reviewed_sha="a"*40, merge_sha="b"*40, qa_pin=pin(self.qa),
                         daily_fit_pin=pin(self.report), model=copy.deepcopy(m),
                         latest_fit_sha256=pin(m), frozen_at="2025-11-28T17:59:56Z",
                         baseline_parameters={s: dict(mean_bps=0., sigma_bps=v["sigma_bps"])
                                              for s, v in m["estimates"].items()})
        self.witness = dict(day_credit=0, version=self.lock["version"], merged="b"*40,
                            reviewed="a"*40, locked_at=self.lock["frozen_at"],
                            precommit_sha256=pin(self.lock), stored_by="2025-11-28T17:59:57Z")
        self.seal = dict(day_credit=0, release=False, eligible=False, frozen_fit=t, awaiting=d,
                         witness_verified_at="2025-11-28T17:59:58Z", status="FROZEN_BEFORE_LABEL",
                         witness_sha256=pin(self.witness), precommit_sha256=pin(self.lock),
                         calendar_start=days[1]["close_at"])
        self.now = days[-1]["close_at"]
        self.prices = dict(training_end=t, boundary=b, target=d, rows={"a": {}, "b": {}},
                           status="READY", ready=True, eligible=False, day_credit=0, as_of=self.now,
                           closes={"a": {t: 1., b: 2., d: 2.*exp(.0002)},
                                   "b": {t: 3., b: 1., d: exp(.0001)}})

    def check_times(self):
        return _guard_time(self.lock, self.witness, self.seal, self.report, self.qa, self.now)

    def check_bindings(self):
        _guard_lock(self.lock, self.witness, self.seal, self.report, self.qa)

    def test_early_close_and_after_holiday(self):
        self.check_bindings()
        self.assertEqual(self.check_times(), self.days)
        self.assertEqual(self.b, "2025-11-28")
        self.assertEqual(self.d, "2025-12-01")
        for at in ("2025-11-28T18:00:00Z", "2025-11-28T18:00:01Z", "2025-11-28T17:59:55Z"):
            self.seal["witness_verified_at"] = at
            with self.assertRaisesRegex(ValueError, "HOLDOUT_TIME"):
                self.check_times()
        self.lock["calendar"][2]["close_at"] = "2025-11-28T21:00:00Z"
        with self.assertRaisesRegex(ValueError, "HOLDOUT_CALENDAR"):
            self.check_times()

    def test_source_binding_before_maturity(self):
        self.report["latest_fit"]["estimates"]["a"]["mean_bps"] = 4.
        with self.assertRaisesRegex(ValueError, "HOLDOUT_BINDING"):
            self.check_bindings()

    def test_resealed_alteration_cannot_change_zero_or_weights(self):
        original = copy.deepcopy(self.lock)
        for field in ("weighting", "model", "baseline_parameters", "merge_sha", "day_credit"):
            self.lock = copy.deepcopy(original)
            self.lock[field] = None
            self.witness["precommit_sha256"] = pin(self.lock)
            self.seal.update(witness_sha256=pin(self.witness), precommit_sha256=pin(self.lock))
            with self.assertRaises(ValueError):
                self.check_bindings()

    def test_prefix_count_and_head(self):
        row = dict(kind="source_run", recorded_at="2025-11-28T17:00:00Z")
        protocol = dict(anchor=dict(count=1))
        for pair in (dict(count=0), dict(count=2), dict(count=1, head="1"*64)):
            with self.assertRaisesRegex(ValueError, "HOLDOUT_PREFIX"):
                _prefix([row], dict(self.lock, live_book_anchor=pair), protocol)

    def test_exact_boundary_and_equal_weights(self):
        res = _evaluate(self.lock, self.prices, self.days, self.now)
        self.assertEqual(res["observations"], 2)
        self.assertEqual(res["status"], "ONE_DAY_RESEARCH_ONLY")
        self.assertAlmostEqual(res["labels"]["a"]["actual_bps"], 2.)
        self.assertAlmostEqual(res["labels"]["b"]["actual_bps"], 1.)
        self.assertAlmostEqual(res["metrics"]["candidate"]["mae_bps"], 1.)
        self.assertAlmostEqual(res["metrics"]["zero"]["mae_bps"], 1.5)
        self.assertAlmostEqual(res["metrics"]["mean_log_score_minus_zero_nats"],
                               (4/32 - 3/128)/2)

    def test_absent_conflict_immature_and_incomplete(self):
        for status in ("GAP", "CONFLICT"):
            bad = dict(self.prices, status=status, ready=False)
            with self.assertRaisesRegex(ValueError, "HOLDOUT_PARTIAL"):
                _evaluate(self.lock, bad, self.days, self.now)
            res = _evaluate(self.lock, dict(bad, closes={}), self.days, self.now)
            self.assertIsNone(res["metrics"])
            self.assertFalse(res["observations"])
            self.assertFalse(res["labels"])
        early = self.days[-1]["open_at"]
        with self.assertRaisesRegex(ValueError, "HOLDOUT_IMMATURE"):
            _evaluate(self.lock, dict(self.prices, as_of=early), self.days, early)
        self.prices["rows"]["comparison"] = {}
        with self.assertRaisesRegex(ValueError, "HOLDOUT_MISSING"):
            _evaluate(self.lock, self.prices, self.days, self.now)

    def test_known_versions_from_both_audits_and_cash_close(self):
        seen = dict.fromkeys(ledger._STABLE, 1)
        seen.update(receipt_id="origin", first_session=self.t, latest_session=self.t)
        extra = dict(seen, receipt_id="extra", latest_session=self.b)
        pair = dict(self.prices, scope_sha256="s", rows={
            "a": dict(issues=[], receipts=[seen, extra], selected="extra", status="READY")})
        item = dict(receipt=extra, previous=seen)
        later = dict(kind="close_receipt", recorded_at="2025-12-02T21:02:00Z",
                     data=dict(audit=dict(rows={"a": item})))
        close = dict(later, recorded_at="2025-11-28T21:02:00Z")
        prior = dict(checked_as_of=self.now, audit=copy.deepcopy(pair))
        self.assertTrue(ledger.known_receipts(copy.deepcopy(pair), [close], [prior])["ready"])
        for old, rows in (([prior], []), ([], [close])):
            for missing in ([seen], [seen, dict(extra, stored_at=2)]):
                observed = copy.deepcopy(pair)
                observed["rows"]["a"]["receipts"] = missing
                bad = ledger.known_receipts(observed, rows, old)
                self.assertFalse(bad["ready"])
                self.assertEqual(bad["status"], "CONFLICT")
                self.assertEqual(bad["closes"], {})
                self.assertEqual(bad["rows"]["a"]["missing_or_changed"], ["extra"])
        pair["rows"]["a"]["receipts"] = []
        self.assertTrue(ledger.known_receipts(pair, [later], [])["ready"])

    def test_scores_not_replaced_or_reused_as_gaps(self):
        import shutil
        from trading_system.shadow_exchange import timestamp
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            study, witness = root/"original", root/"witness"
            study.mkdir(mode=0o700)
            witness.mkdir(mode=0o700)
            seal = pin(self.seal)
            initial = ledger.establish(study, witness, seal)
            with self.assertRaisesRegex(ValueError, "ALREADY_BOUND"):
                ledger.establish(study, witness, seal)
            copy_folder = root/"copy"
            shutil.copytree(study, copy_folder)
            with self.assertRaisesRegex(ValueError, "WRITE_LOCATION"):
                with ledger.locked(copy_folder, witness, seal, initial):
                    self.fail("copied folder allowed")
            with ledger.locked(study, witness, seal, initial) as (index, prev):
                self.assertFalse(prev)
                result = dict(seal_sha256=seal, metrics=dict(x=1), custody_pin=initial,
                              eligible=False, day_credit=0, checked_as_of=timestamp())
                old, head = ledger.archive(study, witness, initial, index, result)
            path = study/(seal+"-score.json")
            self.assertEqual(_file(path, old), result)
            with self.assertRaisesRegex(ValueError, "CUSTODY_HEAD"):
                with ledger.locked(study, witness, seal, initial):
                    self.fail("stale index accepted")
            with ledger.locked(study, witness, seal, head) as (index, prev):
                self.assertEqual(prev, [result])
                new = dict(result, custody_pin=head, checked_as_of=timestamp())
                with self.assertRaisesRegex(ValueError, "ALREADY_SCORED"):
                    ledger.archive(study, witness, head, index, new)
                _, last = ledger.archive(study, witness, head, index, dict(new, metrics=None))
            self.assertEqual(len(list(study.iterdir())), 2)
            self.assertEqual(private_read(path), canonical(result))
            with self.assertRaises(ValueError):
                _file(path, None)
            path.rename(study/"moved")
            with self.assertRaises(OSError):
                with ledger.locked(study, witness, seal, last):
                    self.fail("missing archived score")

    def test_intermediate_index_required_even_when_all_results_remain(self):
        from trading_system.shadow_exchange import timestamp
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            study, witness = root/"original", root/"witness"
            study.mkdir(mode=0o700)
            witness.mkdir(mode=0o700)
            seal = pin(self.seal)
            head = ledger.establish(study, witness, seal)
            for i in range(2):
                with ledger.locked(study, witness, seal, head) as (index, _):
                    obj = dict(seal_sha256=seal, metrics=None, custody_pin=head,
                               eligible=False, day_credit=0, checked_as_of=timestamp(), step=i)
                    _, head = ledger.archive(study, witness, head, index, obj)
            path = ledger._journal(witness, seal, 1)
            path.rename(witness/"moved")
            self.assertEqual(len(list(study.iterdir())), 2)
            for current in (False, True):
                with self.assertRaises(OSError):
                    ledger._load(study, witness, seal, head, current=current)

    def test_prior_gap_adoption_and_orphan(self):
        from trading_system.shadow_exchange import timestamp
        seal = pin(self.seal)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            origin, witness = root/"in", root/"w"
            origin.mkdir(mode=0o700)
            witness.mkdir(mode=0o700)
            obj = dict(status="GAP", observations=0, seal_sha256=seal,
                       audit=dict(close_at={self.d: self.now}), target=self.d,
                       checked_as_of=self.days[-1]["open_at"], metrics=None,
                       eligible=False, day_credit=0)
            path = ledger._record(origin, seal, pin(obj), False)
            old = store_new(path, canonical(obj))
            with self.assertRaisesRegex(ValueError, "HOLDOUT_SEED_FILES"):
                ledger.establish(origin, witness, seal)
            idx = ledger.establish(origin, witness, seal, verified_gap=old)
            with ledger.locked(origin, witness, seal, idx) as (_, prev):
                self.assertEqual(prev, [obj])
            store_new(origin/(seal+"-orphan"), timestamp().encode())
            with self.assertRaisesRegex(ValueError, "UNREGISTERED_OUTPUT"):
                with ledger.locked(origin, witness, seal, idx):
                    self.fail("unregistered output accepted")


if __name__ == "__main__":
    unittest.main()
