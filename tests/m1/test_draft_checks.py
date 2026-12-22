"""Only anonymous handoff controls and invalid proposal bytes, never an article or release."""
from dataclasses import replace
import json
from unittest import TestCase

from trading_system.core import digest, instant
from trading_system.draft_checks import DraftPin, _reviewed, _state
from trading_system.draft_fields import Metadata, _timing

if __package__:
    from . import editorial_probe as probe
    from .test_draft_original import _calls
    from .test_editorial_gaps import reviewed
    from .test_editorial import SOURCE, T
else:
    import editorial_probe as probe
    from test_draft_original import _calls
    from test_editorial_gaps import reviewed
    from test_editorial import SOURCE, T


BAD = b'{"incomplete":"private-marker"}'
AFTER = "2000-01-01T12:00:06.000001Z"
BEFORE = "2000-01-01T11:59:59.999999Z"
META = Metadata(T[0], T[4], None, None, "media", None, None, "pending", "partial", ("x",))


def controls(case="shared"):
    rows, work, result = reviewed(case)
    _, checks = probe._answers(work.tasks, case)
    # Independently route the actual review objects using the original task positions.
    names = {k: str(i) for i, k in enumerate(probe.ORIGINALS)}
    pins = [DraftPin(i, replace(row), names[row.source.key], 1, digest(BAD), (), META,
                     tuple(replace(c) for c in checks if i in c.task.positions),
                     "private-basis", T[0], T[5], T[0], T[5], T[7]) for i, row in enumerate(rows)]
    settings = dict(approvals=pins, originals=probe.ORIGINALS.copy(),
                    history={name: () for name in names.values()},
                    content_cutoff=T[0], registration_cutoff=T[5], frozen_at=T[6])
    return result, [BAD] * len(pins), settings


