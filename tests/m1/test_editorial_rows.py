"""Anonymous, locally completed work orders. No news, model, actual approvals or delivery."""
from dataclasses import replace
from unittest import TestCase

from trading_system.core import digest
from trading_system.editorial import RowPick

if __package__:
    from . import editorial_probe as web
    from . import test_editorial_reads as reads
    from . import test_publisher_review as pub
    from . import test_source_accounting as accounting
    from .test_editorial import FIELDS, RAW, REQ, SOURCE, T
else:
    import editorial_probe as web
    import test_editorial_reads as reads
    import test_publisher_review as pub
    import test_source_accounting as accounting
    from test_editorial import FIELDS, RAW, REQ, SOURCE, T


PICK = RowPick(0, "private", "u", "method", "permission", FIELDS)


def single(owner, picks=(PICK,), **changes):
    args = dict(materials=(replace(SOURCE),), approved=[replace(REQ)], originals={SOURCE.key: RAW}, as_of=T[3])
    return owner.editorial_from_rows(picks, **(args | changes))


def web_plan():
    # Independent material order. One physical receipt includes two different articles.
    materials = []
    for record, article in reversed(tuple(web.ORIGINALS)):
        materials.append(replace(
            SOURCE, leader="b" if record == web.OTHER else "a", record_ref=record, article_ref=article,
            sha256=digest(web.ORIGINALS[record, article]), first_seen_at=web.START, available_at=web.START,
            published_at=web.START if article == "x" else None,
            time_precision="exact" if article == "x" else "unknown"))
    picks = [RowPick(i, web.OTHER if i == 1 else web.FIRST, article, method, permission, fields)
             for i, article, method, permission, fields, _ in web.SHEET]
    return picks, materials


