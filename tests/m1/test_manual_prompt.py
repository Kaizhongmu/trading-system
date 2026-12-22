"""Anonymous work-order hints. Only the regular operator calls can change progress."""
from dataclasses import replace
from unittest import TestCase

from trading_system.screen_plan import ScreenRequest

if __package__:
    from . import test_publisher_review as pub
else:
    import test_publisher_review as pub


class ManualHints(TestCase):
    def setUp(self):
        self.h = pub.Publishers()
        self.h.setUp()

    def expect(self, book, action, source, **fields):
        expected = dict(action=action, source=source, authorized=False,
                        coverage_verified=False, delivered=False, **fields)
        before = book.progress(), len(self.h.samples), len(self.h.calls)
        first = book.prompt()
        self.assertEqual(first, expected)
        first.clear()
        self.assertEqual(book.prompt(), expected)
        self.assertEqual((book.progress(), len(self.h.samples), len(self.h.calls)), before)

    def test_global_shared_and_physical_screens_reentry_and_no_verified_selection(self):
        a, b = pub.sheet(("p0", "p1"))
        rows = (a, replace(a, plan=replace(a.plan, origin="alias")),
                ScreenRequest(replace(a.plan, origin="next"), "batch", "scroll", after="alias"),
                ScreenRequest(replace(a.plan, origin="again"), "batch", "rescan"), b)
        book = self.h.runbook(rows=rows, approved=[replace(r, plan=replace(r.plan)) for r in rows])
        self.expect(book, "begin", 0, screens=(0, 1, 2))
        book.begin((0, 1, 2))
        for i, kind, positions in ((0, "search", (0, 1)), (1, "scroll", (2,)), (2, "rescan", (3,))):
            self.expect(book, "scan", 0, screen=i, kind=kind, requests=positions)

            def observe():
                with self.assertRaisesRegex(ValueError, "PUBLISHER_BUSY"):
                    book.prompt()
                return pub.screen(0, ref=f"s{i}")

            view = pub.screen(0, ref="s0")[0] if i == 1 else pub.focus(0)
            self.assertEqual(book.scan(i, search_view=view, observe=observe), "scanned")
        self.expect(book, "sequence", 0)
        result = book.sequence(verified=frozenset(), select=lambda g: self.fail(),
                               approve=lambda g: self.fail())
        self.assertEqual(result["status"], "NO_VERIFIED_GROUP")
        self.expect(book, "finish_source", 0)
        book.finish_source()
        self.expect(book, "begin", 1, screens=(3,))
        book.begin((3,))
        self.expect(book, "scan", 1, screen=3, kind="search", requests=(4,))
        book.cancel()
        self.expect(book, "finish", None, halted=True)
        self.assertIsNone(book.finish()[1])

    def test_active_step_and_retry_are_not_inferred_from_attempt_counts(self):
        book = self.h.runbook(("p0",))
        self.h.start(book, 0)
        self.h.select(book, 0)
        self.expect(book, "inspect", 0, positions=(0,))
        self.h.inspect(book, 0)
        self.expect(book, "take", 0)
        step = book.take(ax=True)
        self.assertIsNone(book.take(ax=True))
        with self.assertRaisesRegex(ValueError, "SEQUENCE_UNFINISHED"):
            book.finish_source()
        with self.assertRaisesRegex(ValueError, "PUBLISHER_UNFINISHED"):
            book.finish()
        # A caller's edited handle cannot change the original ticket or confer permission.
        vars(step)["stage"] = "changed"
        self.expect(book, "ticket", 0, positions=(0,), stage="recheck", attempt=1)
        with self.assertRaisesRegex(ValueError, "INVALID_STEP"):
            book.ready(step)
        vars(step)["stage"] = "recheck"
        self.assertTrue(book.ready(step))
        book.fail(step, "LOADING", observe=lambda: pub.screen(0)[0])
        self.expect(book, "take", 0)
        retry = book.take(ax=True)
        for stage, observe in (("query", lambda: pub.focus(0)), ("card", lambda: pub.screen(0)),
                               ("open", lambda: pub.evidence(pub.ITEMS[0], "private-receipt"))):
            self.expect(book, "ticket", 0, positions=(0,), stage=stage, attempt=2)
            self.assertTrue(book.ready(retry))
            retry = book.advance(retry, observe=observe)
        self.assertIsNone(retry)
        self.expect(book, "finish_source", 0)
        self.assertEqual(book.finish_source()["status"], "complete")
        self.expect(book, "finish", None)
        self.assertEqual(book.finish()[1].checkpoint()[0][0].record_ref, "private-receipt")
        with self.assertRaisesRegex(ValueError, "PUBLISHER_CLOSED"):
            book.prompt()

    def test_empty_binding_advances_only_to_next_approved_scope(self):
        a, b = pub.sheet(("p0", "p0"))
        rows = (a, replace(b, plan=replace(b.plan, query="other")))
        book = self.h.runbook(rows=rows, approved=[replace(r, plan=replace(r.plan)) for r in rows])
        book.begin((0, 1))
        targets = (pub.ITEMS[0], replace(pub.ITEMS[1], publisher="p0", query="other"))
        proof = frozenset((t.publisher, t.title, t.target_ref, t.version_ref) for t in targets)

        def surface(i, ref):
            view = replace(pub.screen(0, ref=ref)[0], query=targets[i].query)
            return view, [pub.item(i, publisher="p0")]

        for i, t in enumerate(targets):
            book.scan(i, search_view=replace(pub.focus(0), query=t.query),
                      observe=lambda: surface(i, f"old-{i}"))
        choices = [pub.task(t, screen_ref=None) for t in targets]
        info = book.sequence(verified=proof, select=lambda g: list(zip(g, choices)),
                             approve=lambda g: [(k, replace(t)) for k, t in zip(g, choices)])
        self.assertEqual(info["scopes"], ((0,), (1,)))
        for i, t in enumerate(targets):
            self.expect(book, "inspect", 0, positions=(i,))
            entry = book.inspect((i,), search=lambda: replace(pub.focus(0), query=t.query),
                                 observe=lambda: surface(i, t.screen_ref), bindings=lambda ids: [])
            self.assertEqual(entry["bound"], 0)
            self.assertIsNone(book.take(ax=True))
        self.expect(book, "finish_source", 0)
        book.finish_source()
        self.assertEqual(book.finish()[1].checkpoint()[1]["read_groups"], 0)

    def test_timeout_only_after_the_original_operator_checks_its_clock(self):
        for phase in ("approval", "queue", "live"):
            with self.subTest(phase=phase):
                self.h.now = 10
                book = self.h.runbook()
                self.h.start(book, 0)
                if phase != "approval":
                    self.h.select(book, 0)
                    self.h.inspect(book, 0)
                if phase == "live":
                    ticket = book.take(ax=True)
                self.h.now = 310
                if phase == "approval":
                    self.expect(book, "sequence", 0)
                    self.assertEqual(self.h.select(book, 0)["status"], "SOURCE_TIMEOUT")
                elif phase == "queue":
                    self.expect(book, "take", 0)
                    self.assertIsNone(book.take(ax=True))
                else:
                    self.expect(book, "ticket", 0, positions=(0,), stage="recheck", attempt=1)
                    self.assertFalse(book.ready(ticket))
                    self.expect(book, "finish", None, halted=True)
                    self.assertIsNone(book.finish()[1])
                    continue
                self.expect(book, "finish_source", 0)
                self.assertEqual(book.finish_source()["status"], "SOURCE_TIMEOUT")
                self.expect(book, "begin", 1, screens=(1,))
                self.h.complete(book, 1)
                self.expect(book, "finish", None)
                self.assertIsNotNone(book.finish()[1])

    def test_lost_final_surface_or_clock_never_offers_prior_receipts(self):
        for lost in ("clock", "surface"):
            book = self.h.runbook()
            self.h.complete(book, 0)
            self.expect(book, "begin", 1, screens=(1,))
            if lost == "clock":
                self.h.bad = len(self.h.samples) + 1
                self.assertEqual(book.begin((1,))["status"], "INVALID_CLOCK")
            else:
                holds = self.h.headers(1)
                self.h.held_source(book, 1, holds)
                self.expect(book, "inspect", 1, positions=(0,))
                holds[1] = replace(holds[1], continuous=False)
                self.assertTrue(self.h.held_inspect(book, 1, holds)["foreground_halted"])
            self.expect(book, "finish", None, halted=True)
            self.assertIsNone(book.finish()[1])
