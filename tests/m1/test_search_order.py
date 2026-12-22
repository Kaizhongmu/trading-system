"""Anonymous draft positions and queue action counts. No live coverage or timing."""
from dataclasses import replace
import unittest

from trading_system.collection import ReadQueue, ReadRequest
from trading_system.search_order import suggest
from trading_system.triage import Target, check_scope

if __package__:
    from .query_probe import _run
else:
    from query_probe import _run


DECLARATIONS = dict(draft=True, untouched=True, equal_priority=True, ready=True,
                    same_window=True, no_dependencies=True, order_free=True, no_urgency=True)


def intents(words, publisher="p"):
    return [Target(f"a{i}", publisher, "apple_news", "s", f"t{i}", f"h{i}", query=word)
            for i, word in enumerate(words)]


def options(tasks):
    return dict(DECLARATIONS, approved=frozenset(tasks),
                screen_intents={t.origin: "surface" for t in tasks})


class SearchOrder(unittest.TestCase):
    def test_default_order_and_every_declaration_is_explicit(self):
        tasks = intents("ABA")
        original = (0, 1, 2)
        self.assertEqual(suggest(tasks), original)
        for name in DECLARATIONS:
            for value in (False, None, 1, "yes"):
                self.assertEqual(suggest(tasks, **(options(tasks) | {name: value})), original)
        for name in options(tasks):
            opts = options(tasks)
            del opts[name]
            self.assertEqual(suggest(tasks, **opts), original)

    def test_stable_first_seen_order_and_each_occurrence_is_retained(self):
        tasks = intents("ZAZBAZ")
        tasks[-1] = replace(tasks[0], origin="other")
        before = tuple(tasks)
        self.assertEqual(suggest(tasks, **options(tasks)), (0, 2, 5, 1, 4, 3))
        self.assertEqual(tuple(tasks), before)
        for words in (["A", "a", "A "], "ABC", "AAA"):
            tasks = intents(words)
            self.assertEqual(suggest(tasks, **options(tasks)), (0, 1, 2))

    def test_same_word_keeps_distinct_planned_surfaces_and_evidence_scopes(self):
        tasks = intents("AAAAA")
        tasks[2] = replace(tasks[2], state_ref="other")
        opts = options(tasks)
        opts["screen_intents"].update(a1="second", a4="second")
        self.assertEqual(suggest(tasks, **opts), (0, 3, 1, 4, 2))

    def test_one_pinned_revision_on_two_surfaces_keeps_its_first_receipt_owner(self):
        tasks = intents("AAA")
        tasks[1] = replace(tasks[1], version_ref="v")
        tasks[2] = replace(tasks[1], origin="a2")
        screens = {"a0": "u", "a1": "v", "a2": "u"}
        opts = dict(options(tasks), screen_intents=screens)
        order = suggest(tasks, **opts)
        self.assertEqual(order, (0, 1, 2))
        rows = [ReadRequest(t.origin, t.publisher, t.channel, t.target_ref, version_ref=t.version_ref,
                            state_ref=t.state_ref, title=t.title, query=t.query, screen_ref=f)
                for t, f in zip(tasks, ("x", "y", "x"))]
        _, outcomes, _ = _run([rows[i] for i in order], True)
        self.assertEqual(outcomes["a2"].leader, "a1")
        _, reordered, _ = _run([rows[i] for i in (0, 2, 1)], True)
        self.assertEqual(reordered["a2"].leader, "a2")
        tasks[2] = replace(tasks[2], version_ref="other")
        self.assertEqual(suggest(tasks, **dict(options(tasks), screen_intents=screens)), (0, 2, 1))
        # Equal titles without verified resource/revision pairs do not establish identity.
        tasks = [replace(t, title="same", version_ref=None, target_ref=None) for t in tasks]
        self.assertEqual(suggest(tasks, **dict(options(tasks), screen_intents=screens)), (0, 2, 1))

    def test_any_unapproved_mixed_or_observed_member_protects_entire_cluster(self):
        tasks = intents("ABA")
        original = (0, 1, 2)
        for delta in (dict(publisher="other"), dict(channel="web"), dict(screen_ref="observed"),
                      dict(query=None), dict(fallback_for="x")):
            changed = [tasks[0], replace(tasks[1], **delta), tasks[2]]
            self.assertEqual(suggest(changed, **options(changed)), original)
        for approved in (tasks[:1], intents("AXA"), None):
            self.assertEqual(suggest(tasks, **dict(options(tasks), approved=approved)), original)
        for screens in ({"a0": "x", "a2": "x"}, {"a0": "x", "a1": " ", "a2": "x"},
                        dict(options(tasks)["screen_intents"], extra="x")):
            self.assertEqual(suggest(tasks, **dict(options(tasks), screen_intents=screens)), original)

    def test_no_dispatched_work_or_duplicate_origins_as_draft_inputs(self):
        item = ReadRequest("a", "p", "apple_news", "t", state_ref="s", title="h", screen_ref="f")
        q = ReadQueue([item], batch_started=0, batch_seconds=3600, source_seconds=300,
                      retries=1, ax_window_ref="w", ax_tab_ref="tab", clock=lambda: 0)
        tasks = intents("ABA")
        for invalid in ([item], [q.take(ax=True)], set(tasks), tasks + [tasks[0]]):
            with self.assertRaises(ValueError):
                suggest(invalid)
        self.assertEqual(q.history, ())

    def test_three_separate_publishers_preserve_each_original_result(self):
        searches = rechecks = 0
        for publisher in ("p0", "p1", "p2"):
            tasks = intents("ABA", publisher)
            order = suggest(tasks, **options(tasks))
            self.assertEqual(order, (0, 2, 1))
            # Bind observed frames separately, after the suggestion. Original
            # intent approvals alone cannot authorize a matching AX request.
            bound = [replace(t, screen_ref=f) for t, f in zip(tasks, ("x", "y", "x"))]
            rows = tuple(ReadRequest(t.origin, t.publisher, t.channel, t.target_ref,
                                     state_ref=t.state_ref, query=t.query, title=t.title,
                                     screen_ref=t.screen_ref) for t in bound)
            with self.assertRaisesRegex(ValueError, "UNBOUND_AX_REQUEST"):
                check_scope(tasks, rows, approved=tasks)
            checked = check_scope(bound, rows, approved=bound)
            first, original, old_steps = _run(checked, True)
            second, outcomes, new_steps = _run(tuple(checked[i] for i in order), True)
            self.assertEqual((first, second), (3, 2))
            self.assertEqual(outcomes, original)
            self.assertEqual((len(old_steps), len(new_steps)), (3, 3))
            searches += second
            rechecks += len(new_steps) - second
        self.assertEqual((searches, rechecks), (6, 3))