class DraftChecks(TestCase):
    def test_local_controls_cannot_issue_a_registration_or_inherit_a_mutable_projection(self):
        result, raw, opts = controls()
        mine = result.for_request(2)
        mine["gaps"]["bad"] = "bad"
        mine["reviews"].clear()
        mine["values"].clear()
        with _calls() as calls:
            report = result.check_drafts(raw, **opts)
        self.assertEqual(report.summary()["by_status"], {"DRAFT_ORIGINAL": 8})
        self.assertEqual(calls["validate"], 3)
        for field in ("coverage_verified", "registered", "delivered"):
            self.assertFalse(report.summary()[field])
        self.assertEqual(report.for_request(2).differences, ())
        for v in ("private", "basis", digest(BAD)):
            self.assertNotIn(v, json.dumps(report.summary()) + repr(opts["approvals"]))
        with self.assertRaisesRegex(ValueError, "DRAFT_POSITION"):
            report.for_request(False)
        self.assertFalse(result.open_items())
        for drafts, pins in ((raw[:-1], opts["approvals"]), (raw, opts["approvals"][1:])):
            with self.assertRaisesRegex(ValueError, "DRAFT_SHEET"):
                result.check_drafts(drafts, **dict(opts, approvals=pins))

    def test_altered_permission_scope_or_proof_blocks_only_that_row(self):
        result, raw, opts = controls()
        pins = opts["approvals"]
        p = pins[2]
        q = p.reviews[0]
        self.assertTrue(_reviewed(p.reviews, tuple(reversed(p.reviews))))
        for signed in (p.reviews[1:], p.reviews + (q,), (q, q, q),
                       (replace(q, answer_sha256="bad"),) + p.reviews[1:],
                       (replace(q, review_ref="x"),) + p.reviews[1:],
                       (replace(q, reviewed_at=T[6]),) + p.reviews[1:],
                       controls()[2]["approvals"][2].reviews):
            pins[2] = replace(p, reviews=signed)
            self.assertEqual(result.check_drafts(raw, **opts).summary()["by_status"],
                             {"DRAFT_ORIGINAL": 7, "REVIEW_CONFLICT": 1})
        changed = (dict(position=True), dict(position=1), dict(basis_ref="  "),
                   dict(revision=True), dict(revision=2), dict(metadata=None),
                   dict(request=pins[1].request), dict(request=replace(p.request, permission_ref="z")),
                   dict(request=replace(p.request, method_ref="z")),
                   dict(request=replace(p.request, fields=p.request.fields[:1])))
        for change in changed:
            pins[2] = replace(p, **change)
            self.assertEqual(result.check_drafts(raw, **opts).summary()["by_status"],
                             {"DRAFT_ORIGINAL": 7, "DRAFT_BASIS": 1})

    def test_scope_conflicts_do_not_depend_on_order_and_do_not_merge_answers(self):
        for i in (0, 2, 4, 5, 6):
            result, raw, opts = controls()
            pins = opts["approvals"]
            p = pins[i]
            for change in (dict(sha256=digest(b"x")), dict(revision=2, previous=(digest(b"p"),)),
                           dict(article_id="different")):
                pins[i] = replace(p, **change)
                self.assertEqual(result.check_drafts(raw, **opts).summary()["by_status"],
                                 {"DRAFT_ORIGINAL": 3, "DRAFT_CONFLICT": 5})
            pins[i] = p
            raw[i] = BAD + b" "
            self.assertEqual(result.check_drafts(raw, **opts).summary()["by_status"],
                             {"DRAFT_ORIGINAL": 3, "DRAFT_CONFLICT": 5})
        # Same edition, same original bytes, but a different actual receipt.
        result, raw, opts = controls()
        pins = opts["approvals"]
        pins[1] = replace(pins[1], article_id=pins[2].article_id)
        self.assertEqual(result.check_drafts(raw, **opts).summary()["by_status"],
                         {"DRAFT_ORIGINAL": 2, "DRAFT_CONFLICT": 6})

    def test_source_bytes_and_known_revision_history_are_rechecked(self):
        for missing, reason in ((None, "NO_ORIGINAL"), (b"changed", "ORIGINAL_MISMATCH")):
            result, raw, opts = controls()
            opts["originals"][probe.FIRST, "x"] = missing
            self.assertEqual(result.check_drafts(raw, **opts).summary()["by_status"],
                             {"DRAFT_ORIGINAL": 3, reason: 5})
        for prior in (None, (b"unexpected",), [], {}):
            result, raw, opts = controls()
            key = opts["approvals"][2].article_id
            opts["history"][key] = prior
            self.assertEqual(result.check_drafts(raw, **opts).summary()["by_status"],
                             {"DRAFT_ORIGINAL": 3, "DRAFT_HISTORY": 5})
        result, raw, opts = controls("missing")
        self.assertEqual(result.check_drafts(raw, **opts).summary()["by_status"],
                         {"DRAFT_ORIGINAL": 6, "INCOMPLETE": 2})

    def test_no_draft_or_no_authority_must_not_use_a_sibling(self):
        result, raw, opts = controls("partial")
        opts["approvals"][5] = None
        raw[6] = None
        report = result.check_drafts(raw, **opts)
        self.assertEqual(report.summary()["by_status"],
                         {"INCOMPLETE": 3, "NO_BASIS": 1, "NO_DRAFT": 1, "DRAFT_ORIGINAL": 3})
        self.assertEqual(report.summary()["differences"], {"translated_title": 3})
        for i in (0, 2, 4):
            self.assertEqual(report.for_request(i).differences, ("translated_title",))

    def test_cutoffs_authorization_and_expiry_are_independently_fixed(self):
        result, raw, opts = controls()
        pins = opts["approvals"]
        p = pins[1]
        for change in (dict(authorized_at=T[1]), dict(valid_until=T[6]), dict(checked_at=AFTER),
                       dict(content_cutoff=T[1]), dict(registration_cutoff=T[6]),
                       dict(checked_at="bad"), dict(authorized_at=None)):
            pins[1] = replace(p, **change)
            self.assertEqual(result.check_drafts(raw, **opts).for_request(1).status, "DRAFT_CLOCK")
        pins[1] = replace(p, valid_until=AFTER, content_cutoff="2000-01-01T07:00:00-05:00")
        self.assertEqual(result.check_drafts(raw, **opts).for_request(1).status, "DRAFT_ORIGINAL")
        for change in (dict(registration_cutoff=T[7]), dict(frozen_at=T[4]), dict(content_cutoff=T[6])):
            with self.assertRaisesRegex(ValueError, "DRAFT_CUTOFF"):
                result.check_drafts(raw, **dict(opts, **change))
        with _calls() as calls:
            report = result.check_drafts(raw, **dict(opts, content_cutoff=BEFORE))
        self.assertEqual(report.summary()["by_status"], {"LATE_SOURCE": 8})
        self.assertFalse(calls["validate"])

    def test_comparison_alone_never_upgrades_scope_or_changes_coverage(self):
        base = dict(admission="evidence", coverage="complete", missing_fields=[], duplicate_of=None)
        for change, status in ((dict(admission="pending"), "PENDING"),
                               (dict(admission="lead"), "LEAD"), (dict(coverage="partial"), "PARTIAL"),
                               (dict(missing_fields=["a"]), "PARTIAL"), (dict(duplicate_of="x"), "PENDING")):
            self.assertEqual(_state(dict(base, **change), "checked_fields").status, status)
        for incomplete in ("partial_scope", "pending_time", "lead", "incomplete"):
            self.assertEqual(_state(base, incomplete).status, "INSUFFICIENT_SCOPE")
        self.assertEqual(_state(base, "checked_fields").status, "FIELDS_MATCH")
        row = dict(revision=1, available_at=AFTER, first_seen_at=T[1])
        self.assertEqual(_timing(row, SOURCE, (), instant(T[2]), instant(T[6]), instant(T[8])),
                         "LATE_DRAFT")
