"""Use only opaque labels and byte tokens, including through the live in-process call chain."""
from dataclasses import replace
import json
import pickle
from unittest import TestCase

from trading_system.core import digest
from trading_system.editorial import EditorialRequest, Material
from trading_system.editorial_review import Answer, Approval, Body, answer_digest
from trading_system.headlines import HeadlineReview
from trading_system.search_batch import SearchBatch

if __package__:
    from .test_editorial_reads import WEB, receipt
    from .test_headline_handoff import INTENT, FRESH, choose, authorize
    from .test_headlines import CARD, FIRST, PROOF, SEARCH, VIEW
    from .test_query_reuse import request
    from .test_screen_results import SHARED
    from .test_search_batch import evidence
else:
    from test_editorial_reads import WEB, receipt
    from test_headline_handoff import INTENT, FRESH, choose, authorize
    from test_headlines import CARD, FIRST, PROOF, SEARCH, VIEW
    from test_query_reuse import request
    from test_screen_results import SHARED
    from test_search_batch import evidence


T = tuple(f"2000-01-01T12:00:0{i}Z" for i in range(9))
RAW = b"opaque"
SOURCE = Material("batch", "a", 1, "private", "u", "p", "web", "x", "v", "s", "h",
                  digest(RAW), "body", "exact", T[0], T[1], T[2])
FIELDS = ("translated_title", "domains", "body")
VALUES = dict(translated_title="zh", domains=("d",), body=Body("z", ("f",), (("k", "o"),)))
REQ = EditorialRequest(0, WEB, SOURCE, T[3], "method", "permission", FIELDS)


def answers(work):
    replies = [Answer(task, VALUES[task.field], T[4]) for task in work.tasks]
    checks = [Approval(a.task, answer_digest(a), "pin", T[5]) for a in replies]
    return replies, checks


