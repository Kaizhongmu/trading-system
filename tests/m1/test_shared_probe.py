"""Manual physical plans versus jointly approved requests on anonymous positions."""
from unittest import TestCase

if __package__:
    from .headline_probe import A, B, _reference
    from .shared_probe import compare, mixed, seven
else:
    from headline_probe import A, B, _reference
    from shared_probe import compare, mixed, seven


class SharedProbe(TestCase):
    def test_late_conflicts_reach_all_original_requests_in_group_order(self):
        case = mixed()
        counts, report, routed = compare(case)
        self.assertEqual((report["groups"], report["conflicts"]), _reference(case[0], case[-1]))
        self.assertEqual((counts["requests"], counts["physical_screens"], counts["card_visits"]),
                         (10, 6, 37))
        self.assertEqual((counts["search"], counts["scroll"], counts["rescan"]), (4, 1, 1))
        self.assertEqual((counts["grouped_positions"], counts["conflicts"]), (24, 9))
        self.assertEqual((counts["routed_positions"], counts["routed_conflicts"]), (39, 17))
        self.assertEqual(routed[0]["conflicts"], (5, 6, 7))
        self.assertEqual(routed[0], routed[1])
        self.assertEqual(routed[2]["groups"], ((1,), (3, 6), (2,), (0, 7)))
        self.assertEqual(routed[3]["groups"], ((2,), (0,), (1,)))
        self.assertEqual(routed[4:7], [routed[4]] * 3)
        self.assertEqual(routed[-1]["conflicts"], (2,))
        self.assertEqual(routed[-1]["groups"], ((0, 1),))

    def test_same_words_alone_do_not_share_distinct_observations(self):
        screens = (("p", "q", "s", (A,)), ("p", "q", "s", (B, B)))
        for refs in ((None, None), ("a", "b")):
            sheet = tuple(("p", "q", "s", "search", ref, None) for ref in refs)
            case = screens, ("search", "search"), sheet, ((0,), (1,)), frozenset({A, B})
            counts, _, routed = compare(case)
            self.assertEqual(counts["requests"], counts["physical_screens"])
            self.assertEqual([r["groups"] for r in routed], [((0,),), ((0, 1),)])

    def test_seven_sources_three_queries_keep_the_same_physical_work(self):
        separate, original, one = compare(seven(False))
        shared, report, two = compare(seven(True))
        self.assertEqual(report, original)
        self.assertEqual(two, [item for item in one for _ in range(2)])
        self.assertEqual((separate["requests"], shared["requests"]), (21, 42))
        self.assertEqual((separate["shared_screens"], shared["shared_screens"]), (0, 21))
        self.assertEqual((separate["routed_positions"], shared["routed_positions"]), (1008, 2016))
        self.assertEqual(separate["clock_samples"], shared["clock_samples"])
        for counts in (separate, shared):
            self.assertEqual(counts["physical_screens"], 21)
            self.assertEqual(counts["complete_screens"], 21)
            self.assertEqual(counts["card_visits"], 1008)
            self.assertEqual(counts["grouped_positions"], 1008)

    def test_last_stream_fault_keeps_the_original_stop_and_releases_nothing(self):
        for sample, status in ((-1, "INVALID_CLOCK"), (300, "SOURCE_TIMEOUT"), (3600, "BATCH_TIMEOUT")):
            counts, report, routed = compare(mixed(), fault=sample)
            self.assertEqual(report["status"], status)
            self.assertEqual((counts["physical_screens"], counts["complete_screens"]), (6, 5))
            self.assertEqual(routed, [dict(status=status, groups=(), conflicts=(),
                                          delivered=False, coverage_verified=False)] * 10)
