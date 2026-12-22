"""Review timing is passive, aggregate-only, and survives interrupted observations."""
from dataclasses import replace
import json
import unittest

from trading_system.headlines import HeadlineReview

if __package__:
    from .test_headlines import CARD, FIRST, SECOND, PROOF, SEARCH, VIEW, NEXT
    from .test_headline_handoff import INTENT, FRESH, choose, authorize
else:
    from test_headlines import CARD, FIRST, SECOND, PROOF, SEARCH, VIEW, NEXT
    from test_headline_handoff import INTENT, FRESH, choose, authorize


class ReviewTiming(unittest.TestCase):
    def setUp(self):
        self.now = 10000
        self.samples = 0

    def clock(self):
        self.samples += 1
        return self.now

    def packet(self, *plans):
        plans = plans or (FIRST,)
        return HeadlineReview(plans, approved=plans, source_started={"p": self.now},
                              batch_started=self.now, source_seconds=300,
                              batch_seconds=3600, retries=1, clock=self.clock)

    def observe(self, view, rows, read, scan):
        self.now += read

        def cards():
            self.now += scan
            yield from rows

        return view, cards()

    def inspect(self, packet):
        samples = self.samples
        timing = packet.timing()
        self.assertEqual(packet.timing(), timing)
        self.assertEqual(self.samples, samples)
        self.assertFalse(timing["coverage_verified"] or timing["delivered"])
        data = json.dumps(timing, allow_nan=False)
        for value in ("private-marker", "10000", "frame", "target_ref", "screen_ref",
                      "message_id", "origin", "source_started", "headline", "title"):
            self.assertNotIn(value, data)
        for stage in timing["stages"].values():
            self.assertEqual(stage["entered"], stage["measured"] + stage["unmeasured"])
            self.assertLessEqual(stage["interrupted"], stage["entered"])
        return timing

    def test_waiting_between_screens_is_never_billed_to_a_reader(self):
        packet = self.packet(FIRST, SECOND)
        self.assertEqual(self.inspect(packet)["stages"], {})
        self.now += 20
        self.assertEqual(packet.scan(0, search_view=SEARCH, observe=lambda: self.observe(
            VIEW, (CARD, CARD), 2, 4)), "scanned")
        snap = self.inspect(packet)
        self.assertEqual(snap["status"], "collecting")
        self.assertIsNone(snap["counts"]["review_groups"])
        self.now += 50
        packet.scan(1, search_view=replace(VIEW), observe=lambda: self.observe(NEXT, (CARD,), 4, 0))
        self.now += 10
        self.assertEqual(packet.finish(verified=PROOF)["status"], "review")
        final = self.inspect(packet)
        self.assertEqual(final["status"], "review")
        self.assertEqual({k: v["sum_seconds"] for k, v in final["stages"].items()},
                         dict(search_view=2, search_cards=4, scroll_view=4, scroll_cards=0,
                              grouping=0))
        self.assertEqual(final["largest_measured"], ["search_cards", "scroll_view"])
        self.assertEqual(final["counts"]["grouped_positions"], 3)
        self.assertEqual(final["counts"]["review_groups"], 1)
        self.assertIsNone(final["counts"]["transferable_groups"])
        self.assertEqual(snap["counts"]["complete_screens"], 1)
        self.assertIsNone(packet._metrics._active)
        self.assertIsNone(packet._guard)
        self.assertIsNone(packet._index)

    def test_detached_aggregates_preserve_counts_and_measured_zero(self):
        packet = self.packet(FIRST, SECOND)
        packet.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD, CARD]))
        packet.scan(1, search_view=replace(SEARCH), observe=lambda: (
            NEXT, [CARD, dict(CARD, publisher="other")]))
        result = packet.finish(verified=PROOF)
        timing = self.inspect(packet)
        self.assertFalse(result["groups"])
        self.assertEqual(timing["counts"]["review_groups"], 0)
        self.assertEqual(timing["counts"]["conflict_positions"], 3)
        self.assertEqual(timing["counts"]["cards_fetched"], 4)
        self.assertEqual(timing["stages"]["search_view"],
                         dict(entered=2, measured=2, interrupted=0, unmeasured=0, sum_seconds=0))
        self.assertEqual(timing["largest_measured"], [])
        timing["counts"]["review_groups"] = -1
        timing["stages"]["search_cards"]["sum_seconds"] = 77
        self.assertEqual(self.inspect(packet)["counts"]["review_groups"], 0)
        self.assertEqual(self.inspect(packet)["stages"]["search_cards"]["sum_seconds"], 0)

    def test_timeout_and_empty_screen_remain_distinct_failures(self):
        for rows, scan, status, halted in (([CARD], 300, "SOURCE_TIMEOUT", False),
                                            ([], 1, "AX_MISMATCH", True),
                                            ([{}], 2, "AX_MISMATCH", True)):
            self.setUp()
            packet = self.packet()
            returned = packet.scan(0, search_view=SEARCH,
                                   observe=lambda: self.observe(VIEW, rows, 0, scan))
            self.assertEqual(returned, status)
            snap = self.inspect(packet)
            self.assertEqual(snap["foreground_halted"], halted)
            self.assertEqual(snap["counts"]["complete_screens"], 0)
            self.assertEqual(snap["counts"]["cards_fetched"], len(rows))
            self.assertIsNone(snap["counts"]["grouped_positions"])
            self.assertEqual(snap["stages"]["search_cards"],
                             dict(entered=1, measured=1, interrupted=1, unmeasured=0,
                                  sum_seconds=scan))
            self.assertEqual(packet.finish()["status"], status)
            self.assertEqual(self.inspect(packet), snap)

    def test_bad_clock_on_second_visit_keeps_only_the_first_settled_duration(self):
        packet = self.packet(FIRST, SECOND)
        packet.scan(0, search_view=SEARCH, observe=lambda: self.observe(VIEW, (CARD,), 2, 3))
        packet.scan(1, search_view=replace(SEARCH), observe=lambda: self.observe(NEXT, (CARD,), -1, 1))
        status = self.inspect(packet)
        self.assertEqual(status["status"], "INVALID_CLOCK")
        self.assertTrue(status["foreground_halted"])
        self.assertEqual(status["counts"]["complete_screens"], 1)
        self.assertEqual(status["stages"]["search_view"],
                         dict(entered=2, measured=1, interrupted=1, unmeasured=1, sum_seconds=2))
        self.assertEqual(status["stages"]["search_cards"]["sum_seconds"], 3)
        self.assertIsNone(packet._metrics._active)

    def test_interruption_without_a_reliable_end_does_not_create_a_zero(self):
        packet = self.packet()
        def observe():
            with self.assertRaisesRegex(ValueError, "HEADLINE_INACTIVE"):
                packet.timing()
            raise KeyboardInterrupt("private-marker")
        with self.assertRaises(KeyboardInterrupt):
            packet.scan(0, search_view=SEARCH, observe=observe)
        timing = self.inspect(packet)
        self.assertEqual(timing["status"], "INTERRUPTED")
        self.assertEqual(timing["stages"]["search_view"],
                         dict(entered=1, measured=0, interrupted=1, unmeasured=1, sum_seconds=None))
        self.assertIsNone(packet._metrics._active)

    def test_grouping_never_uses_the_last_good_sample_for_a_failed_end(self):
        packet = self.packet()
        packet.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD]))
        before = self.samples
        def broken():
            return self.clock() if self.samples == before else float("nan")
        packet._guard._clock = broken
        self.assertEqual(packet.finish(verified=PROOF)["status"], "INVALID_CLOCK")
        timing = self.inspect(packet)
        self.assertEqual(timing["stages"]["grouping"]["unmeasured"], 1)
        self.assertIsNone(timing["counts"]["grouped_positions"])
        self.assertIsNone(packet._metrics._active)

    def test_rejected_proofs_keep_the_original_error_and_end_the_packet(self):
        packet = self.packet()
        packet.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD]))
        with self.assertRaisesRegex(ValueError, "HEADLINE_PROOFS"):
            packet.finish(verified=list(PROOF))
        info = self.inspect(packet)
        self.assertEqual((info["status"], info["foreground_halted"]), ("REJECTED", False))
        self.assertIsNone(info["stages"]["grouping"]["sum_seconds"])
        self.assertIsNone(packet._index)

    def test_no_new_observation_after_precheck_failure(self):
        packet = self.packet()
        self.now += 300
        self.assertEqual(packet.scan(0, search_view=replace(SEARCH, frontmost=False),
                                     observe=self.fail), "SOURCE_TIMEOUT")
        snap = self.inspect(packet)
        self.assertEqual(snap["stages"], {})
        self.assertTrue(snap["foreground_halted"])

    def test_failed_discovery_can_be_inspected_even_when_no_batch_is_returned(self):
        packet = self.packet()
        packet.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD]))
        def broken(_):
            self.now += 3
            return [replace(INTENT, screen_ref="frame")]
        result, batch = packet.handoff(
            verified=PROOF, select=choose, approve=authorize, search=lambda: replace(SEARCH),
            observe=lambda: self.observe(FRESH, (CARD,), 2, 5), bindings=broken)
        self.assertIsNone(batch)
        self.assertEqual(result["status"], "BINDING_REQUIRED")
        summary = self.inspect(packet)
        self.assertEqual(summary["counts"]["held"], 1)
        self.assertEqual(summary["stages"]["new_scan"]["sum_seconds"], 7)
        self.assertEqual(summary["stages"]["binding"]["sum_seconds"], 3)
        self.assertEqual(summary["stages"]["binding"]["interrupted"], 1)
        self.assertEqual(summary["largest_measured"], ["new_scan"])
