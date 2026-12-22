"""Intent, outcome and fallback reconciliation with opaque routing keys."""
from dataclasses import replace
import unittest

from trading_system.collection import ReadQueue, ReadRequest
from trading_system.targets import locate
from trading_system.triage import Target, check_scope, reconcile, summarize


class Triage(unittest.TestCase):
    def setUp(self):
        self.time = 0
        self.first = Target("a", "p", "c", "s", "t", version_ref="v")
        self.second = replace(self.first, origin="b")
        self.backup = replace(self.first, origin="c", channel="f", fallback_for="a")
        self.read = ReadRequest("a", "p", "c", "t", "v", "s")

    def queue(self, requests, **opts):
        return ReadQueue(requests, batch_started=0, batch_seconds=3600, **opts,
                         source_seconds=300, retries=1, clock=lambda: self.time)

    def test_original_failure_remains_after_fallback(self):
        tasks = (self.first, self.second, self.backup)
        reqs = (self.read, replace(self.read, origin="b"), replace(self.read, origin="c", channel="f"))
        permitted = check_scope(tasks, iter(reqs), approved=tasks)
        with self.assertRaises(ValueError):
            reconcile(tasks, self.queue(permitted), approved=tasks)
        q = self.queue(permitted, fallback_for={"c": "a"})
        self.assertEqual(q.history, ())
        self.assertEqual(summarize(reconcile(tasks, q, approved=tasks))["by_request"], {"queued": 3})
        leader = q.take(ax=False)
        q.fail(leader, "NOT_FOUND")
        t = q.take(ax=False)
        q.complete(t, record_ref="r", target_ref="t", version_ref="v", state_ref="s")
        found = reconcile(tasks, q, approved=tasks)
        self.assertEqual([row.state for row in found], ["gap", "gap", "awaiting_registration"])
        self.assertTrue(all(row.record_ref is None for row in found[:2]))
        totals = summarize(found)
        self.assertEqual(totals["fallback_requests"], 1)
        self.assertEqual(totals["read_groups"], 1)
        self.assertFalse(totals["coverage_verified"] or totals["delivered"])

    def test_retry_timeout_reference_is_not_read(self):
        tasks = (self.first, self.second)
        q = self.queue([self.read, replace(self.read, origin="b")])
        t = q.take(ax=False)
        self.assertEqual(q.fail(t, "TRANSIENT").status, "retry")
        self.assertEqual({r.state for r in reconcile(tasks, q, approved=tasks)}, {"retry"})
        t = q.take(ax=False)
        self.time = 300
        late = q.complete(t, record_ref="r", target_ref="t", version_ref="v", state_ref="s")
        self.assertIsNotNone(late.record_ref)
        rows = reconcile(tasks, q, approved=tasks)
        self.assertEqual([(r.state, r.reason, r.record_ref) for r in rows],
                         [("gap", "SOURCE_TIMEOUT", None)] * 2)
        self.assertEqual(summarize(rows)["read_groups"], 0)

    def test_empty_queue_still_has_unresolved_tasks(self):
        keys = dict(publisher="p", title="h", state_ref="s")
        tasks = tuple(Target(k, channel="apple_news", **keys) for k in "abcd")
        result = locate(screen_ref="x", cards=[dict(publisher="p", title="h", target_ref=k)
                                               for k in "yz"],
                        targets=[dict(keys, origin="a"), dict(keys, origin="b", title="j")])
        self.assertFalse(result.groups)
        tasks = (tasks[0], replace(tasks[1], title="j"), *tasks[2:])
        q = self.queue([])
        rows = reconcile(tasks, q, approved=tasks[:3],
                         missing=result.missing, ambiguous=result.ambiguous)
        self.assertEqual([r.state for r in rows],
                         ["ambiguous", "missing", "not_dispatched", "not_approved"])
        self.assertFalse(summarize(rows)["coverage_verified"])
        with self.assertRaises(ValueError):
            reconcile(tasks, q, approved=tasks, missing=["a"], ambiguous=["a"])
        with self.assertRaises(ValueError):
            reconcile([], q, approved=[])

    def test_binding_and_all_origins_are_required(self):
        tasks = (self.first, self.second)
        for bad in (dict(publisher="other"), dict(origin="x"), dict(state_ref=None),
                    dict(target_ref="q"), dict(channel="z")):
            with self.assertRaises(ValueError):
                check_scope(tasks, [replace(self.read, **bad)], approved=tasks)
        with self.assertRaises(ValueError):
            check_scope(tasks, [self.read, self.read], approved=tasks)
        q = self.queue([self.read, replace(self.read, origin="b")])
        with self.assertRaises(ValueError):
            reconcile(tasks, q, approved=[self.first])
        with self.assertRaises(ValueError):
            reconcile(tasks, q, approved=tasks, missing=["b"])
        with self.assertRaises(ValueError):
            reconcile([self.first, replace(self.backup, publisher="new")], q, approved=tasks)
        t = q.take(ax=False)
        q.complete(t, record_ref="r", target_ref="t", version_ref="v", state_ref="s")
        found = reconcile(tasks, q, approved=tasks)
        self.assertEqual(summarize(found)["read_groups"], 1)
        self.assertEqual(summarize(found)["by_request"], {"awaiting_registration": 2})