class Editorial(TestCase):
    def setUp(self):
        self.now = 11
        self.options = dict(batch_ref="batch", source_started={"p": 10}, batch_started=0,
                            source_seconds=300, batch_seconds=3600, retries=1, clock=lambda: self.now)
        self.raw = {SOURCE.key: RAW}
        self.batch = self.completed(WEB)

    def completed(self, *targets, version="v"):
        b = SearchBatch.from_sheet(targets, approved=targets, ax_window_ref=None, ax_tab_ref=None,
                                   **self.options)
        b.advance(b.take(ax=False), observe=lambda: receipt(version=version))
        return b

    def plan(self, *rows, **options):
        rows = rows or (REQ,)
        b = options.pop("batch", self.batch)
        config = dict(approved=[replace(r) for r in rows], as_of=T[3], originals=self.raw)
        return b.editorial_work(rows, **(config | options))

    def review(self, work, replies=None, checks=None, **options):
        a, c = answers(work)
        config = dict(approvals=c if checks is None else checks, originals=self.raw, as_of=T[6])
        return work.review(a if replies is None else replies, **(config | options))

    def test_permission_does_not_override_read_or_time_and_title_policy(self):
        for change in (dict(batch_ref="x"), dict(leader="s"), dict(attempt=2),
                       dict(record_ref="other"), dict(publisher="other"), dict(channel="other"),
                       dict(state_ref="other"), dict(target_ref="other"), dict(version_ref=None),
                       dict(version_ref="before")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.plan(replace(REQ, source=replace(SOURCE, **change)))
        for change in (dict(position=1), dict(position=True), dict(target=replace(WEB, query="q")),
                       dict(as_of=T[1]), dict(as_of=T[4]), dict(fields=()), dict(fields=("body",)),
                       dict(fields=("translated_title", "extra")), dict(title_exemption_ref="x")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.plan(replace(REQ, **change))
        for change in (dict(published_at=T[2]), dict(available_at=T[0]),
                       dict(time_precision="unknown"), dict(sha256=" "), dict(attempt=True)):
            with self.assertRaises(ValueError):
                replace(SOURCE, **change)
        for invalid in ([replace(REQ, permission_ref="other")], [replace(REQ, method_ref="x")],
                        [replace(REQ, fields=FIELDS[:2])]):
            with self.assertRaisesRegex(ValueError, "EDITORIAL_PERMISSION"):
                self.plan(approved=invalid)
        with self.assertRaisesRegex(ValueError, "EDITORIAL_SHEET"):
            self.plan(approved=[])
        with self.assertRaisesRegex(ValueError, "REPEATED_EDITORIAL_ITEM"):
            self.plan(REQ, REQ)

    def test_source_reconciliation_when_processing_follows_the_collection_deadline(self):
        before = self.batch.checkpoint()
        self.now = 310
        work = self.plan()
        self.assertEqual(self.batch.checkpoint(), before)
        self.assertIsNone(self.batch.take(ax=False))
        results = self.review(work)
        out = results.for_request(0)
        self.assertEqual((out["values"], out["status"], out["ready_at"]), (VALUES, "checked_fields", T[5]))
        self.assertEqual(out["values"]["body"].claim_type, "mixed")
        out["values"].clear()
        self.assertEqual(results.for_request(0)["values"], VALUES)
        for private in (work, results):
            with self.assertRaises(TypeError):
                pickle.dumps(private)
            summary = private.summary()
            self.assertFalse(summary["registered"] or summary["delivered"])
            for token in ("private", "opaque", "permission", SOURCE.sha256, "2000-", "method"):
                self.assertNotIn(token, json.dumps(summary))
        self.assertNotIn(SOURCE.sha256, repr(work.tasks))
        with self.assertRaises(ValueError):
            results.for_request(False)

    def test_only_confirmed_revision_can_be_used_and_neither_binding_is_rewritten(self):
        blank = replace(WEB, version_ref=None)
        work = self.plan(replace(REQ, target=blank), batch=self.completed(blank))
        self.assertEqual(work.summary()["planned_fields"], 3)
        no_version = self.completed(blank, version=None)
        self.assertEqual(self.plan(replace(REQ, target=blank, source=replace(SOURCE, version_ref=None)),
                                   batch=no_version).summary()["planned_fields"], 3)
        with self.assertRaisesRegex(ValueError, "EDITORIAL_RECEIPT"):
            self.plan(replace(REQ, target=blank), batch=no_version)

    def test_untranslated_historical_exception_does_not_imply_a_missing_translation(self):
        row = replace(REQ, fields=("body", "domains"), title_exemption_ref="exempt")
        work = self.plan(row)
        out = self.review(work).for_request(0)
        self.assertEqual(out["status"], "checked_fields")
        self.assertNotIn("translated_title", out["values"])
        with self.assertRaises(ValueError):
            replace(row, title_exemption_ref="  ")

    def test_partial_fields_and_missing_or_changed_material_stay_separate(self):
        for original, problem in (({}, "NO_ORIGINAL"), ({SOURCE.key: b"y"}, "ORIGINAL_MISMATCH")):
            work = self.plan(originals=original)
            self.assertFalse(work.tasks)
            self.assertEqual(work.summary()["held_fields"], 3)
            self.assertEqual(self.review(work).for_request(0)["gaps"], dict.fromkeys(FIELDS, problem))
            changed = self.review(self.plan(), originals=original).for_request(0)
            self.assertFalse(changed["values"])
            self.assertEqual(changed["gaps"], dict.fromkeys(FIELDS, problem))
        other = replace(WEB, origin="b")
        item = replace(REQ, position=1, target=other, fields=FIELDS[:1])
        work = self.plan(REQ, item, batch=self.completed(WEB, other))
        self.assertEqual([task.positions for task in work.tasks], [(0, 1), (0,), (0,)])
        self.assertEqual(self.review(work).for_request(1)["status"], "partial_scope")
        conflict = replace(item, source=replace(SOURCE, sha256=digest(b"x")))
        with self.assertRaisesRegex(ValueError, "EDITORIAL_CONFLICT"):
            self.plan(REQ, conflict, batch=self.completed(WEB, other))

    def test_known_version_conflicts_cannot_hide_behind_a_different_receipt(self):
        from itertools import permutations

        other = replace(WEB, origin="b", query="b")
        third = replace(WEB, origin="c", query="c")
        batch = self.completed(WEB, other, third)
        for ref in ("two", "three"):
            batch.advance(batch.take(ax=False), observe=lambda: receipt(ref))
            self.raw[ref, "u"] = RAW
        second = replace(REQ, position=1, target=other,
                         source=replace(SOURCE, leader="b", record_ref="two",
                                        first_seen_at=T[2], available_at=T[3],
                                        published_at="2000-01-01T07:00:00-05:00"))
        pending = replace(REQ, position=2, target=third,
                          source=replace(SOURCE, leader="c", record_ref="three",
                                         time_precision="unknown", published_at=None))
        work = self.plan(REQ, second, pending, batch=batch)
        self.assertEqual(work.summary()["planned_fields"], 9)
        out = self.review(work)
        self.assertEqual(out.summary()["by_status"], {"checked_fields": 2, "pending_time": 1})
        self.assertEqual(out.for_request(2)["status"], "pending_time")
        for invalid in (dict(title="different"), dict(published_at=T[1]), dict(sha256=digest(b"y"))):
            disputed = replace(second, source=replace(second.source, **invalid))
            for rows in permutations((REQ, disputed, pending)):
                with self.subTest(change=list(invalid), order=tuple(r.position for r in rows)):
                    with self.assertRaisesRegex(ValueError, "EDITORIAL_CONFLICT"):
                        self.plan(*rows, batch=batch)
        for precision in ("unknown", "approximate"):
            late = replace(second, source=replace(second.source, published_at=T[2]))
            shallow = replace(pending, fields=FIELDS[:2],
                              source=replace(pending.source, time_precision=precision, level="lead"))
            for rows in ((shallow, late), (late, shallow)):
                with self.subTest(precision=precision, order=tuple(r.position for r in rows)):
                    with self.assertRaisesRegex(ValueError, "EDITORIAL_CONFLICT"):
                        self.plan(*rows, batch=batch)
            for rows in ((shallow, REQ), (REQ, shallow)):
                outputs = self.review(self.plan(*rows, batch=batch))
                self.assertEqual(outputs.for_request(rows.index(shallow))["status"], "pending_time")
                self.assertEqual(outputs.for_request(rows.index(REQ))["status"], "checked_fields")

    def test_shallow_or_unknown_time_material_never_becomes_checked_body(self):
        for level in ("headline", "lead"):
            source = replace(SOURCE, level=level)
            with self.assertRaisesRegex(ValueError, "EDITORIAL_FIELDS"):
                replace(REQ, source=source)
            work = self.plan(replace(REQ, source=source, fields=FIELDS[:2]))
            self.assertEqual(self.review(work).for_request(0)["status"], "lead")
        for precision in ("approximate", "unknown"):
            source = replace(SOURCE, published_at=None, time_precision=precision)
            work = self.plan(replace(REQ, source=source))
            self.assertEqual(self.review(work).for_request(0)["status"], "pending_time")

    def test_anchor_to_approved_content_and_earliest_usable_time(self):
        work = self.plan()
        replies, checks = answers(work)
        self.assertEqual(self.review(work, replies, checks[:-1]).for_request(0)["gaps"],
                         {"body": "AWAITING_REVIEW"})
        out = self.review(work, replies[1:], checks[1:]).for_request(0)
        self.assertEqual((out["status"], out["gaps"], out["ready_at"]),
                         ("incomplete", {"translated_title": "NO_ANSWER"}, None))
        for change, issue in ((dict(answer_sha256="x"), "REVIEW_MISMATCH"),
                              (dict(review_ref=" "), "INVALID_REVIEW"),
                              (dict(reviewed_at=T[3]), "REVIEW_CLOCK"),
                              (dict(reviewed_at=T[7]), "REVIEW_CLOCK")):
            modified = checks[:2] + [replace(checks[2], **change)]
            item = self.review(work, replies, modified).for_request(0)
            self.assertEqual(item["gaps"], {"body": issue})
            self.assertEqual(item["values"]["translated_title"], "zh")
        replies[0] = replace(replies[0], completed_at=T[2])
        checks[0] = replace(checks[0], answer_sha256=answer_digest(replies[0]))
        self.assertEqual(self.review(work, replies, checks).for_request(0)["gaps"],
                         {"translated_title": "REVIEW_CLOCK"})
        with self.assertRaisesRegex(ValueError, "EDITORIAL_REVIEW_CLOCK"):
            self.review(work, as_of=T[2])

    def test_validate_completion_even_before_requesting_independent_review(self):
        other = replace(WEB, origin="b")
        row = replace(REQ, position=1, target=other, fields=FIELDS[:2])
        work = self.plan(REQ, row, batch=self.completed(WEB, other))
        answers0, checks = answers(work)
        for invalid in (" ", "bad", None, "2000-01-01T12:00:02.999999Z",
                        "2000-01-01T12:00:06.000001Z"):
            for signed in (False, True):
                replies = [replace(answers0[0], completed_at=invalid)] + answers0[1:]
                with self.subTest(invalid=invalid, signed=signed):
                    results = self.review(work, replies, checks if signed else checks[1:])
                    self.assertEqual(results.summary()["gaps"], {"REVIEW_CLOCK": 2})
                    for i in (0, 1):
                        out = results.for_request(i)
                        self.assertIsNone(out["ready_at"])
                        self.assertEqual(out["values"]["domains"], VALUES["domains"])
        for when in (T[3], T[6], "2000-01-01T07:00:06-05:00"):
            replies = [replace(answers0[0], completed_at=when)] + answers0[1:]
            self.assertEqual(self.review(work, replies, checks[1:]).summary()["gaps"],
                             {"AWAITING_REVIEW": 2})
            signed = [replace(checks[0], answer_sha256=answer_digest(replies[0]), reviewed_at=T[6])]
            self.assertEqual(self.review(work, replies, signed + checks[1:]).summary()["gaps"], {})
        bad = [replace(answers0[0], value="", completed_at=None)] + answers0[1:]
        self.assertEqual(self.review(work, bad, checks[1:]).summary()["gaps"], {"INVALID_FIELD": 2})

    def test_blank_and_unattributed_fields_cannot_be_reviewed(self):
        work = self.plan()
        data = ((0, " "), (1, ("x", " ")), (1, ("x", "x")), (1, ["x"]),
                (2, Body("s", (), ())), (2, Body("s", (), ((" ", "v"),))),
                (2, Body("s", (" ",), ())), (2, Body("", ("f",), ())))
        for i, invalid in data:
            replies, checks = answers(work)
            replies[i] = replace(replies[i], value=invalid)
            with self.assertRaisesRegex(ValueError, "EDITORIAL_ANSWER"):
                answer_digest(replies[i])
            out = self.review(work, replies, checks).for_request(0)
            self.assertEqual(out["gaps"], {FIELDS[i]: "INVALID_FIELD"})

    def test_matching_task_text_cannot_import_another_sheet_or_orphan_approval(self):
        work = self.plan()
        replies, checks = answers(work)
        for other in (self.plan(), self.plan(replace(REQ, method_ref="y"))):
            with self.assertRaisesRegex(ValueError, "EDITORIAL_TASK"):
                self.review(other, replies, checks)
        with self.assertRaisesRegex(ValueError, "EDITORIAL_TASK"):
            self.review(work, replies + [replies[1]], checks)
        with self.assertRaisesRegex(ValueError, "ORPHAN_EDITORIAL_REVIEW"):
            self.review(work, replies[:1], checks)
        other = self.plan(replace(REQ, permission_ref="other"))
        old_pin = checks[0].answer_sha256
        replies2, checks2 = answers(other)
        checks2[0] = replace(checks2[0], answer_sha256=old_pin)
        self.assertEqual(self.review(other, replies2, checks2).for_request(0)["gaps"],
                         {"translated_title": "REVIEW_MISMATCH"})

    def test_approved_screen_review_all_the_way_to_one_local_editorial_work_item(self):
        for shared in (False, True):
            if shared:
                p = HeadlineReview.from_requests(
                    SHARED, approved=[replace(r) for r in SHARED], draft=True, untouched=True,
                    no_retries=True, **self.options)
            else:
                p = HeadlineReview((FIRST,), approved=(FIRST,), **self.options)
            p.scan(0, search_view=SEARCH, observe=lambda: (VIEW, [CARD]))
            bound = replace(INTENT, screen_ref="fresh")
            _, batch = p.handoff(verified=PROOF, select=choose, approve=authorize,
                                 search=lambda: replace(SEARCH), observe=lambda: (FRESH, [CARD]),
                                 bindings=lambda _: [bound], reuse_first=True)
            self.assertIsNone(p._batch_ref)
            opened = batch.advance(batch.take(ax=True), observe=lambda: (replace(FRESH), [CARD]))
            incoming = request("a", target_ref="r", title=CARD["title"], version_ref="v",
                               screen_ref="fresh")
            batch.advance(opened, observe=lambda: evidence(incoming, "private"))
            src = replace(SOURCE, channel="apple_news", target_ref="r", title=CARD["title"])
            row = replace(REQ, source=src, target=bound)
            work = self.plan(row, batch=batch)
            self.assertEqual(work.summary()["requests"], 1)
            self.assertEqual(self.review(work).for_request(0)["values"], VALUES)
            with self.assertRaisesRegex(ValueError, "EDITORIAL_SOURCE_SCOPE"):
                self.plan(replace(row, source=replace(src, title="other")), batch=batch)
