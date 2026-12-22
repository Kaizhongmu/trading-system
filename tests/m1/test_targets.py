"""Opaque equality keys for the AX index. No articles or live UI."""
import unittest

from trading_system.collection import ReadQueue
from trading_system.targets import locate


class TargetTests(unittest.TestCase):
    def setUp(self):
        self.card = dict(publisher="p", title="t", target_ref="r")
        self.want = dict(origin="a", publisher="p", title="t", state_ref="s")

    def match(self, cards, *targets, **kwargs):
        return locate(screen_ref="frame", cards=cards, targets=targets, **kwargs)

    def test_exact_only(self):
        for field, other in (("title", "t "), ("title", "T"), ("publisher", "q"),
                             ("target_ref", "x"), ("version_ref", "1")):
            result = self.match([self.card], {**self.want, field: other})
            self.assertEqual((result.groups, result.missing), ((), ("a",)))
        self.assertEqual(self.match([], self.want).missing, ("a",))

    def test_many_requests_one_pass(self):
        visited = []

        def feed():
            for i in range(256):
                visited.append(i)
                yield dict(self.card, target_ref=str(i))

        tasks = (dict(self.want, origin=str(i), target_ref=str(i % 256)) for i in range(1024))
        result = self.match(feed(), *tasks)
        self.assertEqual((len(visited), len(result.groups)), (256, 256))
        self.assertEqual(result.groups[1].origins, ("1", "257", "513", "769"))
        self.assertFalse(result.missing or result.ambiguous)

    def test_ambiguity_and_revision(self):
        cards = [dict(self.card, target_ref=r, version_ref=v)
                 for r, v in (("r", "1"), ("r", "2"), ("b", "1"))]
        result = self.match(cards, self.want, dict(self.want, origin="b", target_ref="r"),
                            dict(self.want, origin="c", version_ref="1"),
                            dict(self.want, origin="d", version_ref="1", target_ref="b"),
                            dict(self.want, origin="e", version_ref="3"))
        self.assertEqual(result.ambiguous, ("a", "b", "c"))
        self.assertEqual(result.missing, ("e",))
        self.assertEqual(result.groups[0].origins, ("d",))
        self.assertEqual(result.groups[0].request.version_ref, "1")

    def test_conflicting_identity_is_not_a_hit(self):
        for other in (dict(self.card, title="x"), dict(self.card, publisher="x")):
            self.assertEqual(self.match([self.card, other], self.want).ambiguous, ("a",))

    def test_group_provenance_and_search_stage(self):
        result = self.match([self.card] * 2, self.want, dict(self.want, origin="b"),
                            dict(self.want, origin="c", state_ref="s2"), query="q")
        self.assertEqual([g.origins for g in result.groups], [("a", "b"), ("c",)])
        request = result.groups[0].request
        self.assertEqual((request.query, request.screen_ref, request.ax), ("q", "frame", True))
        q = ReadQueue([request], batch_started=0, batch_seconds=3600, source_seconds=300,
                      retries=1, clock=lambda: 0, ax_window_ref="w", ax_tab_ref="tab")
        self.assertEqual(q.take(ax=True).stage, "query")

    def test_reject_bad_keys_and_duplicate_origin_even_if_missing(self):
        for row in (dict(self.card, target_ref=None), dict(self.card, title=" "),
                    dict(self.card, row=1), dict(self.card, version_ref=False)):
            with self.assertRaises(ValueError):
                self.match([row], self.want)
        for targets in ((), (self.want, self.want), (dict(self.want, state_ref=None),)):
            with self.assertRaises(ValueError):
                self.match([], *targets)
