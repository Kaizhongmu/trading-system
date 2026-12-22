"""Anonymous position and permission checks for first-pass headline triage."""
import unittest

from trading_system.card_index import _CardIndex


SCOPE = ("p", "q", "s")
CARD = dict(publisher="p", title="t", target_ref="r")
PROOF = ("p", "t", "r", "v")


def build_index(*screens):
    index = _CardIndex()
    for i, (scope, cards) in enumerate(screens):
        for j, card in enumerate(cards):
            index.add(i, j, scope, card)
    return index


def index_screens(*screens, verified=()):
    index = build_index(*screens)
    return index.finish(verified=frozenset(verified), check_time=lambda: None)


class CardIndexTests(unittest.TestCase):
    def test_exact_identity_and_input_order_keep_every_occurrence(self):
        other = dict(CARD, target_ref="other")
        v1, v2 = (dict(CARD, version_ref=v) for v in ("v", "v2"))
        screen = (SCOPE, [other, v2, v1, other, CARD, v1, dict(CARD, version_ref=None)])
        result = index_screens(screen, (SCOPE, [v1, other, CARD, v2]), verified=[PROOF])
        self.assertEqual(result, dict(groups=[
            [(0, 0), (0, 3)], [(0, 1)], [(0, 2), (0, 5), (1, 0)], [(0, 4), (0, 6)],
            [(1, 1)], [(1, 2)], [(1, 3)]], conflicts=[]))

    def test_screen_sharing_requires_the_full_proof_and_authorized_scope(self):
        row = dict(CARD, version_ref="v")
        screen = (SCOPE, [row])
        for i in range(4):
            proof = PROOF[:i] + ("other",) + PROOF[i+1:]
            result = index_screens(screen, screen, verified=[proof])
            self.assertEqual(result["groups"], [[(0, 0)], [(1, 0)]])
        result = index_screens(screen, (("p", "Q", "s"), [row]), (("p", "q", "S"), [row]),
                               screen, verified=[PROOF])
        self.assertEqual(result["groups"], [[(0, 0), (3, 0)], [(1, 0)], [(2, 0)]])

    def test_late_conflicts_freeze_all_positions_in_original_order(self):
        row = dict(CARD, version_ref="v")
        newer = dict(row, version_ref="v2", title="other")
        result = index_screens((SCOPE, [row, CARD, row]),
                               (("p", "Q", "s"), [CARD, newer, dict(CARD, title="T")]),
                               (SCOPE, [dict(row, title="t "), row]), verified=[PROOF])
        self.assertEqual(result, dict(groups=[[(1, 1)]],
                                      conflicts=[(0, 0), (0, 1), (0, 2), (1, 0),
                                                 (1, 2), (2, 0), (2, 1)]))

    def test_unapproved_positions_never_leave_index_but_can_expose_collision(self):
        other = dict(CARD, publisher="other")
        unrelated = dict(other, target_ref="other")
        for cards, allowed in (([other, unrelated, CARD], 2), ([CARD, unrelated, other], 0)):
            result = index_screens((SCOPE, cards))
            self.assertEqual(result, dict(groups=[], conflicts=[(0, allowed)]))
        result = index_screens((SCOPE, [CARD]), (("other", "q", "s"), [other]))
        self.assertEqual(result, dict(groups=[], conflicts=[(0, 0), (1, 0)]))

    def test_mutable_input_buffer_is_not_retained(self):
        row = dict(CARD)
        index = _CardIndex()
        for i, ref in enumerate(("r", "other", "r")):
            row["target_ref"] = ref
            index.add(0, i, SCOPE, row)
        row.clear()
        result = index.finish(verified=frozenset(), check_time=lambda: None)
        self.assertEqual(result, dict(groups=[[(0, 0), (0, 2)], [(0, 1)]], conflicts=[]))

    def test_neither_metadata_nor_positions_can_smuggle_extra_values(self):
        for row in (dict(CARD, body="extra"), dict(CARD, publisher=" "), dict(CARD, title=None),
                    dict(CARD, version_ref=False), dict(CARD, version_ref=[]),
                    dict(CARD, target_ref=""), {"publisher": "other"}, None):
            with self.assertRaises(ValueError):
                _CardIndex().add(0, 0, SCOPE, row)
        for i, j, scope in ((0, True, SCOPE), ("x", 0, SCOPE), (0, -1, SCOPE),
                            (0, 0, ["p", "q", "s"]), (0, 0, ("p", " ", "s"))):
            with self.assertRaises(ValueError):
                _CardIndex().add(i, j, scope, CARD)

    def test_timeout_before_handoff_returns_no_partial_groups(self):
        for row in (CARD, dict(CARD, publisher="other")):
            index = _CardIndex()
            index.add(0, 0, SCOPE, row)
            index.add(0, 1, SCOPE, row)
            checks = []

            def expire():
                checks.append(1)
                if len(checks) > (2 if row == CARD else 0):
                    raise TimeoutError

            with self.assertRaises(TimeoutError):
                index.finish(verified=frozenset(), check_time=expire)


class HandoffIndexTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(CARD, version_ref="v")
        self.proofs = frozenset([PROOF])

    def evaluate(self, *screens):
        index = build_index(*screens)
        options = dict(verified=self.proofs, check_time=lambda: None)
        before = index.finish(**options)
        allowed = index.eligible(groups=before["groups"], **options)
        self.assertEqual(before, index.finish(**options))
        return allowed

    def test_same_revision_separate_scopes_preserve_all_positions(self):
        row = self.row
        result = self.evaluate((SCOPE, [row, row]), (("p", "Q", "s"), [row]),
                               (("p", "q", "S"), [row]), (SCOPE, [row]))
        self.assertEqual(result, {((0, 0), (0, 1), (3, 0)): PROOF + ("q", "s"),
                                  ((1, 0),): PROOF + ("Q", "s"),
                                  ((2, 0),): PROOF + ("q", "S")})

    def test_conflicting_or_unknown_revision_blocks_resource_across_scope(self):
        other = dict(self.row, target_ref="another")
        self.proofs |= {("p", "t", "r", "v2"), ("p", "t", "another", "v")}
        for bad in (CARD, dict(self.row, version_ref="v2"), dict(self.row, title="T"),
                    dict(self.row, publisher="other"), dict(CARD, publisher="other"),
                    dict(self.row, publisher="other", version_ref="v2")):
            a, b = (SCOPE, [self.row, other]), (("p", "Q", "s"), [bad])
            binding = ("p", "t", "another", "v", "q", "s")
            self.assertEqual(self.evaluate(a, b), {((0, 1),): binding})
            self.assertEqual(self.evaluate(b, a), {((1, 1),): binding})

    def test_unverified_single_screen_or_partial_group_is_not_eligible(self):
        self.assertFalse(self.evaluate((SCOPE, [CARD, dict(self.row, target_ref="other")])))
        index = build_index((SCOPE, [self.row, self.row]))
        for groups in ([[(0, 0)]], [[(0, 1), (0, 0)]], [[(0, 0), (0, 1), (0, 2)]]):
            self.assertFalse(index.eligible(groups=groups, verified=self.proofs,
                                            check_time=lambda: None))

    def test_handoff_rechecks_until_the_last_position_and_at_exit(self):
        index = build_index((SCOPE, [self.row] * 100))
        groups = index.finish(verified=self.proofs, check_time=lambda: None)["groups"]
        opts = dict(groups=groups, verified=self.proofs)
        checks = []
        index.eligible(**opts, check_time=lambda: checks.append(1))
        self.assertGreater(len(checks), 100)
        for boundary in (1, 50, len(checks)):
            ticks = []

            def expire():
                ticks.append(1)
                if len(ticks) == boundary:
                    raise TimeoutError

            with self.assertRaises(TimeoutError):
                index.eligible(**opts, check_time=expire)
