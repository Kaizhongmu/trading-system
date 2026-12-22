"""Isolated integrity and metering tests. No online services and no day credit."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from trading_system.core import digest
from trading_system import live_book as book, subscription_log as log


class Book(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "register"
        self.anchor = book.create(self.root)
        self.work = digest(b"attempt")

    def add(self, k, **extra):
        self.anchor = book.append(self.root, anchor=self.anchor, kind="source_run",
                                  identity=k, data={"channel": k}, **extra)

    def start(self, **overrides):
        fields = dict(role="agent3", schedule="periodic", work_digest=self.work,
                      estimated_tokens=20, remaining_week_pct=6)
        fields.update(overrides)
        self.anchor = log.register(self.root, anchor=self.anchor, **fields)

    def end(self, counts, reason=None):
        self.anchor = log.finish(self.root, anchor=self.anchor, work_digest=self.work,
                                 usage=counts, missing_reason=reason)

    def report(self):
        return log.audit_usage(self.root, anchor=self.anchor)

    def test_pins_and_repeated_writes(self):
        initial = self.anchor
        self.add("daily")
        with self.assertRaisesRegex(ValueError, "BOOK_COUNT"):
            book.read(self.root, anchor=initial)
        with self.assertRaisesRegex(ValueError, "BOOK_DUPLICATE"):
            self.add("daily")
        with self.assertRaisesRegex(ValueError, "BOOK_HEAD"):
            book.read(self.root, anchor=dict(self.anchor, head="0"*64))
        with self.assertRaisesRegex(ValueError, "BOOK_LATE"):
            self.add("late", before="2020-01-01T00:00:00Z")
        plan = book.backup_scope(self.root, anchor=self.anchor)
        self.assertEqual((plan["required_independent_copies"],
                          plan["retention"]["backup_rolling_days"]), (2, 30))
        self.assertEqual(plan["status"], "INDEPENDENT_COPY_UNVERIFIED")
        self.add("other")
        self.assertEqual(len(book.read(self.root, anchor=self.anchor)), 2)
        first = self.root / book._name(1)
        first.write_bytes(first.read_bytes().replace(b"daily", b"edits"))
        with self.assertRaisesRegex(ValueError, "BOOK_CHAIN"):
            self.add("third")

    def test_replacement_truncation_and_mode(self):
        self.add("one")
        last = self.root / book._name(1)
        last.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "PRIVATE_INPUT"):
            self.add("invalid")
        last.unlink()
        with self.assertRaisesRegex(ValueError, "BOOK_COUNT"):
            self.add("truncated")
        with self.assertRaises(FileExistsError):
            book.create(self.root)

    def test_cannot_schedule_model_for_prediction(self):
        for role in ("part1", "part1_daily", "part1_cohort", "part1_instrument",
                     "part2", "training_agent"):
            with self.assertRaisesRegex(ValueError, "JUDGMENT_ONLY"):
                self.start(role=role)
        for args in (dict(schedule="slot"), dict(schedule="intraday"), dict(subscription=False),
                     dict(remaining_week_pct=5), dict(remaining_week_pct=0),
                     dict(remaining_week_pct=True), dict(estimated_tokens=0)):
            with self.assertRaises(ValueError):
                self.start(**args)
        self.assertEqual(self.report()["registered_calls"], 0)

    def test_subcounts_do_not_double_count_or_trigger_at_equality(self):
        self.start()
        self.assertEqual(self.report()["still_open"], [self.work])
        self.end(dict(input_tokens=32, cached_input_tokens=31, output_tokens=8,
                      reasoning_output_tokens=5))
        self.assertEqual(self.report()["all_tokens"], 40)
        self.assertEqual(self.report()["needs_ledger_reason"], [])
        with self.assertRaisesRegex(ValueError, "NO_OPEN_CALL"):
            self.end(dict(input_tokens=0, output_tokens=0))
        with self.assertRaisesRegex(ValueError, "CALL_REPEAT"):
            self.start()

    def test_over_two_needs_evidence_and_separate_explanation(self):
        self.start(role="learning_agent", schedule="nightly")
        self.end(dict(input_tokens=39, output_tokens=2))
        self.assertEqual(self.report()["needs_ledger_reason"], [self.work])
        self.assertFalse(self.report()["complete"])
        self.anchor = log.explain(self.root, anchor=self.anchor, work_digest=self.work,
                                  reason="REVISION_CONFLICT", evidence_digest=digest(b"reason"))
        self.assertEqual(self.report()["all_tokens"], 41)
        self.assertEqual(self.anchor["count"], 3)

    def test_unmeasured_is_never_zero(self):
        self.start()
        for usage in (dict(input_tokens=0, output_tokens=0, cached_input_tokens=2),
                      dict(input_tokens=False, output_tokens=0),
                      dict(input_tokens=-1, output_tokens=3), dict(input_tokens=1, output_tokens=2,
                      content="forbidden")):
            with self.assertRaises(ValueError):
                self.end(usage)
        self.end(None, "HOST_NOT_EXPOSED")
        self.assertIsNone(self.report()["measured_subtotal"])
        self.assertEqual(self.report()["unmetered_calls"], [self.work])
        self.work = digest(b"different batch")
        self.anchor = log.report_gap(self.root, anchor=self.anchor, role="agent1",
                                     schedule="periodic", run_digest=self.work,
                                     observed_at="2020-01-01T00:00:00Z")
        self.assertIsNone(self.report()["all_tokens"])
        self.assertEqual(self.report()["unmetered_batches"], [self.work])
        with self.assertRaisesRegex(ValueError, "CALL_REPEAT"):
            self.start()

    def test_ledger_input_with_inconsistent_meter_fields_cannot_claim_zero(self):
        self.start()
        data = dict(call=self.work, usage={"input_tokens": 0, "output_tokens": 0},
                    total=0, over=False, missing_reason="HOST_NOT_EXPOSED")
        self.anchor = book.append(self.root, anchor=self.anchor, kind="call_finish",
                                  identity=self.work, data=data)
        with self.assertRaisesRegex(ValueError, "METER_CONFLICT"):
            self.report()

    def test_unrelated_invocation_key_is_not_a_valid_reply(self):
        self.start()
        data = dict(call=self.work, usage=None, total=None, over=None,
                    missing_reason="HOST_NOT_EXPOSED")
        self.anchor = book.append(self.root, anchor=self.anchor, kind="call_finish",
                                  identity="other", data=data)
        with self.assertRaisesRegex(ValueError, "CALL_KEY"):
            self.report()

    def test_import_of_gap_cannot_contain_paid_payload(self):
        data = dict(call=self.work, role="agent1", schedule="periodic", calls=None,
                    unit="batch", usage=None, baseline=None, reason="HOST_NOT_EXPOSED",
                    observed_at="2020-01-01T00:00:00Z", body="not allowed")
        self.anchor = book.append(self.root, anchor=self.anchor, kind="call_gap",
                                  identity=self.work, data=data)
        with self.assertRaisesRegex(ValueError, "CALL_SHAPE"):
            self.report()
