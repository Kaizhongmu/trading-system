"""One verified observation per action, using only anonymous in-memory views."""
from dataclasses import replace
from unittest import TestCase

from trading_system.headlines import HeadlineReview
from trading_system.search_batch import Receipt, SearchBatch
from trading_system.triage import Target

if __package__:
    from .test_headline_handoff import INTENT, FRESH, choose, authorize
    from .test_headlines import FIRST, SEARCH, VIEW, CARD, PROOF
    from .test_query_reuse import request, results, visible
    from .test_search_batch import evidence, task
else:
    from test_headline_handoff import INTENT, FRESH, choose, authorize
    from test_headlines import FIRST, SEARCH, VIEW, CARD, PROOF
    from test_query_reuse import request, results, visible
    from test_search_batch import evidence, task


class ReplayedViews(TestCase):
    def setUp(self):
        self.now = 20
        self.options = dict(source_started={"p": 10}, batch_started=0, source_seconds=300,
                            batch_seconds=3600, retries=1, clock=lambda: self.now)
        self.screen = results()
        self.cards = (visible("a"), visible("b"))
        self.article = evidence(request("a"), "one")

    def batch(self, *, discover=False, reuse=True, other_state=False):
        self.now = 20
        a, b = (task(request(k)) for k in "ab")
        if other_state:
            b = replace(a, origin="b", state_ref="s2")
        targets = [a, b, Target("web", "z", "web", "s", "w")]
        options = dict(self.options, approved=targets, source_started={"p": 10, "z": 20},
                       ax_window_ref="w", ax_tab_ref="tab")
        if discover:
            return SearchBatch.from_discovery(
                targets, origins=("a", "b"), search_view=SEARCH, reuse_first=reuse,
                observe=lambda: (self.screen, self.cards), **options)
        return SearchBatch.from_sheet(targets, **options)

    def exercise(self, batch, step, old, replay, *, loading=False, cutoff=None):
        visits = []
        view = old if replay else replace(old)
        position, = step.positions
        cards = (CARD,) if old is FRESH else self.cards

        def stream():
            for row in cards:
                visits.append(1)
                yield row

        def observe():
            if cutoff is not None:
                self.now = cutoff
            if loading or step.stage == "query":
                return view
            if step.stage == "open":
                return replace(self.article, record_ref="two", view=view,
                               state_ref="s2" if position else "s")
            return view, stream()

        if loading:
            following = batch.fail(step, "LOADING", observe=observe)
        else:
            following = batch.advance(step, observe=observe)
        rows, _ = batch.checkpoint()
        row = rows[position]
        if position == 1:
            self.assertEqual(rows[0].record_ref, "one")
        if replay:
            reason = {None: "AX_MISMATCH", 310: "SOURCE_TIMEOUT", 3600: "BATCH_TIMEOUT"}[cutoff]
            self.assertEqual(visits, [])
            self.assertIsNone(following)
            self.assertEqual((row.state, row.reason, row.record_ref), ("gap", reason, None))
            self.assertIsNone(batch.take(ax=True))
            if len(rows) == 3:
                if position == 0:
                    self.assertEqual((rows[1].reason, rows[1].attempt), ("AX_HALTED", 0))
                if cutoff != 3600:
                    web = batch.take(ax=False)
                    self.assertEqual(web.positions, (2,))
                    batch.advance(web, observe=lambda: Receipt("web", "w", "s", None))
                    self.assertEqual(batch.checkpoint()[0][2].record_ref, "web")
        elif loading:
            self.assertEqual((row.state, row.reason), ("retry", "LOADING"))
            retry = batch.take(ax=True)
            self.assertEqual((retry.stage, retry.attempt), ("query", 2))
        elif step.stage == "open":
            self.assertEqual((row.state, row.record_ref), ("awaiting_registration", "two"))
        elif step.stage == "query":
            self.assertEqual(following.stage, "card")
        else:
            self.assertEqual((following.stage, len(visits)), ("open", len(cards)))

    def test_loading_observation_is_spent_even_if_the_same_stage_retries(self):
        for stage, old in (("query", SEARCH), ("card", self.screen), ("open", self.article.view)):
            for replay in (True, False):
                with self.subTest(stage=stage, replay=replay):
                    batch = self.batch()

                    def reach():
                        step = batch.take(ax=True)
                        if stage != "query":
                            step = batch.advance(step, observe=lambda: replace(SEARCH))
                        if stage == "open":
                            step = batch.advance(step, observe=lambda: (replace(self.screen), self.cards))
                        self.assertEqual(step.stage, stage)
                        return step

                    batch.fail(reach(), "LOADING", observe=lambda: old)
                    retry = reach()
                    self.assertEqual(retry.attempt, 2)
                    self.exercise(batch, retry, old, replay)

    def test_success_spends_result_and_detail_even_with_a_new_receipt_number(self):
        for stage in ("recheck", "fail", "open"):
            for replay in (True, False):
                with self.subTest(stage=stage, replay=replay):
                    batch = self.batch(other_state=stage == "open")
                    card = batch.advance(batch.take(ax=True), observe=lambda: replace(SEARCH))
                    opened = batch.advance(card, observe=lambda: (self.screen, self.cards))
                    batch.advance(opened, observe=lambda: self.article)
                    step = batch.take(ax=True)
                    if stage == "open":
                        card = batch.advance(step, observe=lambda: replace(SEARCH))
                        step = batch.advance(card, observe=lambda: (replace(self.screen), self.cards))
                        self.exercise(batch, step, self.article.view, replay)
                    else:
                        self.assertEqual(step.stage, "recheck")
                        self.exercise(batch, step, self.screen, replay, loading=stage == "fail")

    def test_discovery_observations_are_spent_even_on_failure_or_at_cutoff(self):
        for stage in ("query", "recheck", "fail"):
            for replay, cutoff in ((False, None), (True, None), (True, 310), (True, 3600)):
                with self.subTest(stage=stage, replay=replay, cutoff=cutoff):
                    batch = self.batch(discover=True, reuse=stage != "query")
                    old = SEARCH if stage == "query" else self.screen
                    self.exercise(batch, batch.take(ax=True), old, replay,
                                  loading=stage == "fail", cutoff=cutoff)

    def test_handoff_carries_both_search_fields_and_the_new_results_surface(self):
        focus = replace(SEARCH)
        for old in (SEARCH, focus, FRESH):
            for replay in (True, False):
                with self.subTest(original=old is SEARCH, surface=old.surface, replay=replay):
                    packet = HeadlineReview((FIRST,), approved=(FIRST,), **self.options)
                    packet.scan(0, search_view=SEARCH, observe=lambda: (VIEW, (CARD,)))
                    report, batch = packet.handoff(
                        verified=PROOF, select=choose, approve=authorize, search=lambda: focus,
                        observe=lambda: (FRESH, (CARD,)), reuse_first=old is FRESH,
                        bindings=lambda positions: [replace(INTENT, screen_ref="fresh")])
                    self.assertEqual(report["status"], "prepared")
                    self.exercise(batch, batch.take(ax=True), old, replay)