class WebRows(TestCase):
    def setUp(self):
        self.reader = reads.EditorialReads()
        self.reader.setUp()

    def completed(self, *targets, **changes):
        batch = self.reader.batch(*targets, **changes)
        batch.advance(batch.take(ax=False), observe=reads.receipt)
        return batch

    def test_exact_work_and_individual_reviews_even_with_missing_or_changed_originals(self):
        batch, _ = web._read()
        for case in ("shared", "missing", "changed", "both"):
            raw = web.ORIGINALS.copy()
            if case in ("missing", "both"):
                del raw[web.FIRST, "y"]
            if case in ("changed", "both"):
                raw[web.FIRST, "x"] += b" "
            opts = dict(as_of=web.START, originals=raw)
            full = batch.editorial_work(web._sheet(False), approved=web._sheet(False), **opts)
            picks, materials = web_plan()
            short = batch.editorial_from_rows(picks, materials=materials, approved=web._sheet(False), **opts)
            picks.clear()
            materials.clear()
            self.assertEqual(short.summary(), full.summary())
            self.assertEqual(short.tasks, full.tasks)
            expected = {}
            if case in ("missing", "both"):
                expected["NO_ORIGINAL"] = 5
            if case in ("changed", "both"):
                expected["ORIGINAL_MISMATCH"] = 13
            self.assertEqual(short.summary()["held_fields"], sum(expected.values()))

            def review(work):
                answers, checks = web._answers(work.tasks, "shared")
                return work.review(answers, approvals=checks, originals=web.ORIGINALS, as_of=web.END)

            original, routed = review(full), review(short)
            for i in range(len(web.SHEET)):
                self.assertEqual(routed.for_request(i), original.for_request(i))
            self.assertEqual(routed.summary()["gaps"], expected)
            self.assertEqual(routed.for_request(1)["status"], "checked_fields")
            if case == "shared":
                self.assertEqual(routed.for_request(3)["status"], "pending_time")
                self.assertEqual(routed.summary()["checked_fields"], 21)

    def test_only_exact_material_keys_and_independent_same_order_permissions(self):
        batch, _ = web._read()
        picks, materials = web_plan()
        approved = web._sheet(False)
        opts = dict(picks=picks, materials=materials, approved=approved,
                    originals=web.ORIGINALS, as_of=web.START)
        for invalid in (dict(picks=picks[::-1]), dict(approved=approved[::-1]),
                        dict(approved=approved[:-1]), dict(approved=None), dict(materials=[]),
                        dict(materials=materials[1:]), dict(materials=materials + [replace(materials[0])]),
                        dict(materials=materials + [replace(materials[0], article_ref="extra")]),
                        dict(materials=iter(materials)), dict(picks=iter(picks)),
                        dict(picks=picks + picks[:1], approved=approved + approved[:1])):
            with self.assertRaises(ValueError):
                batch.editorial_from_rows(**(opts | invalid))
        for delta in (dict(row=0), dict(row=1), dict(record_ref=web.OTHER), dict(article_ref="y"),
                      dict(method_ref="other"), dict(permission_ref="other"), dict(fields=(web.T,))):
            changed = [replace(picks[0], **delta), *picks[1:]]
            with self.assertRaises(ValueError):
                batch.editorial_from_rows(**(opts | dict(picks=changed)))

    def test_receipt_and_source_must_still_match_even_if_approved_together(self):
        batch = self.completed()
        for change in (dict(batch_ref="other"), dict(leader="other"), dict(attempt=2),
                       dict(state_ref="other"), dict(publisher="other"), dict(channel="other"),
                       dict(target_ref="other"), dict(version_ref=None), dict(version_ref="other")):
            material = replace(SOURCE, **change)
            with self.assertRaises(ValueError):
                single(batch, materials=(material,), approved=[replace(REQ, source=replace(material))])
        for index in (False, 0.0, -1, 1):
            with self.assertRaises(ValueError):
                single(batch, (replace(PICK, row=index),))
        for bad in (dict(as_of=T[4]), dict(as_of=T[1]), dict(approved=[replace(REQ, target=reads.SECOND)]),
                    dict(materials=[replace(SOURCE, level="headline")])):
            with self.assertRaises(ValueError):
                single(batch, **bad)

    def test_translation_exemption_and_late_seen_version_cannot_be_inferred(self):
        target = replace(reads.WEB, version_ref=None)
        batch = self.completed(target)
        exempt = replace(REQ, target=target, fields=FIELDS[1:], title_exemption_ref="review")
        args = dict(approved=(exempt,))
        row = replace(PICK, fields=FIELDS[1:], title_exemption_ref="review")
        self.assertEqual([t.field for t in single(batch, [row], **args).tasks], list(FIELDS[1:]))
        for change in (dict(title_exemption_ref=None), dict(title_exemption_ref="other"), dict(fields=FIELDS)):
            with self.assertRaises(ValueError):
                single(batch, [replace(row, **change)], **args)
        unknown = replace(SOURCE, version_ref=None)
        with self.assertRaises(ValueError):
            single(batch, [row], materials=[unknown], approved=[replace(exempt, source=unknown)])

    def test_unfinished_retry_reentry_and_bad_clock_cannot_issue_work(self):
        batch = self.reader.batch()
        with self.assertRaisesRegex(ValueError, "EDITORIAL_PENDING"):
            single(batch)
        step = batch.take(ax=False)
        with self.assertRaisesRegex(ValueError, "EDITORIAL_PENDING"):
            single(batch)
        batch.fail(step, "TRANSIENT")
        with self.assertRaisesRegex(ValueError, "EDITORIAL_PENDING"):
            single(batch)

        def read():
            with self.assertRaisesRegex(ValueError, "OBSERVATION_IN_PROGRESS"):
                single(batch)
            return reads.receipt()

        batch.advance(batch.take(ax=False), observe=read)
        with self.assertRaises(ValueError):
            single(batch)
        retry = replace(SOURCE, attempt=2)
        correct = dict(materials=[retry], approved=[replace(REQ, source=replace(retry))])
        self.assertEqual(len(single(batch, **correct).tasks), 3)
        self.reader.now = 9
        with self.assertRaisesRegex(ValueError, "INVALID_CLOCK"):
            single(batch, **correct)


