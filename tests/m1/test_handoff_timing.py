"""Passive handoff diagnostics, using only the operator's original clock samples."""
from dataclasses import replace
import json
import unittest

from trading_system.headlines import HeadlineReview

if __package__:
    from .test_headline_handoff import FRESH, INTENT, choose, authorize
    from .test_headlines import CARD, FIRST, PROOF, SEARCH, VIEW
else:
    from test_headline_handoff import FRESH, INTENT, choose, authorize
    from test_headlines import CARD, FIRST, PROOF, SEARCH, VIEW


class HandoffTiming(unittest.TestCase):
    def run_packet(self, *, fault_at=None, **changes):
        self.now = 20
        self.calls, self.samples = [], []

        def clock():
            self.samples.append(self.now)
            return -1 if len(self.samples) == fault_at else self.now

        def callback(name, delay, fn):
            def run(*args):
                self.calls.append((name, len(self.samples)))
                self.now += delay
                return changes.get(name, fn)(*args)
            return run

        p = self.packet = HeadlineReview(
            (FIRST,), approved=(FIRST,), source_started={"p": 10}, batch_started=0,
            batch_seconds=3600, source_seconds=300, retries=1, clock=clock)
        p.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD]))
        report, batch = p.handoff(
            verified=PROOF, select=callback("select", 1, choose),
            approve=callback("approve", 2, authorize),
            search=callback("search", 3, lambda: replace(SEARCH)),
            observe=callback("observe", 4, lambda: (FRESH, [CARD])),
            bindings=callback("bindings", 5, lambda positions: [replace(INTENT, screen_ref="fresh")]),
            reuse_first=True)
        reads = len(self.samples)
        info = p.timing()
        self.assertEqual(len(self.samples), reads)
        self.assertEqual(info["status"], report["status"])
        self.assertNotIn("stages", report)
        self.assertNotIn("private-marker", json.dumps(info))
        self.assertFalse(info["delivered"] or info["coverage_verified"])
        return info, batch

    def test_same_clock_trace_and_one_charge_per_callback(self):
        info, batch = self.run_packet()
        self.assertEqual(info["status"], "prepared")
        # Independent trace on 27b01d7, before collecting these diagnostics.
        self.assertEqual(self.calls, [("select", 18), ("approve", 21), ("search", 24),
                                      ("observe", 27), ("bindings", 36)])
        self.assertEqual(self.samples, [20]*18 + [21]*3 + [23]*3 + [26]*3 + [30]*9 + [35]*10)
        for i, name in enumerate(("select", "approve", "new_search", "new_scan", "binding"), 1):
            self.assertEqual(info["stages"][name], dict(entered=1, interrupted=0, measured=1,
                                                        unmeasured=0, sum_seconds=i))
        self.assertEqual(sum(v["sum_seconds"] for v in info["stages"].values()), 15)
        self.assertEqual(info["largest_measured"], ["binding"])
        for name in ("selected_groups", "approved_groups", "new_requests", "new_cards", "bound"):
            self.assertEqual(info["counts"][name], 1)
        self.assertIsNotNone(batch)
        self.assertIsNone(batch._queue._clock._clock._review_timing)

    def test_cancel_empty_sheet_and_exception_are_distinct(self):
        def fail(groups):
            raise RuntimeError("private-marker")

        for select, count, interrupted in ((lambda g: [], 0, 0), (lambda g: None, None, 0),
                                           (fail, None, 1)):
            info, batch = self.run_packet(select=select)
            self.assertEqual((info["status"], batch), ("CANCELLED", None))
            self.assertEqual(len(self.samples), 20)
            self.assertEqual(info["counts"]["selected_groups"], count)
            self.assertIsNone(info["counts"]["approved_groups"])
            self.assertEqual(info["stages"]["select"]["interrupted"], interrupted)
            self.assertNotIn("approve", info["stages"])

    def test_independent_approval_failure_never_counts_as_granted(self):
        def fail(groups):
            raise RuntimeError("private-marker")

        for approve, interrupted in ((fail, 1), (lambda g: [(g[0], replace(INTENT, query="Q"))], 0)):
            info, batch = self.run_packet(approve=approve)
            self.assertEqual((info["status"], batch), ("APPROVAL_MISMATCH", None))
            self.assertEqual(info["counts"]["selected_groups"], 1)
            self.assertIsNone(info["counts"]["approved_groups"])
            self.assertEqual(info["stages"]["approve"]["interrupted"], interrupted)
            self.assertNotIn("new_search", info["stages"])

    def test_wrong_or_interrupted_search_uses_existing_stop_sample(self):
        def fail():
            raise RuntimeError("private-marker")

        for search in (fail, lambda: replace(SEARCH, window_ref="wrong"), lambda: SEARCH):
            info, batch = self.run_packet(search=search)
            self.assertEqual((info["status"], batch), ("AX_MISMATCH", None))
            self.assertEqual(len(self.samples), 25)
            self.assertTrue(info["foreground_halted"])
            self.assertEqual(info["stages"]["new_search"]["interrupted"], 1)
            self.assertEqual(info["stages"]["new_search"]["sum_seconds"], 3)
            self.assertNotIn("new_scan", info["stages"])
            self.assertIsNone(info["counts"]["new_requests"])

    def test_mixed_changed_missing_and_unconfirmed_observations_are_not_bound(self):
        cases = (("ambiguous", [CARD, dict(CARD, version_ref="v2")]),
                 ("held", [dict(CARD, version_ref="v2")]),
                 ("missing", [dict(CARD, target_ref="else")]),
                 ("held", [CARD]))
        for outcome, cards in cases:
            info, batch = self.run_packet(observe=lambda: (FRESH, cards), bindings=lambda p: [])
            self.assertEqual(info["status"], "unbound")
            self.assertEqual(info["counts"]["new_cards"], len(cards))
            self.assertEqual(info["counts"]["bound"], 0)
            self.assertEqual(info["counts"][outcome], 1)
            self.assertIsNone(batch.take(ax=True))

    def test_bad_clock_cannot_fabricate_zero_elapsed_time(self):
        def reverse(*args):
            self.now = 1

        for role, stage in (("select", "select"), ("approve", "approve"), ("search", "new_search")):
            info, batch = self.run_packet(**{role: reverse})
            self.assertEqual((info["status"], batch), ("INVALID_CLOCK", None))
            self.assertEqual(info["stages"][stage], dict(entered=1, interrupted=1, measured=0,
                                                         unmeasured=1, sum_seconds=None))

    def test_failed_clock_never_suppresses_a_completed_new_screen(self):
        def reverse(*_):
            self.now = 1

        for role, failed in (("observe", "new_scan"), ("bindings", "binding")):
            info, batch = self.run_packet(**{role: reverse})
            self.assertEqual((info["status"], batch), ("INVALID_CLOCK", None))
            self.assertEqual(info["counts"]["new_requests"], 1)
            self.assertIsNone(info["counts"]["bound"])
            self.assertEqual(info["stages"][failed],
                             dict(entered=1, measured=0, interrupted=1, unmeasured=1,
                                  sum_seconds=None))
            if role == "bindings":
                self.assertEqual(info["stages"]["new_scan"]["sum_seconds"], 4)
                self.assertEqual(info["largest_measured"], ["new_scan"])
            else:
                self.assertNotIn("binding", info["stages"])

    def test_losing_a_clock_after_binding_preserves_both_measurements_once(self):
        # Sample 40 is the final check in the binding phase, 41 starts queue work.
        info, _ = self.run_packet(fault_at=40)
        self.assertIsNone(info["counts"]["bound"])
        self.assertEqual(info["counts"]["new_cards"], 1)
        self.assertEqual(info["stages"]["binding"]["unmeasured"], 1)
        for index in range(41, 47):
            info, batch = self.run_packet(fault_at=index)
            self.assertEqual((info["status"], batch), ("INVALID_CLOCK", None))
            self.assertEqual(info["counts"]["new_cards"], 1)
            self.assertEqual(info["counts"]["bound"], 1)
            for name, seconds in (("new_scan", 4), ("binding", 5)):
                self.assertEqual(info["stages"][name],
                                 dict(entered=1, measured=1, interrupted=0, unmeasured=0,
                                      sum_seconds=seconds))

    def test_interruptions_stop_foreground_without_retry_or_new_clock_reads(self):
        original = KeyboardInterrupt("private-marker")

        def interrupt(*args):
            raise original

        def tail():
            yield CARD
            raise original

        for role, name, samples in (
                ("select", "select", 18), ("approve", "approve", 21),
                ("search", "new_search", 24), ("observe", "new_scan", 27),
                ("tail", "new_scan", 33), ("bindings", "binding", 36)):
            with self.subTest(role=role):
                opts = {"observe": lambda: (FRESH, tail())} if role == "tail" else {role: interrupt}
                with self.assertRaises(KeyboardInterrupt) as caught:
                    self.run_packet(**opts)
                self.assertIs(caught.exception, original)
                info = self.packet.timing()
                self.assertEqual((info["status"], info["foreground_halted"]), ("INTERRUPTED", True))
                self.assertEqual(info["stages"][name],
                                 dict(entered=1, measured=0, interrupted=1, unmeasured=1,
                                      sum_seconds=None))
                self.assertEqual(info["counts"]["complete_screens"], 1)
                self.assertEqual(info["counts"]["cards_fetched"], 1)
                self.assertIsNone(self.packet._guard)
                self.assertIsNone(self.packet._index)
                self.assertIsNone(self.packet._metrics._active)
                self.assertNotIn("private-marker", json.dumps(info))
                with self.assertRaisesRegex(ValueError, "HEADLINE_INACTIVE"):
                    self.packet.finish()
                self.assertEqual(self.packet.timing(), info)
                self.assertEqual(len(self.samples), samples)

    def test_foreground_retry_is_separate_from_prepared_handoff(self):
        info, batch = self.run_packet()
        step = batch.take(ax=True)
        self.assertEqual(step.stage, "recheck")
        self.now += 7
        batch.fail(step, "LOADING", observe=lambda: replace(FRESH))
        retry = batch.take(ax=True)
        self.assertEqual((retry.attempt, retry.stage), (2, "query"))
        self.now += 8
        batch.advance(retry, observe=lambda: replace(SEARCH, query="other"))
        timing = batch.checkpoint()[1]["timing"]
        self.assertEqual((timing["attempts"], timing["retries_executed"]), (2, 1))
        self.assertEqual(self.packet.timing(), info)
