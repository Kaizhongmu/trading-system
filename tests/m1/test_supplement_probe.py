"""Check incremental inputs against complete snapshots, including rejection and retry."""
from dataclasses import replace
import json
from unittest import TestCase

from trading_system.editorial_review import answer_digest

if __package__:
    from . import editorial_probe as base
    from . import supplement_probe as probe
else:
    import editorial_probe as base
    import supplement_probe as probe


class SupplementProbe(TestCase):
    def test_equal_final_fields_and_only_touched_rows_wait_for_supplement(self):
        for case, kept, delta_only, added, affected in (
                ("partial", 18, {"rejected": False, "checked_fields": 3}, 1, 3),
                ("unsigned", 20, {"rejected": True}, 0, 1)):
            with self.subTest(case=case):
                report = probe.compare(case)
                self.assertEqual(report, dict(
                    initial_checked=kept, delta_only=delta_only,
                    snapshot_answers=15, snapshot_reviews=15,
                    supplement_answers=added, supplement_reviews=1,
                    originals_per_pass=3, affected_rows=affected,
                    requests=8, checked_fields=21, gaps={}, registered=False, delivered=False,
                    by_status=dict(partial_scope=2, pending_time=2, checked_fields=4)))
                self.assertNotIn("private", json.dumps(report))

    def test_different_work_and_an_extra_previously_signed_field_reject_the_whole_step(self):
        work, answers, checks, extra, approvals = probe._case("partial")
        _, _, _, other, foreign = probe._case("partial")
        self.assertEqual(extra, other)
        self.assertIsNot(extra[0].task, other[0].task)
        previous, = (a for a in answers if a.task == checks[0].task)
        session = probe._session(work, answers, checks)
        for added, supplied in ((other, foreign), (extra, foreign),
                                (extra + [previous], approvals + checks[:1])):
            self.reject(session, added, supplied)

    def test_second_supplement_does_not_move_the_first_receipt_or_overwrite_history(self):
        work, answers, checks, extra, approvals = probe._case("partial")
        unsigned, = (a for a in answers if a.task.positions == (5,) and a.task.field == base.T)
        initial = [p for p in checks if p.task is not unsigned.task]
        session = probe._session(work, answers, initial)
        first = session.supplement(extra, approvals=approvals, originals=base.ORIGINALS.copy(),
                                   as_of=probe.RECEIVED)
        rows = probe._rows(first)
        self.assertEqual(first.summary()["gaps"], {"AWAITING_REVIEW": 1})
        signed = replace(approvals[0], task=unsigned.task, review_ref="private-later",
                         answer_sha256=answer_digest(unsigned), reviewed_at="2000-01-01T12:00:09Z")
        second = session.supplement([], approvals=[signed], originals=base.ORIGINALS.copy(),
                                    as_of="2000-01-01T12:00:10Z")
        self.assertEqual(probe._rows(first), rows)
        self.assertEqual(second.summary()["checked_fields"], 21)
        for i, row in enumerate(rows):
            if i == 5:
                self.assertEqual(second.for_request(i)["ready_at"], "2000-01-01T12:00:10Z")
            else:
                self.assertEqual(second.for_request(i), row)

    def test_valid_pins_do_not_authorize_backdating_or_approving_a_different_answer(self):
        work, answers, checks, extra, approvals = probe._case("partial")
        session = probe._session(work, answers, checks)
        for at in (base.END, probe.RECEIVED):
            answer = replace(extra[0], completed_at=at)
            proof = replace(approvals[0], answer_sha256=answer_digest(answer))
            self.reject(session, [answer], [proof])
        work, answers, checks, _, approvals = probe._case("unsigned")
        session = probe._session(work, answers, checks)
        previous, = (a for a in answers if a.task == approvals[0].task)
        changed = replace(previous, completed_at=base.LATE)
        changed_proof = replace(approvals[0], answer_sha256=answer_digest(changed))
        for added, proof in (([], replace(approvals[0], reviewed_at=base.END)),
                             ([], replace(approvals[0], reviewed_at="2000-01-01T12:00:09Z")),
                             ([], changed_proof), ([changed], changed_proof)):
            self.reject(session, added, [proof])

    def test_even_an_unaffected_original_is_required_then_retry_at_a_later_time(self):
        for case in ("partial", "unsigned"):
            for key, changed in (((base.OTHER, "x"), False), ((base.FIRST, "x"), True)):
                work, answers, checks, extra, approvals = probe._case(case)
                session = probe._session(work, answers, checks)
                originals = base.ORIGINALS.copy()
                if changed:
                    originals[key] += b" "
                else:
                    del originals[key]
                self.reject(session, extra, approvals, originals)
                result = session.supplement(extra, approvals=approvals,
                                            originals=base.ORIGINALS.copy(),
                                            as_of="2000-01-01T12:00:09Z")
                self.assertEqual(result.summary()["checked_fields"], 21)
                for i in base.FAULTS[case][0]:
                    self.assertEqual(result.for_request(i)["ready_at"], "2000-01-01T12:00:09Z")

    def test_same_error_code_cannot_mask_missing_or_changed_bytes_in_the_new_pass(self):
        key = base.OTHER, "x"
        missing = base.ORIGINALS.copy()
        del missing[key]
        bad = {**missing, key: b"-"}
        for planning, initial, invalid, reason in (
                (missing, None, missing, "NO_ORIGINAL"),
                (None, missing, missing, "NO_ORIGINAL"),
                (None, bad, {**missing, key: b"--"}, "ORIGINAL_MISMATCH")):
            with self.subTest(planning_gap=planning is not None, reason=reason):
                work, answers, checks, extra, approvals = probe._case("partial", planning)
                session = probe._session(work, answers, checks, initial)
                held = session.result.for_request(1)
                self.assertEqual(held["gaps"], dict.fromkeys(base.ALL, reason))
                self.reject(session, extra, approvals, invalid)
                if planning is None:
                    locked, = (a for a in answers if a.task.positions == (1,)
                               and a.task.field == base.T)
                    answer = replace(locked, completed_at=base.LATE)
                    proof = replace(approvals[0], task=answer.task, review_ref="private-held",
                                    answer_sha256=answer_digest(answer))
                    self.reject(session, [answer], [proof])
                # A complete resupply permits the unrelated title only.
                result = session.supplement(extra, approvals=approvals,
                                            originals=base.ORIGINALS.copy(),
                                            as_of="2000-01-01T12:00:09Z")
                self.assertEqual(result.for_request(1), held)
                self.assertEqual(result.summary()["gaps"], {reason: 3})
                self.assertEqual(result.summary()["checked_fields"], 18)

    def reject(self, session, extra, approvals, originals=None):
        first = session.result
        rows, gaps = probe._rows(first), first.open_items()
        with self.assertRaises(ValueError):
            session.supplement(extra, approvals=approvals, as_of=probe.RECEIVED,
                               originals=base.ORIGINALS.copy() if originals is None else originals)
        self.assertIs(session.result, first)
        self.assertEqual((probe._rows(first), first.open_items()), (rows, gaps))
