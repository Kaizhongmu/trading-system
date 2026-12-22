"""Anonymous review gaps by exact editorial position. No external calls or registration."""
from dataclasses import FrozenInstanceError, replace
from unittest import TestCase

from trading_system.editorial_gaps import OpenItem, _open_items

if __package__:
    from . import editorial_probe as probe
else:
    import editorial_probe as probe


T, D, B = probe.ALL
MISSING = (((3, 7), (T, D)), ((3,), (B,)))
CHANGED = (((0, 2, 4), (T,)), ((0, 2), (D,)), ((2, 4), (B,)),
           ((5,), (T, D, B)), ((6,), (T, D, B)))


def reviewed(case):
    batch, _ = probe._read()
    initial, final = probe.ORIGINALS.copy(), probe.ORIGINALS.copy()
    if case == "missing":
        del initial[probe.FIRST, "y"]
    elif case == "changed":
        final[probe.FIRST, "x"] += b" "
    separate = case == "separate"
    rows = probe._sheet(separate)
    work = batch.editorial_work(rows, approved=probe._sheet(separate), originals=initial,
                                as_of=probe.START)
    answers, checks = probe._answers(work.tasks, case)
    return rows, work, work.review(answers, approvals=checks, originals=final, as_of=probe.END)


class EditorialGaps(TestCase):
    def test_only_gaps_are_reported_and_every_checked_field_survives(self):
        cases = (
            ("missing", "original", MISSING, 16),
            ("changed", "original", CHANGED, 8),
            ("partial", "processing", (((0, 2, 4), (T,)),), 18),
            ("blank", "processing", (((3, 7), (D,)),), 19),
            ("unsigned", "review", (((5,), (T,)),), 20),
            ("blank_review", "review", (((6,), (T,)),), 20),
            ("stale", "conflict", (((2, 4), (B,)),), 19),
            ("late", "conflict", (((0, 2), (D,)),), 19),
        )
        for case, stage, routes, kept in cases:
            with self.subTest(case=case):
                rows, _, result = reviewed(case)
                before = [result.for_request(i) for i in range(len(rows))]
                items = result.open_items()
                reason = probe.FAULTS[case][2]
                self.assertEqual(items, tuple(OpenItem(indices, fields, reason, stage)
                                              for indices, fields in routes))
                self.assertEqual(result.summary()["checked_fields"], kept)
                actual = [(i, f, item.reason) for item in items for i in item.positions for f in item.fields]
                self.assertCountEqual(actual, [(i, f, why) for i, row in enumerate(before)
                                               for f, why in row["gaps"].items()])
                self.assertEqual(before, [result.for_request(i) for i in range(len(rows))])
                self.assertFalse(any(row["registered"] or row["delivered"] for row in before))

    def test_complete_requests_with_limited_scope_or_unknown_time_need_no_field_work(self):
        for case in ("shared", "separate"):
            _, _, result = reviewed(case)
            self.assertEqual(result.summary()["by_status"],
                             dict(pending_time=2, partial_scope=2, checked_fields=4))
            self.assertEqual(result.open_items(), ())

    def test_no_initial_tasks_still_reports_separate_receipts_and_exemptions(self):
        batch, _ = probe._read()

        def sheet():
            rows = probe._sheet(False)
            return [replace(rows[i], fields=(D, B), title_exemption_ref=exemption)
                    for i, exemption in ((0, "a"), (2, "a"), (4, "b"), (1, "a"))]

        work = batch.editorial_work(sheet(), approved=sheet(), originals={}, as_of=probe.START)
        self.assertEqual(work.tasks, ())
        result = work.review([], approvals=[], originals=probe.ORIGINALS, as_of=probe.END)
        self.assertEqual(result.open_items(), tuple(
            OpenItem(indices, (D, B), "NO_ORIGINAL", "original") for indices in ((0, 1), (2,), (3,))))

    def test_different_problems_do_not_merge_even_for_identical_positions_and_stage(self):
        _, work, _ = reviewed("shared")
        answers, approvals = probe._answers(work.tasks, "shared")
        answers = [a for a in answers if a.task.positions != (1,) or a.task.field != T]
        answers = [replace(a, value=a.value._replace(summary=" "))
                   if a.task.positions == (1,) and a.task.field == B else a for a in answers]
        approvals = [r for r in approvals if r.task.positions != (1,) or r.task.field == B]
        result = work.review(answers, approvals=approvals, originals=probe.ORIGINALS, as_of=probe.END)
        self.assertEqual(result.open_items(), (
            OpenItem((1,), (T,), "NO_ANSWER", "processing"),
            OpenItem((1,), (D,), "AWAITING_REVIEW", "review"),
            OpenItem((1,), (B,), "INVALID_FIELD", "processing")))

    def test_locations_are_detached_and_missing_tasks_cannot_be_inferred_from_a_partial_answer(self):
        rows, work, result = reviewed("partial")
        item, = result.open_items()
        self.assertEqual(set(vars(item)), {"positions", "fields", "reason", "stage"})
        with self.assertRaises(FrozenInstanceError):
            item.reason = "other"
        copies = [result.for_request(i) for i in range(len(rows))]
        copies[0]["gaps"].clear()
        self.assertEqual(result.open_items(), (item,))
        self.assertNotIn("positions", result.for_request(0))
        copies[0]["values"][T] = "x"
        with self.assertRaisesRegex(ValueError, "EDITORIAL_GAP_SCOPE"):
            _open_items(rows, work.tasks, copies)
