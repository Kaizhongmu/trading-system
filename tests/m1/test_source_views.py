"""Local publisher boundaries. Only anonymous positions and in-memory callbacks."""
from copy import copy
from dataclasses import replace
import pickle
from unittest import TestCase

from trading_system.ax_fields import CardTable
from trading_system.headlines import HeadlineReview
from trading_system.screen_plan import ScreenRequest
from trading_system.source_views import _SourceViews

if __package__:
    from .test_ax_cards import A, B, PIN, OPTIONS, URL, inputs
    from .test_headlines import CARD, FIRST, SEARCH, VIEW
    from .test_headline_handoff import INTENT
    from .test_query_reuse import request
    from .test_search_batch import evidence
else:
    from test_ax_cards import A, B, PIN, OPTIONS, URL, inputs
    from test_headlines import CARD, FIRST, SEARCH, VIEW
    from test_headline_handoff import INTENT
    from test_query_reuse import request
    from test_search_batch import evidence


OTHER = dict(CARD, publisher="z", target_ref="t")


class SourceViews(TestCase):
    def setUp(self):
        self.ledger = _SourceViews()
        self.now = 10

    def packet(self, i, *, shared=False):
        plan = replace(FIRST, publisher=("p", "z")[i], origin=f"a{i}")
        rows = [ScreenRequest(plan, "batch", "search", shared_ref=f"id{i}")]
        if shared:
            rows.append(replace(rows[0], plan=replace(plan, origin=f"b{i}")))
            rows.append(ScreenRequest(replace(plan, origin=f"c{i}"), "batch", "rescan"))
        packet = HeadlineReview.from_requests(
            rows, approved=[replace(r, plan=replace(r.plan)) for r in rows],
            batch_ref="batch", draft=True, untouched=True, no_retries=True,
            batch_started=0, source_seconds=300, source_started={plan.publisher: self.now},
            batch_seconds=3600, retries=1, clock=lambda: self.now)
        packet._guard.views = self.ledger.begin(i)
        return packet

    def scan(self, packet, pub, cards, i=0):
        view = replace(VIEW, publisher=pub, screen_ref=f"old-{pub}-{i}")
        self.assertEqual(packet.scan(i, search_view=replace(SEARCH, publisher=pub),
                                     observe=lambda: (view, cards)), "scanned")

    def transfer(self, packet, row, *, late=(), disputed=False):
        pub, ref = row["publisher"], row["target_ref"]
        want = replace(INTENT, publisher=pub, origin=pub, target_ref=ref)
        proof = frozenset({(pub, want.title, ref, "v")})
        report, series = packet.sequence(verified=proof, select=lambda g: [(g[0], want)],
                                         approve=lambda g: [(g[0], replace(want))])
        self.assertEqual(report["status"], "sequenced")
        screen = f"new-{pub}"
        view = replace(VIEW, publisher=pub, screen_ref=screen)
        calls = []

        def bind(positions):
            calls.append(positions)
            return [replace(want, screen_ref=screen)]

        info = series.inspect((0,), search=lambda: replace(SEARCH, publisher=pub),
                              observe=lambda: (view, [row]), bindings=bind, reuse_first=True)
        self.assertEqual(info["status"], "inspected")
        step = series.take(ax=True)
        if disputed:
            self.assertEqual(calls, [])
            self.assertIsNone(step)
        else:
            self.assertEqual(calls, [(0,)])
            opened = series.advance(step, observe=lambda: (replace(view), [row, *late]))
            item = request(pub, publisher=pub, target_ref=ref, title=want.title,
                           version_ref="v", screen_ref=screen)
            series.advance(opened, observe=lambda: evidence(item, "read-" + pub))
        status, batch = series.finish()
        self.assertEqual(status["status"], "complete")
        return batch

    def test_unselected_tail_prevents_later_binding_and_withdraws_every_local_occurrence(self):
        first = self.packet(0, shared=True)
        early = dict(OTHER, publisher="p", version_ref=None)
        self.scan(first, "p", [CARD, early, early])
        self.scan(first, "p", [early, CARD], i=1)
        batch = self.transfer(first, CARD)
        self.assertEqual(self.ledger.withdrawn(0), ())
        second = self.packet(1)
        self.scan(second, "z", [CARD, OTHER, OTHER])
        blocked = self.transfer(second, OTHER, disputed=True)
        self.assertEqual(blocked.checkpoint()[0][0].reason, "DOCUMENT_CONFLICT")
        self.assertEqual(batch.checkpoint()[0][0].record_ref, "read-p")
        self.assertEqual(self.ledger.withdrawn(0), ((0, 1), (0, 2), (1, 0)))
        self.assertEqual(self.ledger.withdrawn(1), ((0, 1), (0, 2)))
        for i, packet in enumerate((first, second)):
            packet._routes.dispute(self.ledger.withdrawn(i))
        self.assertEqual(first.positions_for(0), first.positions_for(1))
        self.assertEqual(first.positions_for(1)["conflicts"], (1, 2))
        self.assertEqual(first.positions_for(2)["groups"], ((1,),))
        self.assertEqual(second.positions_for(0)["conflicts"], (1, 2))
        self.assertEqual(second.positions_for(0)["groups"], ())

    def test_out_of_scope_lead_with_unknown_version_precedes_future_local_selection(self):
        first = self.packet(0)
        self.scan(first, "p", [CARD, dict(OTHER, version_ref=None)])
        first.finish()
        second = self.packet(1)
        self.scan(second, "z", [OTHER])
        self.transfer(second, OTHER, disputed=True)
        self.assertEqual(self.ledger.withdrawn(0), ())
        self.assertEqual(self.ledger.withdrawn(1), ((0, 0),))

    def test_last_recheck_can_quarantine_earlier_receipt_without_new_unrelated_positions(self):
        for change in (dict(title="x"), dict(version_ref=None),
                       dict(version_ref="next"), dict(publisher="other")):
            with self.subTest(change=change):
                self.ledger = _SourceViews()
                first = self.packet(0)
                self.scan(first, "p", [CARD])
                batch = self.transfer(first, CARD)
                second = self.packet(1)
                self.scan(second, "z", [OTHER, CARD])
                following = self.transfer(second, OTHER, late=(dict(CARD, **change),))
                self.assertEqual(following.checkpoint()[0][0].record_ref, "read-z")
                row, = batch.checkpoint()[0]
                self.assertEqual((row.reason, row.record_ref), ("DOCUMENT_CONFLICT", None))
                self.assertEqual(self.ledger.withdrawn(0), ((0, 0),))
                self.assertEqual(self.ledger.withdrawn(1), ())

    def test_reused_capture_and_reassigned_exact_labels_or_links_remain_blocked(self):
        for code, change in (("AX_CAPTURE_USED", {}), ("AX_MAPPING", dict(links=((URL, "new"),))),
                             ("AX_MAPPING", dict(publishers=(("P", "z"),)))):
            with self.subTest(change=change):
                self.ledger = _SourceViews()
                first = self.packet(0)
                self.assertEqual(first.scan(0, search_view=SEARCH, observe=lambda: (VIEW, inputs())),
                                 "scanned")
                first.finish()
                second = self.packet(1)
                pin = PIN._replace(publisher="z", screen_ref="next",
                                   capture_ref="other" if change else PIN.capture_ref)
                view = replace(VIEW, publisher="z", screen_ref="next")
                seen = []

                def nodes():
                    for node in (A, B):
                        seen.append(node.element_ref)
                        yield node

                cards = inputs(view, rows=nodes(), pin=pin, table=CardTable(**(OPTIONS | change)))
                outcome = second.scan(0, search_view=replace(SEARCH, publisher="z"),
                                      observe=lambda: (view, cards))
                self.assertEqual((outcome, cards.summary()["reason"]), ("AX_MISMATCH", code))
                self.assertEqual(seen, ["x"] if change else [])

    def test_timeout_does_not_erase_prior_full_identity_observation(self):
        first = self.packet(0)
        self.scan(first, "p", [CARD])
        batch = self.transfer(first, CARD)
        second = self.packet(1)

        def rows():
            yield dict(CARD, title="changed")
            self.now += 300
            yield OTHER

        status = second.scan(0, search_view=replace(SEARCH, publisher="z"),
                             observe=lambda: (replace(VIEW, publisher="z"), rows()))
        self.assertEqual(status, "SOURCE_TIMEOUT")
        # An earlier, fully checked conflict remains recorded. The extra
        # unverified row returned at cutoff additionally stops this lane.
        self.assertTrue(second.finish()["foreground_halted"])
        self.assertEqual(batch.checkpoint()[0][0].reason, "DOCUMENT_CONFLICT")
        self.assertEqual(self.ledger.withdrawn(0), ((0, 0),))
        self.assertEqual(self.ledger.withdrawn(1), ())
        self.assertNotIn(CARD["title"], repr(self.ledger._seen))

    def test_shared_view_identity_and_strict_source_order(self):
        a = self.ledger.begin(0)
        self.assertTrue(a.claim(VIEW))
        for i in (True, 0, 2, -1):
            with self.assertRaises(ValueError):
                self.ledger.begin(i)
        b = self.ledger.begin(1)
        self.assertIsNot(a, b)
        self.assertFalse(b.claim(VIEW))
        self.assertTrue(b.claim(replace(VIEW)))
        for i in (False, -1, 2):
            with self.assertRaises(ValueError):
                self.ledger.withdrawn(i)
        for action in (copy, pickle.dumps):
            with self.assertRaises(TypeError):
                action(self.ledger)
