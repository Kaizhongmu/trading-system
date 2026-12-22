"""Anonymous assertions for the immutable sheet, review clocks and downstream checks."""
import copy
from dataclasses import replace
import pickle
from unittest import TestCase

from trading_system.core import instant
from trading_system.draft_fields import _timing
from trading_system.draft_checks import _reviewed
from trading_system.editorial_review import answer_digest

if __package__:
    from . import editorial_probe as base
    from . import supplement_probe as probe
else:
    import editorial_probe as base
    import supplement_probe as probe


CLOSE, FREEZE = "2000-01-01T12:01:00Z", "2000-01-01T12:02:00Z"
LATER = "2000-01-01T12:00:09Z"
BEFORE = "2000-01-01T11:59:59.999999Z"


def join(s, extra, signed, now=probe.RECEIVED):
    return s.supplement(extra, approvals=signed, originals=base.ORIGINALS, as_of=now)


class FrozenSupplements(TestCase):
    def test_constructor_cannot_extend_or_fork_a_session(self):
        work, ans, sig, extra, signed = probe._case("partial")
        session = probe._session(work, ans, sig)
        first = session.result
        late = "2000-01-01T12:01:10Z"
        extended = "2000-01-01T12:01:30Z"
        args = (work, ans, sig, base.ORIGINALS, base.END, base.START, extended, FREEZE)
        with self.assertRaisesRegex(ValueError, "EDITORIAL_SUPPLEMENT_CLOCK"):
            join(session, extra, signed, late)
        for construct in (session.__init__, type(session)):
            with self.assertRaisesRegex(ValueError, "EDITORIAL_SESSION_FACTORY"):
                construct(*args)
            self.assertIs(session.result, first)
            with self.assertRaisesRegex(ValueError, "EDITORIAL_SUPPLEMENT_CLOCK"):
                join(session, extra, signed, late)
        self.assertEqual(join(session, extra, signed, CLOSE).summary()["checked_fields"], 21)

        # An unopened sheet must also reject direct construction, even while locked.
        other, answers, proofs, _, _ = probe._case("unsigned")
        with other._session_lock:
            with self.assertRaisesRegex(ValueError, "EDITORIAL_SESSION_FACTORY"):
                type(session)(other, answers, proofs, *args[3:])
        self.assertTrue(probe._session(other, answers, proofs).result.open_items())

    def test_only_one_coordinator_legacy_snapshot_still_independent(self):
        work, ans, sig, extra, signed = probe._case("partial")
        session = probe._session(work, ans, sig)
        with self.assertRaisesRegex(ValueError, "SESSION_EXISTS"):
            probe._session(work, ans, sig)
        for form in (copy.copy, copy.deepcopy, pickle.dumps):
            with self.assertRaises(TypeError):
                form(session)
        with self.assertRaises(AttributeError):
            session.result = None
        old = session.result
        full = join(session, extra, signed)
        self.assertEqual(probe._snapshot(work, ans, sig).summary(), old.summary())
        for a, p in (([], []), (extra, signed), ([], signed), (extra + extra, signed)):
            with self.assertRaises(ValueError):
                join(session, a, p, LATER)
        self.assertIs(session.result, full)

    def test_later_signature_binds_only_the_answer_snapshot_not_the_editable_input(self):
        work, ans, sig, _, signed = probe._case("unsigned")
        session = probe._session(work, ans, sig)
        task = signed[0].task
        pending, = (x for x in ans if x.task is task)
        expected = pending.value
        vars(pending).update(value="other", completed_at=base.END)
        vars(sig[0]).clear()
        with self.assertRaises(ValueError):
            join(session, [], [replace(signed[0], answer_sha256=answer_digest(pending))])
        new = join(session, [], signed)
        self.assertEqual(new.for_request(5)["values"][base.T], expected)
        self.assertEqual(new.summary()["checked_fields"], 21)
        self.assertNotIn("private", repr(new) + repr(session))

    def test_late_answer_can_be_received_then_separately_signed(self):
        work, ans, sig, extra, signed = probe._case("partial")
        session = probe._session(work, ans, sig)
        for bad in (base.END, BEFORE, LATER, "", None):
            with self.assertRaises(ValueError):
                join(session, [replace(extra[0], completed_at=bad)], [])
        midway = join(session, extra, [])
        self.assertEqual(midway.summary()["gaps"], {"AWAITING_REVIEW": 3})
        vars(extra[0]).clear()
        with self.assertRaises(ValueError):
            join(session, [], signed, LATER)
        full = join(session, [], [replace(signed[0], reviewed_at=LATER)], CLOSE)
        self.assertEqual(full.for_request(4)["ready_at"], CLOSE)
        self.assertIsNone(midway.for_request(4)["ready_at"])
        self.assertEqual(full.summary()["checked_fields"], 21)

    def test_wrong_attachments_and_disputes_stay_rejected(self):
        for case in ("blank", "stale", "late", "blank_review"):
            work, _, _, _, _ = probe._case("partial")
            ans, sig = base._answers(work.tasks, case)
            session = probe._session(work, ans, sig)
            before = session.result
            item, = before.open_items()
            task, = (t for t in work.tasks if t.field in item.fields and t.positions == item.positions)
            original, _ = base._answers(work.tasks, "shared")
            reply, = (a for a in original if a.task is task)
            reply = replace(reply, completed_at=base.LATE)
            with self.assertRaisesRegex(ValueError, "SUPPLEMENT_LOCKED"):
                join(session, [reply], [])
            self.assertIs(before, session.result)
            self.assertIsNone(session._entries[task].answer)
            self.assertIsNone(session._entries[task].proof)

    def test_window_is_pinned_before_any_attempt_and_rechecked_at_draft(self):
        work, ans, sig, extra, signed = probe._case("partial")
        fixed = dict(content_cutoff=base.START, registration_cutoff=CLOSE, frozen_at=FREEZE)
        for change in (dict(content_cutoff=BEFORE), dict(registration_cutoff=base.START),
                       dict(frozen_at=base.END)):
            with self.assertRaisesRegex(ValueError, "SUPPLEMENT_CUTOFF"):
                work.review_session(ans, approvals=sig, originals=base.ORIGINALS, as_of=base.END,
                                    **dict(fixed, **change))
        session = probe._session(work, ans, sig)
        for stamp in (base.END, "2000-01-01T12:01:00.000001Z", False):
            with self.assertRaises(ValueError):
                join(session, extra, signed, stamp)
        current = join(session, extra, signed)
        for field, stamp in (("content_cutoff", base.FINISH), ("registration_cutoff", LATER),
                             ("frozen_at", "2000-01-01T12:03:00Z")):
            with self.assertRaisesRegex(ValueError, "DRAFT_CUTOFF"):
                current.check_drafts([None]*8, approvals=[None]*8, originals=base.ORIGINALS,
                                     history={}, **dict(fixed, **{field: stamp}))
        report = current.check_drafts([None]*8, approvals=[None]*8, originals=base.ORIGINALS,
                                      history={}, **fixed)
        self.assertEqual(report.summary()["by_status"], {"NO_BASIS": 8})

    def test_independent_review_time_is_not_an_earlier_registration_permission(self):
        work, ans, sig, extra, signed = probe._case("partial")
        current = join(probe._session(work, ans, sig), extra, signed)
        row = dict(revision=1, first_seen_at=base.START, available_at=probe.SIGNED)
        times = tuple(map(instant, (base.START, CLOSE, CLOSE)))
        req = base._sheet(False)[0]
        ready = current.for_request(0)["ready_at"]
        checks = current._proofs[0]
        self.assertEqual(_timing(row, req.source, checks, *times, reviewed_ready=ready), "BACKDATED")
        self.assertIsNone(_timing(dict(row, available_at=ready), req.source, checks, *times,
                                  reviewed_ready=ready))
        pins = tuple(x for x in sig + signed if 0 in x.task.positions)
        self.assertTrue(_reviewed(checks, pins))
        vars(pins[-1])["extra"] = "unapproved"
        self.assertFalse(_reviewed(checks, pins))
