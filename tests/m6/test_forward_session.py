"""Read-only forward grid and durable controls on isolated clocks and local fixtures."""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest

from trading_system import forward_session as fs, live_book as book
from trading_system.core import canonical, digest
from trading_system.shadow_exchange import private_dir, store_new


AT = "2026-12-22T13:40:01-05:00"
END = "2026-12-23T09:30:00-05:00"
LATER = "2026-12-23T17:00:00-05:00"
DAY = "2026-12-23"


def captured(ready):
    entry = dict(status="ok" if ready else "gap", day_key="x",
                 reason=None if ready else "MISSING_PREVIOUS_CLOSE",
                 result=dict(previous_bar_digest="a" if ready else None))
    return dict(codes=["X"], market="SPY", version="v", target=DAY,
                open_at=END, finished_at=AT, entries={"X": entry})


class Forward(unittest.TestCase):
    def setUp(self):
        t = TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name).resolve()
        self.book = self.dir / "chain"
        self.seals = private_dir(self.dir / "proof", create=True)
        self.now = AT
        for owner in (book, fs):
            clock = patch.object(owner, "timestamp", side_effect=lambda: self.now)
            clock.start()
            self.addCleanup(clock.stop)
        self.anchor = book.create(self.book)
        self.screen = dict(symbol="X", etf_flag="N", test_flag="N", venue_code="N", source="other")
        self.data = dict(groups={"X": "g"}, funds=["SPY"], prices=self.dir / "prices",
                         params={"slot_minutes": 2}, screen=dict(status="unknown", issues=["STALE_BATCH"]),
                         plan=dict(directory=["dir", "d"], list_version="pack", market="SPY"),
                         refresh=dict(directory=dict(status="screened", batch_id="d",
                                                     sealed_at=AT, rows=[self.screen])))
        plan = patch.object(fs, "load_plan", return_value=self.data)
        plan.start()
        self.addCleanup(plan.stop)
        review = patch.object(fs, "review", return_value=dict(status="screened", rows=[self.screen]))
        review.start()
        self.addCleanup(review.stop)

    def seal(self, confirmation):
        self.anchor = confirmation["anchor"]
        return fs.verified_seal(self.seals, confirmation=confirmation, book=self.book)

    def capture(self, ready, *, source=None):
        with patch.object(fs, "capture_daily", return_value=source or captured(ready)):
            return fs.capture_controls(self.book, self.seals, anchor=self.anchor, path=self.dir/"p",
                                       pin="d", target=DAY, calendar_available_at=AT)

    def test_unchanged_control_and_previous_version_stay_distinct(self):
        first = self.capture(False)
        row = self.seal(first)
        self.assertEqual(row["data"]["screening"]["issues"], ["STALE_BATCH"])
        with self.assertRaisesRegex(ValueError, "NO_NEW_CONTROL"):
            self.capture(False)
        second = self.capture(True)
        self.assertEqual(self.seal(second)["kind"], "daily_anchor")
        self.assertEqual(fs.verified_seal(self.seals, confirmation=first, book=self.book), row)
        revised = captured(True)
        revised["entries"]["X"]["result"]["previous_bar_digest"] = "b"
        with self.assertRaisesRegex(ValueError, "REVISED_ANCHOR"):
            self.capture(True, source=revised)
        self.now = LATER
        result = dict(finished_at=LATER, entries={"X": dict(status="ok", reason=None, day_key="x",
                                          result=dict(mature=True))})
        with patch.object(fs, "mature_daily", return_value=result):
            def reconcile():
                return fs.reconcile_controls(self.book, self.seals, anchor=self.anchor,
                                             confirmation=second, prices=self.dir)
            receipt = self.seal(reconcile())
            self.assertEqual(receipt["data"]["mature_keys"], ["x"])
            self.assertEqual(receipt["data"]["day_credit"], 0)
            with self.assertRaisesRegex(ValueError, "CONTROL_ALREADY_SETTLED"):
                reconcile()

    def test_freeze_cannot_follow_receipt_and_key_is_not_consumed(self):
        ahead = "2026-12-22T13:40:02-05:00"
        with self.assertRaisesRegex(ValueError, "BOOK_EARLY"):
            self.capture(True, source=dict(captured(True), finished_at=ahead))
        self.assertEqual(book.read(self.book, anchor=self.anchor), [])
        self.now = ahead
        self.assertEqual(self.seal(self.capture(True, source=dict(captured(True),
                                                                 finished_at=ahead)))["kind"],
                         "daily_anchor")

    def test_preexisting_draft_seal_stays_readable_without_approval(self):
        data = dict(report=dict(first_day=DAY, as_of=AT), plans=dict(one=dict(first_day=DAY,
                    locked_at=AT)), calendar_available_at=AT, day_credit=0, valid_credit=False,
                    status="DRAFT_SCOPE_FOR_INDEPENDENT_REVIEW", candidate_only=True,
                    real_training_version=None)
        for src in (dict(data, valid_credit=True), dict(data, real_training_version="v")):
            with self.assertRaisesRegex(ValueError, "DRAFT_CLOCK"):
                fs._confirmed(self.seals, self.book, anchor=self.anchor, kind="registration",
                              identity="observe", data=src)
        receipt = fs._confirmed(self.seals, self.book, anchor=self.anchor, kind="registration",
                                identity="observe", data=data)
        self.assertEqual(receipt["before"], END)
        self.assertEqual(self.seal(receipt)["data"], data)

    def test_outcome_and_slot_lower_bounds(self):
        ahead = "2026-12-22T13:40:01.000001-05:00"
        for kind, data in (("daily_outcome", dict(outcome=dict(finished_at=ahead))),
                           ("daily_gap", dict(outcome=dict(finished_at=ahead))),
                           ("safety", dict(as_of=ahead))):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "BOOK_EARLY"):
                fs._confirmed(self.seals, self.book, anchor=self.anchor, kind=kind,
                              identity="evidence", data=data)
        self.assertEqual(book.read(self.book, anchor=self.anchor), [])

    def test_replay_must_recover_window_from_observation_not_legacy_seal(self):
        ahead = "2026-12-22T13:40:02-05:00"
        self.anchor = book.append(self.book, anchor=self.anchor, kind="safety",
                                  identity="earlier", data=dict(as_of=ahead))
        old = dict(anchor=self.anchor, before=None, kind="safety", synced_at=ahead, in_time=True)
        pin = store_new(self.seals / (self.anchor["head"] + ".seal"), canonical(old))
        self.now = ahead
        with self.assertRaisesRegex(ValueError, "SEAL_WINDOW"):
            fs.verified_seal(self.seals, confirmation=dict(old, seal_pin=pin), book=self.book)

    def test_late_and_swapped_seal(self):
        original = self.capture(False)
        self.seal(original)
        with self.assertRaisesRegex(ValueError, "SEAL_MISMATCH"):
            fs.verified_seal(self.seals, confirmation=dict(original, synced_at=END), book=self.book)
        self.now = END
        with self.assertRaisesRegex(ValueError, "BOOK_LATE"):
            self.capture(True)
        self.assertEqual(len(book.read(self.book, anchor=self.anchor)), 1)

    def test_actual_write_completion_must_also_be_before_open(self):
        with patch.object(fs, "timestamp", side_effect=(AT, END)):
            late = self.capture(False)
        self.assertFalse(late["in_time"])
        self.now = LATER
        self.seal(late)
        with self.assertRaisesRegex(ValueError, "CONTROL_RECEIPT"):
            fs.reconcile_controls(self.book, self.seals, anchor=self.anchor,
                                  confirmation=late, prices=self.dir)

    def test_no_journal_is_not_an_empty_passing_session(self):
        self.data["output"] = self.dir
        with self.assertRaisesRegex(ValueError, "NO_OBSERVED_JOURNAL"):
            fs.reconcile_slots(self.book, self.seals, anchor=self.anchor, path=self.dir/"p", pin="d")
        self.assertFalse((self.dir/"journal").exists())

    def test_unresolved_screen_still_seals_actual_gaps_but_cannot_capture_controls(self):
        from trading_system.shadow_journal import Journal
        self.data["output"] = self.dir
        Journal(self.dir / "journal")
        for status, batch in (("DIRECTORY_TIME", "d"), ("TIMEOUT", None)):
            if not batch:
                del self.data["plan"]["directory"]
            self.data["screen"] = dict(status="unknown", rows=[], issues=[status])
            self.data["refresh"]["directory"] = dict(self.data["screen"], attempted=True)
            with self.assertRaisesRegex(ValueError, "SCREEN_ID|DIRECTORY_REQUIRED"):
                self.capture(False)
            proof = fs.reconcile_slots(self.book, self.seals, anchor=self.anchor,
                                       path=self.dir/"p", pin=digest(status.encode()))
            data = self.seal(proof)["data"]
            self.assertEqual(data["screen"], dict(status="unknown", directory=batch,
                                                  issues=[status], source_sealed_at=None))
            self.assertEqual(data["day_credit"], 0)
            self.assertGreater(data["counts"]["expected"], 0)
            self.assertEqual(data["counts"]["expected"], data["counts"]["missing"])
            self.assertEqual(data["counts"]["observed"], 0)
        self.assertEqual(self.anchor["count"], 2)

    def test_directory_failure_cannot_mint_seal_pass_or_erase_reason(self):
        self.data["screen"] = dict(status="unknown", rows=[], issues=["DIRECTORY_TIME"])
        original = dict(self.data["screen"], attempted=True)
        for k, v in (("status","screened"), ("attempted",False), ("issues",[]),
                     ("issues",["TIMEOUT"]), ("batch_id","d"), ("sealed_at",AT), ("rows",[self.screen])):
            self.data["refresh"]["directory"] = dict(original, **{k:v})
            with self.subTest(k=k), self.assertRaises(ValueError):
                fs._screen(self.data)
        self.data["refresh"]["directory"] = original
        self.data["screen"] = dict(self.data["screen"], status="screened")
        with self.assertRaisesRegex(ValueError, "SCREEN_UNRESOLVED"):
            fs._screen(self.data)
        self.assertEqual(book.read(self.book, anchor=self.anchor), [])

    def test_successful_original_and_later_unknown_do_not_change_provenance(self):
        self.assertEqual(fs._screen(self.data), dict(directory="d", status="unknown",
                                                     issues=["STALE_BATCH"], source_sealed_at=AT))
        self.data["screen"] = dict(status="screened", rows=[self.screen], issues=[])
        self.assertEqual(fs._screen(self.data)["source_sealed_at"], AT)
        self.data["refresh"]["directory"]["batch_id"] = "another"
        with self.assertRaisesRegex(ValueError, "SCREEN_ID"):
            fs._screen(self.data)

    def test_only_actual_minute_and_no_positive_credit(self):
        from trading_system import trading_clock as tc
        self.now = "2026-12-22T23:59:01-05:00"
        args = dict(target=DAY, calendar_available_at=AT, input_pins={"receipt": digest(b"x")},
                    reasons=["NO_REVIEWED_PRIOR"])
        def observe():
            return fs.night_gap(self.book, self.seals, anchor=self.anchor, **args)
        with patch.object(tc, "_now", return_value=datetime.fromisoformat(AT)):
            with self.assertRaisesRegex(ValueError, "MISSED_CHECKPOINT"):
                observe()
        with patch.object(tc, "_now", return_value=datetime.fromisoformat(self.now)):
            self.now = "2026-12-22T23:58:59.999999-05:00"
            with self.assertRaisesRegex(ValueError, "BOOK_EARLY"):
                observe()
            self.now = "2026-12-22T23:59:00-05:00"
            data = self.seal(observe())["data"]
            self.assertEqual((data["day_credit"], data["status"]), (0, "NO_PREDICTION"))
            with self.assertRaisesRegex(ValueError, "BOOK_DUPLICATE"):
                observe()
