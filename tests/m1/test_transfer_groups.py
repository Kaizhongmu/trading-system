"""Compare the locked transfer with an exhaustive scan of anonymous card identities."""
from dataclasses import replace
import json
import unittest

from trading_system.card_index import _CardIndex
from trading_system.headlines import HeadlineReview

if __package__:
    from .headline_probe import B, _reference, _screens
    from .test_headline_handoff import INTENT, FRESH, authorize
    from .test_headlines import CARD, FIRST, NEXT, PROOF, SEARCH, SECOND, VIEW
else:
    from headline_probe import B, _reference, _screens
    from test_headline_handoff import INTENT, FRESH, authorize
    from test_headlines import CARD, FIRST, NEXT, PROOF, SEARCH, SECOND, VIEW


def index_of(screens):
    index = _CardIndex()
    for i, (publisher, query, state, cards) in enumerate(screens):
        for j, (source, title, ref, version) in enumerate(cards):
            index.add(i, j, (publisher, query, state),
                      dict(publisher=source, title=title, target_ref=ref, version_ref=version))
    return index


class TransferGroups(unittest.TestCase):
    def test_every_origin_and_binding_matches_exhaustive_comparison_in_both_orders(self):
        for screens in (_screens(), _screens()[::-1]):
            index = index_of(screens)
            rows = [row for screen in screens for row in screen[3]]
            proofs = frozenset(row for row in rows if row[3])
            for verified in (frozenset(), frozenset({B}), proofs):
                groups, conflicts = _reference(screens, verified)
                expected = {}
                for group in groups:
                    page, slot = group[0]
                    row = screens[page][3][slot]
                    if row in verified and all(r == row for r in rows if r[2] == row[2]):
                        expected[tuple(group)] = row + screens[page][1:3]
                options = dict(verified=verified, check_time=lambda: None)
                report, allowed = index.finish_transfer(**options)
                self.assertEqual(report, dict(groups=groups, conflicts=conflicts))
                self.assertEqual(report, index.finish(**options))
                self.assertEqual(list(allowed.items()), list(expected.items()))
                self.assertEqual(index.eligible(groups=groups, **options), expected)

    def test_unauthorized_publisher_can_exclude_a_resource_but_not_supply_a_position(self):
        other = ("p", "h", "other", "v")
        for revision in (None, "u", "v"):
            outside = ("x", "h", "b", revision)
            index = index_of((("p", "q", "s", (B, other, B)),
                              ("p", "q", "s", (other, outside))))
            options = dict(verified=frozenset({B, other}), check_time=lambda: None)
            report, allowed = index.finish_transfer(**options)
            self.assertEqual(allowed, {((0, 1), (1, 0)): other + ("q", "s")})
            self.assertNotIn((1, 1), report["conflicts"])
            self.assertFalse(any((1, 1) in group for group in report["groups"]))
            for partial in ([(0, 1)], [(1, 0), (0, 1)], [(0, 1), (1, 1)]):
                self.assertFalse(index.eligible(groups=[partial], **options))

    def test_locked_transfer_visits_positions_once_and_freezes_before_selection(self):
        packet = HeadlineReview((FIRST, SECOND), approved=(FIRST, SECOND), source_started={"p": 0},
                                batch_started=0, batch_seconds=3600, source_seconds=300,
                                retries=1, clock=lambda: 1)
        packet.scan(0, search_view=SEARCH, observe=lambda: (VIEW, (CARD, CARD)))
        packet.scan(1, search_view=replace(VIEW), observe=lambda: (NEXT, (CARD,)))
        visits, selected = [], []

        class CountPositions(list):
            def __iter__(self):
                for item in super().__iter__():
                    visits.append(item[0])
                    yield item

        packet._index._positions = CountPositions(packet._index._positions)

        def select(groups):
            selected.extend(g.positions for g in groups)
            return [(groups[0], INTENT)]

        report, batch = packet.handoff(
            verified=PROOF, select=select, approve=authorize, search=lambda: replace(SEARCH),
            observe=lambda: (FRESH, (CARD,)), bindings=lambda p: [replace(INTENT, screen_ref="fresh")])
        self.assertEqual(report["status"], "prepared")
        self.assertIsNotNone(batch)
        self.assertEqual(visits, [(0, 0), (0, 1), (1, 0)])
        self.assertEqual(selected, [tuple(visits)])
        report["groups"][0].clear()
        self.assertEqual(report["selected_groups"], selected)
        self.assertNotIn(CARD["title"], json.dumps(report))
        self.assertIsNone(packet._index)
        with self.assertRaisesRegex(ValueError, "HEADLINE_INACTIVE"):
            packet.finish()

    def test_deadline_at_any_check_cannot_release_partial_positions_or_bindings(self):
        index = index_of((("p", "q", "s", (B,) * 32),))
        proofs = frozenset({B})
        checks = []
        index.finish_transfer(verified=proofs, check_time=lambda: checks.append(1))
        self.assertGreater(len(checks), 32)
        for boundary in range(1, len(checks) + 1):
            calls = []

            def expire():
                calls.append(1)
                if len(calls) == boundary:
                    raise TimeoutError

            with self.assertRaises(TimeoutError):
                index.finish_transfer(verified=proofs, check_time=expire)
