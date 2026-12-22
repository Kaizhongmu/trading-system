"""First-screen operator checks on anonymous keys only. No application or credentials."""
from copy import copy
from dataclasses import replace
import json
import unittest

from trading_system.collection import AXView
from trading_system.search_batch import SearchBatch
from trading_system.triage import Target

if __package__:
    from .test_query_reuse import request, results, visible
    from .test_search_batch import task, evidence
else:
    from test_query_reuse import request, results, visible
    from test_search_batch import task, evidence


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.now = 20
        self.original = task(request("a"))
        self.second = task(request("b"))
        self.web = Target("web", "p", "web", "s", "site")
        self.focus = AXView("w", "tab", True, "p", "search", query="q", query_focused=True)
        self.args = dict(source_started={"p": 10}, batch_started=0, source_seconds=300,
                         batch_seconds=3600, retries=1, ax_window_ref="w", ax_tab_ref="tab",
                         clock=lambda: self.now, search_view=self.focus, reuse_first=True)

    def batch(self, *targets, **changes):
        targets = targets or (self.original,)
        opts = dict(self.args, approved=targets, origins=("a",),
                    observe=lambda: (results(), [visible("a")]))
        return SearchBatch.from_discovery(targets, **(opts | changes))

    def check_held(self, batch, reason):
        self.assertIsNone(batch.take(ax=True))
        rows, status = batch.checkpoint()
        self.assertEqual((rows[0].state, rows[0].reason, rows[0].attempt),
                         ("not_dispatched", reason, 0))
        self.assertIsNone(rows[0].record_ref)
        self.assertFalse(status["delivered"] or status["coverage_verified"])
        self.assertEqual(status["timing"]["attempts"], 0)
        return rows, status["discovery"]

    def test_default_is_ordinary_query_and_cancellation_cannot_rearm(self):
        opts = dict(self.args, approved=[self.original], origins=["a"],
                    observe=lambda: (results(), [visible("a")]))
        del opts["reuse_first"]
        standard = SearchBatch.from_discovery([self.original], **opts)
        self.assertEqual(standard.take(ax=True).stage, "query")
        declined = self.batch()
        declined.discard_first()
        self.assertEqual(declined.take(ax=True).stage, "query")
        active = self.batch()
        first = active.take(ax=True)
        self.assertEqual(first.stage, "recheck")
        with self.assertRaisesRegex(ValueError, "LIVE_FOREGROUND_STEP"):
            active.discard_first()
        active.fail(first, "UNKNOWN")
        self.assertIsNone(active.take(ax=True))
        with self.assertRaisesRegex(ValueError, "INVALID_STEP"):
            active.advance(first, observe=self.fail)

    def test_gate_and_privacy_before_live_scan(self):
        calls = []
        for changes in (dict(approved=()), dict(origins=["a", "a"]), dict(origins=["b"]),
                        dict(origins=[]), dict(reuse_first=1), dict(source_started={}),
                        dict(source_started={"p": 21}), dict(source_seconds=301),
                        dict(batch_seconds=3601), dict(retries=2), dict(ambiguous=["a"]),
                        dict(ax_tab_ref=" "), dict(ax_window_ref=None)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.batch(observe=lambda: calls.append(1), **changes)
        for t in (self.web, replace(self.second, publisher="other"),
                  replace(self.second, query="Q"), replace(self.second, state_ref="other"),
                  replace(self.second, screen_ref="other")):
            with self.assertRaises(ValueError):
                self.batch(self.original, t, origins=["a", t.origin], observe=lambda: calls.append(1))
        for delta in (dict(query_focused=False), dict(frontmost=False), dict(surface="results"),
                      dict(opened_from="parent"), dict(window_ref="other"), dict(tab_ref="other"),
                      dict(publisher="other"), dict(query="q ")):
            b = self.batch(search_view=replace(self.focus, **delta), observe=lambda: calls.append(1))
            self.check_held(b, "AX_MISMATCH")
        self.assertFalse(calls)

    def test_unverified_surface_never_consumes_the_card_provider(self):
        visits = []

        def cards():
            visits.append(1)
            yield visible("a")

        for change in (dict(query_focused=True), dict(frontmost=False), dict(surface="card"),
                       dict(opened_from="parent"), dict(window_ref="other"), dict(tab_ref="other"),
                       dict(publisher="other"), dict(query="Q"), dict(screen_ref="other"),
                       dict(title="t"), dict(target_ref="r"), dict(version_ref="v")):
            b = self.batch(observe=lambda: (results(**change), cards()))
            self.check_held(b, "AX_MISMATCH")
        self.assertFalse(visits)

    def test_incomplete_scan_stops_all_foreground_not_independent_web(self):
        def interrupted():
            yield visible("a")
            raise RuntimeError("private-marker")

        other = replace(self.second, publisher="other")
        for stream in (interrupted(), [visible("a"), {"bad": "private-marker"}], None, {}):
            b = self.batch(self.original, other, self.web, source_started={"p": 10, "other": 11},
                           observe=lambda: (results(), stream))
            rows, info = self.check_held(b, "AX_MISMATCH")
            self.assertEqual(rows[1].reason, "AX_HALTED")
            self.assertEqual(info["missing"] + info["ambiguous"] + info["bound"], 0)
            self.assertNotIn("private-marker", json.dumps(b.checkpoint()[1]))
            self.assertEqual(b.take(ax=False).positions, (2,))

    def test_one_empty_surface_is_unverified_but_nonempty_misses_are_local(self):
        other = replace(self.second, publisher="other", screen_ref="other-frame")
        web = replace(self.web, publisher="other")
        for cards in ([], iter(())):
            b = self.batch(self.original, other, web, source_started={"p": 10, "other": 15},
                           observe=lambda: (results(), cards))
            rows, report = self.check_held(b, "AX_MISMATCH")
            self.assertTrue(report["foreground_halted"])
            self.assertEqual((report["missing"], report["cards_fetched"]), (0, 0))
            self.assertEqual(rows[1].reason, "AX_HALTED")
            self.assertEqual(b.take(ax=False).positions, (2,))
        normal = self.batch(self.original, other, source_started={"p": 10, "other": 15},
                            observe=lambda: (results(), [visible("z")]))
        rows, info = normal.checkpoint()
        self.assertEqual(rows[0].state, "missing")
        self.assertFalse(info["discovery"]["foreground_halted"])
        self.assertEqual(normal.take(ax=True).positions, (1,))

    def test_fault_at_source_deadline_stops_foreground_without_masking_timeout(self):
        other = replace(self.second, publisher="other", screen_ref="other-frame")
        web = replace(self.web, publisher="other")

        def failed(empty):
            if not empty:
                yield visible("a")
            self.now = 310
            if not empty:
                raise RuntimeError("private-marker")

        for empty in (False, True):
            self.now = 20
            b = self.batch(self.original, other, web, source_started={"p": 10, "other": 20},
                           observe=lambda: (results(), failed(empty)))
            rows, report = self.check_held(b, "SOURCE_TIMEOUT")
            self.assertTrue(report["foreground_halted"])
            self.assertEqual(rows[1].reason, "AX_HALTED")
            self.assertEqual(b.take(ax=False).positions, (2,))

        def took_too_long():
            self.now = 310
            yield visible("a")
        self.now = 20
        b = self.batch(self.original, other, source_started={"p": 10, "other": 20},
                       observe=lambda: (results(), took_too_long()))
        rows, report = b.checkpoint()
        self.assertEqual(rows[0].reason, "SOURCE_TIMEOUT")
        self.assertFalse(report["discovery"]["foreground_halted"])
        self.assertEqual(b.take(ax=True).positions, (1,))

    def test_observation_at_deadline_still_checks_identity_without_iterating(self):
        other = replace(self.second, publisher="other", screen_ref="other-frame")
        web = replace(self.web, publisher="other")
        calls = []

        class NoCards:
            def __iter__(self):
                calls.append("cards")
                return iter(())

        for view in (results(frontmost=False), results(window_ref="other"), results(tab_ref="other"),
                     results(screen_ref="other"), None, False, results()):
            self.now = 20

            def observe():
                calls.append("observe")
                self.now = 310
                if view is None:
                    raise RuntimeError("private-marker")
                return view, NoCards()

            b = self.batch(self.original, other, web, source_started={"p": 10, "other": 20},
                           observe=observe)
            rows, info = b.checkpoint()
            self.assertEqual(calls, ["observe"])
            calls.clear()
            self.assertEqual(rows[0].reason, "SOURCE_TIMEOUT")
            self.assertEqual(info["discovery"]["cards_fetched"], 0)
            if view == results():
                self.assertFalse(info["discovery"]["foreground_halted"])
                self.assertEqual(b.take(ax=True).positions, (1,))
            else:
                self.assertTrue(info["discovery"]["foreground_halted"])
                self.assertEqual(rows[1].reason, "AX_HALTED")
                self.assertIsNone(b.take(ax=True))
            self.assertEqual(b.take(ax=False).positions, (2,))

    def test_first_sight_replaces_neither_permission_nor_state(self):
        unbound = replace(self.original, target_ref=None, screen_ref=None)
        fallback = replace(self.web, fallback_for="a")

        def observe():
            return results(), [visible("a", version_ref="v1")]

        full = replace(self.original, version_ref="v1")
        for reply in (None, (), (self.original,), (unbound,), (full, full), (full, self.second),
                      (replace(full, state_ref="other"),), (replace(full, version_ref="v2"),),
                      (replace(full, title="other"),), (replace(full, target_ref="other"),),
                      (replace(full, screen_ref="other"),), (replace(full, query="Q"),)):
            read = None if reply is None else lambda positions: reply
            b = self.batch(unbound, fallback, observe=observe, bindings=read)
            rows, _ = self.check_held(b, "BINDING_REQUIRED")
            self.assertIsNone(b.take(ax=False))
            self.assertEqual(rows[1].state, "not_dispatched")
        asked = []
        b = self.batch(unbound, fallback, observe=observe,
                       bindings=lambda positions: asked.append(positions) or [full])
        self.assertEqual(asked, [(0,)])
        self.assertEqual(b.checkpoint()[0][0].target, full)
        current = b.take(ax=True)
        self.assertEqual(current.stage, "recheck")
        self.assertIsNone(b.advance(current, observe=lambda: (results(), [visible("a", version_ref="v2")])))
        self.assertEqual(b.checkpoint()[0][0].state, "gap")

    def test_known_resource_with_only_changed_version_does_not_fall_back_to_stale_binding(self):
        pinned = replace(self.original, version_ref="v1")
        for row in (visible("a", version_ref="v2"), visible("a"), visible("a", title="new")):
            b = self.batch(pinned, observe=lambda: (results(), [row]))
            _, info = self.check_held(b, "CHANGED")
            self.assertEqual((info["missing"], info["held"]), (0, 1))
        no_pin = self.batch(observe=lambda: (results(), [visible("a", version_ref="v1")]))
        self.check_held(no_pin, "BINDING_REQUIRED")

    def test_first_verified_version_on_recheck_is_required_at_detail(self):
        b = self.batch()
        first = b.take(ax=True)
        opened = b.advance(first, observe=lambda: (results(), [visible("a", version_ref="v1")]))
        self.assertEqual(opened.stage, "open")
        b.advance(opened, observe=lambda: evidence(request("a", version_ref="v2"), "r"))
        rows, report = b.checkpoint()
        self.assertEqual(rows[0].state, "gap")
        self.assertEqual(report["timing"]["groups"][0]["route"], "initial_recheck")

    def test_one_ordered_scan_matches_once_and_preserves_every_position(self):
        a = replace(self.original, origin="private-origin")
        b = replace(self.second, version_ref="v")
        alias = replace(a, origin="alias")
        c, d = (task(request(i)) for i in ("c", "d"))
        visited = []

        def cards():
            for key, version in (("a", None), ("b", "v"), ("d", "v1"), ("d", "v2"), ("z", None)):
                visited.append(key)
                yield visible(key, version_ref=version)

        batch = self.batch(a, b, c, d, alias, origins=["b", a.origin, "c", "d", "alias"],
                           observe=lambda: (results(), cards()))
        self.assertEqual(visited, list("abddz"))
        step = batch.take(ax=True)
        self.assertEqual((step.stage, step.positions), ("recheck", (0, 4)))
        with self.assertRaisesRegex(ValueError, "INVALID_STEP"):
            batch.advance(copy(step), observe=self.fail)
        opened = batch.advance(step, observe=lambda: (results(), [visible("a")]))
        batch.advance(opened, observe=lambda: evidence(a.request(), "private-result"))
        self.assertEqual(batch.take(ax=True).stage, "recheck")
        rows, status = batch.checkpoint()
        self.assertEqual([r.state for r in rows], ["awaiting_registration", "active", "missing",
                                                  "ambiguous", "awaiting_registration"])
        self.assertNotIn("private", json.dumps(status))
        self.assertEqual((status["discovery"]["missing"], status["discovery"]["ambiguous"]), (1, 1))
        status["discovery"]["bound"] = -1
        self.assertEqual(batch.checkpoint()[1]["discovery"]["bound"], 3)

    def test_one_unbound_hit_does_not_erase_another_exact_binding(self):
        b = self.batch(self.original, self.second, origins=["a", "b"],
                       observe=lambda: (results(), [visible("a", version_ref="v"), visible("b")]))
        rows, _ = b.checkpoint()
        self.assertEqual(rows[0].reason, "BINDING_REQUIRED")
        self.assertEqual(b.take(ax=True).positions, (1,))

    def test_supplied_search_identity_counts_at_cutoff(self):
        self.now = 310
        other = replace(self.second, publisher="other", screen_ref="other-frame")
        web = replace(self.web, publisher="other")
        calls = []
        for valid in (False, True):
            b = self.batch(self.original, other, web, source_started={"p": 10, "other": 20},
                           search_view=replace(self.focus, frontmost=valid),
                           observe=lambda: calls.append(1))
            rows, info = b.checkpoint()
            self.assertEqual(rows[0].reason, "SOURCE_TIMEOUT")
            self.assertEqual(info["discovery"]["foreground_halted"], not valid)
            self.assertEqual(bool(b.take(ax=True)), valid)
            self.assertEqual(b.take(ax=False).positions, (2,))
        self.assertFalse(calls)

    def test_never_resets_original_source_or_batch_budget(self):
        calls = []
        self.now = 310
        b = self.batch(self.original, self.web, observe=lambda: calls.append(1))
        self.check_held(b, "SOURCE_TIMEOUT")
        self.assertIsNone(b.take(ax=False))
        b = self.batch(self.original, replace(self.web, publisher="other"), batch_seconds=310,
                       observe=lambda: calls.append(1))
        self.check_held(b, "BATCH_TIMEOUT")
        self.assertIsNone(b.take(ax=False))
        self.assertEqual(calls, [])

    def test_lazy_iterator_stops_at_first_expired_card_and_never_confirms_partial_screen(self):
        visits = []

        def cards():
            for key in "abcdefgh":
                visits.append(key)
                self.now += 1
                yield visible(key)

        self.now = 309
        other = replace(self.web, publisher="other")
        batch = self.batch(self.original, other, observe=lambda: (results(), cards()))
        rows, info = self.check_held(batch, "SOURCE_TIMEOUT")
        self.assertEqual(visits, ["a"])
        self.assertEqual((info["cards_fetched"], info["bound"], info["missing"]), (1, 0, 0))
        self.assertEqual(batch.take(ax=False).positions, (1,))
        self.assertEqual(rows[0].state, "not_dispatched")

    def test_time_checked_after_observe_iter_last_next_and_binding(self):
        calls = []
        outer = self

        class Cards:
            def __iter__(self):
                outer.now = 310
                return self

            def __next__(self):
                calls.append(1)
                raise StopIteration

        def last():
            yield visible("a")
            self.now = 310

        def timeout(value):
            self.now = 310
            return value
        for observe in (lambda: timeout((results(), Cards())), lambda: (results(), Cards()),
                        lambda: (results(), last())):
            self.now = 20
            self.check_held(self.batch(observe=observe), "SOURCE_TIMEOUT")
        self.assertFalse(calls)
        self.now = 20
        b = self.batch(replace(self.original, target_ref=None),
                       bindings=lambda positions: timeout([self.original]))
        _, info = self.check_held(b, "SOURCE_TIMEOUT")
        self.assertEqual((info["bound"], info["missing"], info["binding_seconds"]), (0, 0, 290))

    def test_clock_reversal_is_a_fault_not_a_miss(self):
        def observe():
            self.now -= 1
            return results(), []
        with self.assertRaisesRegex(ValueError, "DISCOVERY_CLOCK"):
            self.batch(observe=observe)

    def test_unscanned_same_screen_alias_cannot_revive_an_unbound_version(self):
        alias = replace(self.original, origin="other")
        for selected in (self.original, replace(self.original, screen_ref=None)):
            for bind in (None, lambda positions: [alias]):
                b = self.batch(selected, alias, bindings=bind,
                               observe=lambda: (results(), [visible("a", version_ref="v1")]))
                rows, info = self.check_held(b, "BINDING_REQUIRED")
                self.assertEqual((rows[1].state, rows[1].reason),
                                 ("not_dispatched", "DISCOVERY_REQUIRED"))
                self.assertEqual(info["not_scanned"], 1)
        approved = replace(self.original, version_ref="v1")
        b = self.batch(approved, alias, ambiguous=["other"],
                       observe=lambda: (results(), [visible("a", version_ref="v1")]))
        self.assertEqual(b.checkpoint()[0][1].state, "ambiguous")

    def test_skip_unscanned_same_screen_direct_and_backup_but_allow_independent_work(self):
        standby = replace(self.second, fallback_for="web")
        direct = replace(self.original, origin="direct", query=None)
        state = replace(self.original, origin="state", state_ref="different")
        other = replace(self.second, origin="other", screen_ref="different")
        b = self.batch(self.original, self.web, standby, direct, state, other)
        rows, info = b.checkpoint()
        self.assertEqual(info["discovery"]["not_scanned"], 3)
        self.assertTrue(all(row.reason == "DISCOVERY_REQUIRED" for row in rows[2:5]))
        web = b.take(ax=False)
        self.assertEqual(web.positions, (1,))
        b.fail(web, "NOT_FOUND")
        first = b.take(ax=True)
        opened = b.advance(first, observe=lambda: (results(), [visible("a")]))
        b.advance(opened, observe=lambda: evidence(self.original.request(), "r"))
        step = b.take(ax=True)
        self.assertEqual((step.stage, step.positions), ("query", (5,)))
        self.assertEqual(b.checkpoint()[0][2].attempt, 0)

    def test_outer_lazy_pair_never_advances_for_initial_regular_and_recheck(self):
        calls = []

        def deferred():
            calls.append(1)
            yield results()
            yield [visible("a")]

        self.check_held(self.batch(observe=deferred), "AX_MISMATCH")
        for reuse in (False, True):
            b = self.batch(reuse_first=reuse)
            step = b.take(ax=True)
            if not reuse:
                step = b.advance(step, observe=lambda: replace(self.focus))
            self.assertIsNone(b.advance(step, observe=deferred))
            self.assertEqual(b.checkpoint()[0][0].reason, "AX_MISMATCH")
        self.assertFalse(calls)

    def test_day_reconciliation_never_turns_dropped_bindings_into_empty_coverage(self):
        from trading_system.coverage import reconcile_sources
        from trading_system.intake import EvidenceIndex

        t = "2000-01-01T00:00:00Z"
        index = EvidenceIndex((), cutoff=t, frozen_at=t, verified_bodies=(),
                              conflicts=(), authorized_sources=())
        tasks = [self.original, self.second]
        b = self.batch(*tasks, observe=lambda: (results(), [visible("a", version_ref="v1")]))
        local, _ = b.checkpoint()
        coverage = reconcile_sources(local, plan=tasks, approved=tasks, evidence=index,
                                     run_id="r", as_of=t, target_session=t[:10], list_version="v",
                                     coverage_windows=[dict(start_at=t, end_at=t, scope="u")],
                                     registrations={}, scans={})
        self.assertFalse(coverage.complete)
        self.assertTrue({"DISCOVERY_REQUIRED", "BINDING_REQUIRED", "NOT_ATTEMPTED"}
                        <= set(coverage.blockers))

    def test_scan_timing_excludes_prior_and_unchanged_on_report(self):
        def observe():
            self.now += 2
            return results(), [visible("a")]

        def approval(positions):
            self.now += 3
            return [self.original]
        b = self.batch(replace(self.original, screen_ref=None), observe=observe, bindings=approval)
        info = b.checkpoint()[1]["discovery"]
        self.assertEqual((info["prior_elapsed_seconds"], info["scan_seconds"],
                          info["binding_seconds"]), (10, 2, 3))
        self.now += 8
        self.assertEqual(b.checkpoint()[1]["discovery"], info)

    def test_retry_after_verified_loading_is_an_ordinary_query(self):
        b = self.batch()
        step = b.take(ax=True)
        self.assertEqual(step.stage, "recheck")
        b.fail(step, "LOADING", observe=results)
        second = b.take(ax=True)
        self.assertEqual((second.stage, second.attempt), ("query", 2))
        b.advance(second, observe=lambda: replace(self.focus, query="wrong"))
        rows, report = b.checkpoint()
        self.assertEqual((rows[0].attempt, rows[0].state), (2, "gap"))
        self.assertEqual(report["timing"]["retries_executed"], 1)