def article(i, record):
    row = pub.ITEMS[i]
    return replace(SOURCE, publisher=row.publisher, channel=row.channel, leader=row.origin,
                   record_ref=record, target_ref=row.target_ref, title=row.title)


class PublisherRows(TestCase):
    def mixed(self, **changes):
        controls = accounting.Accounting()
        controls.setUp()
        book = controls.mixed(**changes)
        self.assertFalse(hasattr(book, "editorial_from_rows"))
        report, result = book.finish()
        self.assertEqual(report["status"], "complete")
        return result

    def test_sheet_order_and_global_rows_not_request_positions_or_aliases(self):
        result = self.mixed()
        a, b = article(0, "private-0"), article(2, "record-2")
        picks = (replace(PICK, row=2, record_ref=b.record_ref), replace(PICK, record_ref=a.record_ref))
        approvals = [pub.material(2), replace(pub.material(0), source=replace(a))]
        opts = dict(approved=approvals, originals={a.key: RAW, b.key: RAW}, as_of=T[3])
        full = result.editorial_work(list(map(replace, approvals)), **opts)
        work = result.editorial_from_rows(picks, materials=(a, b), **opts)
        self.assertEqual(work.tasks, full.tasks)
        self.assertEqual(len(work.tasks), 6)
        for wrong in ((replace(picks[0], row=4), picks[1]), (picks[0], replace(picks[1], row=1)),
                      (picks[1], picks[0])):
            with self.assertRaises(ValueError):
                result.editorial_from_rows(wrong, materials=(a, b), **opts)

    def test_no_binding_or_late_conflict_cannot_be_repaired_via_public_copies(self):
        for late in (False, True):
            result = self.mixed(bind=late, late=late)
            first = article(0, "private-0")
            physical = replace(PICK, record_ref=first.record_ref)
            result.accounting()["requests"][0]["waiting"] = (dict(row=0, cards=(1, 2)),)
            vars(result.checkpoint()[0][0]).update(state="awaiting_registration", record_ref=first.record_ref)
            with self.assertRaises(ValueError):
                single(result, [physical], materials=[first], originals={first.key: RAW},
                       approved=[replace(pub.material(0), source=replace(first))])
            last = article(2, "record-2")
            valid = single(result, [replace(PICK, row=2, record_ref=last.record_ref)], materials=[last],
                           originals={last.key: RAW}, approved=[pub.material(2)])
            self.assertEqual(len(valid.tasks), 3)

    def test_timeout_before_selection_or_after_receipt_cannot_lend_a_row_to_the_next_source(self):
        for read in (False, True):
            helper = pub.Publishers()
            helper.setUp()
            book = helper.runbook()
            helper.start(book, 0)
            if read:
                helper.select(book, 0)
                helper.inspect(book, 0)
                helper.read(book, 0)
            helper.now = 310
            if not read:
                self.assertEqual(helper.select(book, 0)["status"], "SOURCE_TIMEOUT")
            self.assertEqual(book.finish_source()["status"], "SOURCE_TIMEOUT")
            helper.complete(book, 1)
            report, result = book.finish()
            self.assertEqual(report["status"], "complete")

            def route(i, position):
                source = article(i, f"record-{i}")
                return single(result, [replace(PICK, row=position, record_ref=source.record_ref)],
                              materials=[source], approved=[replace(pub.material(i), position=position)],
                              originals={source.key: RAW})

            position = 1 if read else 0
            self.assertEqual(len(route(1, position).tasks), 3)
            with self.assertRaises(ValueError):
                route(0, 0)
            with self.assertRaises(ValueError):
                route(1, 1 - position)
