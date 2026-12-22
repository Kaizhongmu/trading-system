"""Whole-screen and authorized-key lookup parity on anonymous identities."""
from dataclasses import replace
from itertools import combinations, product
import unittest

from trading_system.__main__ import match
from trading_system.collection import AXView
from trading_system.discovery import _Expired, _Guard, _match
from trading_system.targets import _card_fields, _fields, _match_visible, locate
from trading_system.triage import Target


CARD = dict(publisher="p", title="h", target_ref="r", version_ref="v")
TARGET = Target("a", "p", "apple_news", "s", "r", "h", "v", query="q", screen_ref="f")
SEARCH = AXView("w", "t", True, "p", "search", query="q", query_focused=True)
RESULT = AXView("w", "t", True, "p", "results", query="q", screen_ref="f")


def code(validate, row):
    try:
        validate(row)
    except ValueError as exc:
        return str(exc)
    return None


class RequestedIndexTests(unittest.TestCase):
    def selected(self, cards, *chosen, unique=False, clock=lambda: 1):
        options = dict(batch_started=0, batch_seconds=3600, source_seconds=300,
                       retries=1, ax_window_ref="w", ax_tab_ref="t", unique_revision=unique)
        self.guard = _Guard(clock, 0, options)
        return _match(chosen, SEARCH, lambda: (RESULT, cards), self.guard, options)

    def compare(self, cards, *chosen, unique=False):
        targets = (dict(publisher=t.publisher, title=t.title, origin=t.origin,
                        state_ref=t.state_ref, target_ref=t.target_ref, version_ref=t.version_ref)
                   for t in chosen)
        expected = locate(screen_ref="f", query="q", targets=targets,
                          cards=iter(cards), unique_revision=unique)
        found = self.selected(iter(cards), *chosen, unique=unique)
        self.assertEqual(found, expected)
        self.assertEqual(self.guard.cards, len(cards))
        return found

    def test_shape_precedes_value_checks_for_every_optional_field(self):
        class Subclass(dict):
            pass

        def reference(row):
            _fields(row, {"publisher", "title", "target_ref"})

        names = (*CARD, "other")
        for n in range(len(names) + 1):
            for keys in combinations(names, n):
                row = {k: "ok" for k in keys}
                self.assertEqual(code(_card_fields, row), code(reference, row))
                for key, value in product(keys, (None, 1, False, " ", [], {}, "x ")):
                    wrong = dict(row, **{key: value})
                    self.assertEqual(code(_card_fields, wrong), code(reference, wrong))
        for row in (Subclass(CARD), None, [], "x"):
            self.assertEqual(code(_card_fields, row), "AX_METADATA_FIELDS")

    def test_all_selector_subsets_and_request_order(self):
        forms = [replace(TARGET, origin=str(i), target_ref=ref, version_ref=version)
                 for i, (ref, version) in enumerate(product((None, "r"), (None, "v")))]
        other = dict(CARD, target_ref="other", version_ref="different")
        cards = (CARD, other, dict(other, title="else"), CARD)
        for n in range(1, len(forms) + 1):
            for group in combinations(forms, n):
                for unique in (False, True):
                    self.compare(cards, *reversed(group), unique=unique)
        by_version = forms[1]
        exact = forms[-1]
        self.assertEqual(self.compare([CARD, dict(CARD, target_ref="other")],
                                      by_version, exact).ambiguous, (by_version.origin,))
        unknown = replace(exact, origin="unknown", version_ref=None)
        unversioned = {k: v for k, v in CARD.items() if k != "version_ref"}
        for row in (unversioned, dict(CARD, version_ref=None)):
            found = self.compare([row], by_version, exact, unknown)
            self.assertEqual(found.missing, (by_version.origin, exact.origin))
            self.assertEqual(found.groups[0].origins, ("unknown",))

    def test_earlier_and_later_unrequested_names_still_block_selected_identity(self):
        other = dict(CARD, target_ref="other", title="other")
        for bad in (dict(CARD, publisher="other"), dict(CARD, title="other")):
            for cards in ((bad, other, CARD), (CARD, other, bad)):
                found = self.compare(cards, TARGET)
                self.assertEqual(found.ambiguous, ("a",))
                self.assertEqual(self.guard.seen, {"r"})
            missed = self.compare([bad], TARGET)
            self.assertEqual(missed.missing, ("a",))
            self.assertEqual(self.guard.seen, {"r"})

    def test_only_transfer_requires_single_observed_revision_for_an_exact_edition(self):
        for revision in (None, "other"):
            unrelated = dict(CARD, title="other", version_ref=revision)
            for cards in ((CARD, unrelated), (unrelated, CARD)):
                self.assertEqual(self.compare(cards, TARGET).groups[0].origins, ("a",))
                self.assertEqual(self.compare(cards, TARGET, unique=True).ambiguous, ("a",))

    def test_bad_end_card_is_checked_even_after_match_and_before_target_access(self):
        visits = []

        def lazy():
            visits.append("target")
            yield {}

        for tail, reason in ((dict(CARD, target_ref="other", title=None), "AX_METADATA_VALUE"),
                             (dict(CARD, target_ref="other", title=None, body="x"),
                              "AX_METADATA_FIELDS")):
            cards = [CARD, tail]
            with self.assertRaisesRegex(ValueError, reason):
                locate(screen_ref="f", cards=cards, targets=lazy())
            with self.assertRaisesRegex(ValueError, reason):
                self.selected(cards, TARGET)
            with self.assertRaisesRegex(ValueError, reason):
                _match_visible(TARGET.request(), cards)
        self.assertEqual(visits, [])
        with self.assertRaises(TypeError):
            match(b'{"cards":[],"targets":[{}],"screen_ref":"f","selectors":{}}')

    def test_unselected_cards_obey_original_clock_even_at_end_of_stream(self):
        for stage in ("row", "end"):
            visited = []
            now = [1]

            def stream():
                yield CARD
                visited.append("other")
                if stage == "row":
                    now[0] = 300
                yield dict(CARD, target_ref="other", title="other")
                visited.append("end")
                now[0] = 300

            with self.assertRaises(_Expired):
                self.selected(stream(), TARGET, clock=lambda: now[0])
            self.assertEqual(visited, ["other"] if stage == "row" else ["other", "end"])
            self.assertEqual(self.guard.cards, 2)
