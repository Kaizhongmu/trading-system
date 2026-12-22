"""Non-uniform source blocks and a shared screen. No private inputs or application."""
from dataclasses import replace
import json
from unittest import TestCase

if __package__:
    from . import test_publisher_review as pub
else:
    import test_publisher_review as pub


def fields(row):
    return dict(publisher=row.publisher, title=row.title,
                target_ref=row.target_ref, version_ref=row.version_ref)


class Accounting(TestCase):
    def setUp(self):
        self.h = pub.Publishers()
        self.h.setUp()

    def mixed(self, *, bind=True, late=False):
        # Five applications, four physical screens, three publishers.
        first, second, third = pub.sheet(("p0", "p1", "p2"))
        rows = (first, replace(first, plan=replace(first.plan, origin="both")),
                pub.ScreenRequest(replace(first.plan, origin="scroll"), "batch", "scroll",
                                  after="both"), second, third)
        book = self.h.runbook(rows=rows, approved=[replace(r, plan=replace(r.plan)) for r in rows])
        book.begin((0, 1))
        a = pub.ITEMS[0]
        b, c = (pub.request(k, publisher="p0", screen_ref=a.screen_ref, version_ref="v")
                for k in ("b", "c"))
        original = ((b, a, a), (c, a))
        for i, cards in enumerate(original):
            before = pub.focus(0) if i == 0 else pub.screen(0, ref="earlier")[0]
            observed = pub.screen(0, ref=("earlier", "later")[i])[0]
            self.assertEqual(book.scan(i, search_view=before,
                                       observe=lambda: (observed, list(map(fields, cards)))), "scanned")
        proof = frozenset(tuple(fields(row).values()) for row in (a, b, c))

        def choose(gs):
            self.assertEqual(tuple(g.positions for g in gs),
                             (((0, 0),), ((0, 1), (0, 2), (1, 1)), ((1, 0),)))
            return [(gs[j], pub.task(row, screen_ref=None)) for j, row in ((1, a), (2, c))]

        answer = book.sequence(verified=proof, select=choose, approve=lambda g: choose(g))
        self.assertEqual(answer["scopes"], ((0, 1),))
        bound = (a, c) if bind else (c,)
        scan = book.inspect((0, 1), search=lambda: pub.focus(0),
                            observe=lambda: pub.screen(0, fields(c)),
                            bindings=lambda pos: list(map(pub.task, bound)), reuse_first=True)
        self.assertEqual(scan["bound"], len(bound))
        for r in bound:
            step = book.take(ax=True)
            self.assertEqual(step.positions, ((0,) if r is a else (1,)))
            self.assertTrue(book.ready(step))
            if step.stage == "query":
                step = book.advance(step, observe=lambda: pub.focus(0))
                self.assertTrue(book.ready(step))
            opened = book.advance(step, observe=lambda: pub.screen(0, fields(c)))
            self.assertTrue(book.ready(opened))
            self.assertIsNone(book.advance(opened, observe=lambda: pub.evidence(r, "private-" + r.origin)))
        self.assertEqual(book.finish_source()["status"], "complete")
        # The next source has no verified candidate. It owns no finding position.
        book.begin((2,))
        self.assertEqual(book.scan(2, search_view=pub.focus(1),
                                   observe=lambda: pub.screen(1, ref="unknown")), "scanned")
        self.assertEqual(book.sequence(verified=frozenset(), select=self.fail,
                                       approve=lambda _: self.fail())["status"], "NO_VERIFIED_GROUP")
        book.finish_source()
        book.begin((3,))
        tail = (pub.item(0, version_ref="late"),) if late else ()
        self.assertEqual(book.scan(3, search_view=pub.focus(2),
                                   observe=lambda: pub.screen(2, *tail, ref="last")), "scanned")
        self.h.select(book, 2)
        self.h.inspect(book, 2)
        self.h.read(book, 2)
        self.assertEqual(book.finish_source()["status"], "complete")
        self.assertFalse(hasattr(book, "accounting"))
        return book

    def test_selected_group_only_once_in_totals_and_projected_back_to_all_approved_screens(self):
        book = self.mixed()
        info, result = book.finish()
        self.assertEqual(info["status"], "complete")
        before = list(self.h.samples)
        report = result.accounting()
        self.assertEqual(report["status"], "reconciled")
        self.assertEqual((report["selected"], report["awaiting_registration"], report["withheld"],
                          report["read_groups"]), (3, 3, 0, 3))
        self.assertFalse(report["authorized"] or report["delivered"] or report["coverage_verified"])
        self.assertEqual(tuple(s["selected"] for s in report["sources"]), (2, 0, 1))
        rows = report["requests"]
        self.assertEqual(tuple(row["request"] for row in rows), tuple(range(5)))
        self.assertEqual(tuple(row["screen"] for row in rows), (0, 0, 1, 2, 3))
        self.assertEqual(tuple(row["selected"] for row in rows), (1, 1, 2, 0, 1))
        self.assertEqual(tuple(row["unselected"] for row in rows), (1, 1, 0, None, 0))
        self.assertEqual(rows[0]["waiting"], (dict(row=0, cards=(1, 2)),))
        self.assertEqual(rows[1]["waiting"], rows[0]["waiting"])
        self.assertEqual(rows[2]["waiting"], (dict(row=0, cards=(1,)), dict(row=1, cards=(0,))))
        self.assertEqual(rows[3]["source_status"], "NO_VERIFIED_GROUP")
        self.assertEqual(rows[4]["waiting"], (dict(row=2, cards=(0,)),))
        for marker in ("private-", "h0", "record-", "target_ref", "p0", "both", "earlier"):
            self.assertNotIn(marker, json.dumps(report))
        self.assertNotIn("waiting", book.positions_for(0))
        rows[0]["waiting"][0].clear()
        self.assertEqual(rows[1]["waiting"][0]["row"], 0)
        self.assertEqual(result.accounting()["requests"][0]["waiting"][0]["row"], 0)
        self.assertEqual(result.checkpoint()[1]["source_ranges"], ((0, 2), (2, 2), (2, 3)))
        self.assertEqual(before, self.h.samples)

    def test_missed_binding_or_late_version_never_transfers_a_withheld_position(self):
        for late in (False, True):
            book = self.mixed(bind=late, late=late)
            info, result = book.finish()
            self.assertEqual(info["status"], "complete")
            report = result.accounting()
            self.assertEqual((report["awaiting_registration"], report["withheld"],
                              report["read_groups"]), (2, 1, 2))
            rows = report["requests"]
            self.assertEqual([s["conflicts"] for s in rows],
                             [2, 2, 1, None, 0] if late else [0, 0, 0, None, 0])
            self.assertEqual([s["withheld"] for s in rows], [1, 1, 1, 0, 0])
            self.assertEqual([r["waiting"] for r in rows[:3]], [(), (), (dict(row=1, cards=(0,)),)])
            self.assertEqual(rows[4]["waiting"], (dict(row=2, cards=(0,)),))
            self.assertIsNone(result.checkpoint()[0][0].record_ref)
            self.assertEqual(len(self.h.work(result, pub.material(2)).tasks), 3)
            with self.assertRaisesRegex(ValueError, "EDITORIAL_RECEIPT"):
                self.h.work(result, replace(pub.material(2), position=0))

    def test_final_clock_or_misaligned_frozen_approval_cannot_expose_an_early_summary(self):
        for reason in ("time", "approval", "occurrence", "range"):
            with self.subTest(reason=reason):
                self.h.now = 10
                book = self.mixed()
                if reason == "time":
                    self.h.now = 3600
                elif reason == "approval":
                    first = book._blocks[0]
                    book._blocks[0] = (*first[:-1], first[-1][::-1])
                elif reason == "occurrence":
                    first = book._blocks[0]
                    (target, group), second = first[-1]
                    book._blocks[0] = (*first[:-1], ((target, group[:-1]), second))
                else:
                    book._sources = ((0, 1), (3,), (2,))
                info, result = book.finish()
                self.assertIsNone(result)
                self.assertEqual(info["status"], "BATCH_TIMEOUT" if reason == "time"
                                 else "PUBLISHER_REJECTED")
                self.assertNotIn("waiting", json.dumps(info))
                with self.assertRaises(ValueError):
                    book.positions_for(0)
