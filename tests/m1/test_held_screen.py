"""Anonymous control identities only. The normal observer owns each new AX view and card stream."""
from copy import copy, deepcopy
from dataclasses import fields, replace
import pickle
from unittest import TestCase
from weakref import ref

from trading_system.held_screen import HeldScreen, ScreenHold, _Hold

if __package__:
    from .test_headlines import FIRST, SECOND, VIEW
else:
    from test_headlines import FIRST, SECOND, VIEW


TOKEN = ScreenHold("b", FIRST.origin, FIRST.state_ref, "mode", "session", VIEW.screen_ref, True)


class Unread:
    def __iter__(self):
        raise AssertionError("Only the guarded observer may inspect cards")


def start(token=TOKEN, view=VIEW, **options):
    return _Hold(HeldScreen(view, Unread(), token), **(dict(plan=FIRST, batch_ref="b") | options))


def sequence(tokens, views):
    state = start(tokens[0], views[0])
    state.approve(tokens[1])
    state.before((views[1], tokens[2]))
    return state.observe(HeldScreen(views[2], Unread(), tokens[3]))


class HeldResults(TestCase):
    def test_does_not_read_or_retain_cards_and_preserves_exact_new_objects(self):
        cards, initial = Unread(), replace(VIEW)
        seen = ref(cards), ref(initial)
        first = HeldScreen(initial, cards, TOKEN)
        self.assertNotIn(TOKEN.session_ref, repr(first.hold))
        self.assertNotIn(VIEW.screen_ref, repr(first))
        state = _Hold(first, plan=FIRST, batch_ref="b")
        del first, initial, cards
        self.assertEqual(tuple(r() for r in seen), (None, None))
        state.approve(replace(TOKEN))
        before, result, cards = replace(VIEW), replace(VIEW), Unread()
        self.assertIs(state.before((before, replace(TOKEN))), before)
        pair = state.observe(HeldScreen(result, cards, replace(TOKEN)))
        self.assertIs(type(pair), tuple)
        self.assertIs(pair[0], result)
        self.assertIs(pair[1], cards)
        self.assertTrue(state.matches(result))
        object.__setattr__(result, "query_focused", 0)
        self.assertFalse(state.matches(result))
        self.assertTrue(state.matches(VIEW))

    def test_initial_identity_is_frozen_not_rederived_from_caller(self):
        token, plan, view = replace(TOKEN), replace(FIRST), replace(VIEW)
        state = start(token, view, plan=plan)
        for obj, key in ((token, "screen_ref"), (plan, "query"), (view, "screen_ref")):
            object.__setattr__(obj, key, "other")
        self.assertEqual(state.screen_ref, VIEW.screen_ref)
        with self.assertRaises(AttributeError):
            state.screen_ref = "other"
        self.assertFalse(state.matches(view))
        state.approve(replace(TOKEN))
        state.before((replace(VIEW), replace(TOKEN)))
        state.observe(HeldScreen(replace(VIEW), Unread(), replace(TOKEN)))
        for options in (dict(plan=SECOND), dict(batch_ref="other"), dict(plan=None)):
            with self.assertRaises(ValueError):
                start(**options)

    def test_each_attestation_is_new_and_scoped_even_for_the_same_session(self):
        views = [replace(VIEW) for _ in range(3)]
        for stage in range(4):
            tokens = [replace(TOKEN) for _ in range(4)]
            invalid = tokens[:stage] + [None, replace(TOKEN, continuous=False),
                                        replace(TOKEN, continuous=1)]
            for field in fields(TOKEN):
                if field.name != "continuous":
                    for value in (" ", None, 1, "other"):
                        invalid.append(replace(TOKEN, **{field.name: value}))
            for bad in invalid:
                with self.assertRaises(ValueError):
                    sequence(tokens[:stage] + [bad] + tokens[stage + 1:], views)
        # Independent namespaces need not use different spellings.
        token = replace(TOKEN, session_ref=TOKEN.origin)
        sequence([replace(token) for _ in range(4)], views)

    def test_all_view_fields_and_types_at_each_observation(self):
        tokens = [replace(TOKEN) for _ in range(4)]
        state = start()
        for field in fields(VIEW):
            original = getattr(VIEW, field.name)
            invalid = int(original) if type(original) is bool else "other"
            bad = replace(VIEW, **{field.name: invalid})
            self.assertFalse(state.matches(bad))
            for stage in range(3):
                views = [replace(VIEW) for _ in range(3)]
                views[stage] = bad
                with self.assertRaises(ValueError):
                    sequence(tokens, views)

    def test_hidden_and_missing_keys_are_rejected_before_cards(self):
        values = ((VIEW, "title", lambda v: start(view=v)),
                  (TOKEN, "mode_ref", start),
                  (HeldScreen(VIEW, Unread(), TOKEN), "cards", lambda v: _Hold(v, plan=FIRST, batch_ref="b")),
                  (FIRST, "origin", lambda v: start(plan=v)))
        for value, key, validate in values:
            for extra in (True, False):
                malformed = replace(value)
                if extra:
                    vars(malformed)["extra"] = "other"
                else:
                    del vars(malformed)[key]
                with self.assertRaises(ValueError):
                    validate(malformed)
        for bad in ([], [VIEW, TOKEN], (VIEW,), (VIEW, TOKEN, TOKEN)):
            state = start()
            state.approve(replace(TOKEN))
            with self.assertRaises(ValueError):
                state.before(bad)

    def test_fail_closed_out_of_order_after_use_and_no_cloning(self):
        def approve(state):
            state.approve(replace(TOKEN))

        def before(state):
            state.before((replace(VIEW), replace(TOKEN)))

        def observe(state):
            state.observe(HeldScreen(replace(VIEW), Unread(), replace(TOKEN)))

        for stage in range(4):
            for index, action in enumerate((approve, before, observe)):
                if index == stage:
                    continue
                state = start()
                for prior in (approve, before, observe)[:stage]:
                    prior(state)
                with self.assertRaises(ValueError):
                    action(state)
                with self.assertRaises(ValueError):
                    approve(state)
                with self.assertRaises(ValueError):
                    state.__init__(HeldScreen(VIEW, Unread(), TOKEN), plan=FIRST, batch_ref="b")
        state = start()
        for clone in (copy, deepcopy, pickle.dumps):
            with self.assertRaises(TypeError):
                clone(state)
        with self.assertRaises(ValueError):
            state.approve(TOKEN)
        with self.assertRaises(ValueError):
            approve(state)
