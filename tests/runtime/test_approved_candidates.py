"""Only anonymous engineering cases. Numerical panels are deliberately compact."""
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system.core import instant
from trading_system.runtime import approved_candidates as candidates, approved_training as train
from trading_system.runtime import approved_view, signal_training
from trading_system.runtime.book import Book, selection
from trading_system.runtime.outcomes import bind
from trading_system.runtime.signal_kernel import probabilities
from trading_system.trading_clock import calendar_rows

if __package__:
    from .test_signal_review import example
    from .test_conditional_gate import sf, learning, DAY
else:
    from test_signal_review import example
    from test_conditional_gate import sf, learning, DAY


def panel_data(minor=0.036, count=313, adjust=False, *, sessions=None):
    schedule = sessions or calendar_rows(
        date(2025, 1, 1), date(2026, 12, 1), available_at="2024-12-31T00:00:00Z"
    )
    days = {s["session_date"]: s for s in [r for r in schedule if r["open_at"]][:count]}
    panel = {}
    for j, (d, s) in enumerate(days.items()):
        first = example(d, s, j)
        del first["z"]["ofi"]
        first["row"]["features"]["ofi_mode"] = "MISSING"
        p = example(d, s, j, index=1)
        p.update(comparison_mode="TRUE_OFI", comparison_ref=d + "/1")
        p["card"].update(mu_id=85, regime=dict(trend=0.7, range=0.2, event=0.1))
        p.update(realized=85.0, probs=probabilities(p["card"]), key="trend_strong")
        p["z"]["x"] = (1 if j % 2 else -1) * (0.38 if j % 3 else minor)
        if adjust and j >= 253:
            p["y"] *= -1
        panel[d] = [first, p]
    now = instant(list(days.values())[-1]["close_at"]) + timedelta(hours=6)
    return days, panel, now


def source_run(b):
    s = sf.Sample(b, event="current")
    d = s.activate()
    assert d["slot_ready"], d["gaps"]
    for i in (0, 3):
        s.deliver(i)
        assert s.slot(i)["forecast"]["kind"] == "PREDICTION"
    s.e.execute(s.jobs["review", ""])
    evidence = learning.evidence("gate_lookup")
    s.e.feed.put(
        dict(kind="learning", record=evidence, fixture=True, available_at=evidence["verified_at"])
    )
    task = s.jobs["prepare", "v1"]
    s.e.execute(task)
    return s, d, task


def numerical(b, *, count=313, adjust=False, missing=False, after=252, today=True):
    days, panel, now = panel_data(count=count, adjust=adjust)
    settings = selection("TEST", "MKT", "SEC")
    if missing:
        panel[next(reversed(days))][1]["row"].pop("execution")
    state = dict(
        status="PENDING",
        origin=dict(card_ref=bind("fixture-only")),
        series=bind("compact-only"),
        parameters=signal_training.parameters(settings),
        after_day=list(days)[after],
    )
    versions = {d: bind(["compact", d]) for d in days}
    plan = candidates.scope_trial(state, days, versions, today)
    stats = train._learn(panel, days, ["x"], settings, now, today, registered=True, forward=plan)
    note = dict(
        symbol="TEST",
        settings=bind(settings),
        at=now.isoformat(),
        cutoff=now.isoformat(),
        source_day=next(reversed(days)),
        target=days[next(reversed(days))]["next_session"],
        model=bind("compact-model"),
        factors=["x"],
        decision="RETAIN",
    )
    b.once(
        "training/fixture",
        note["at"],
        lambda: candidates.finish(b, state, note, stats, days, panel, versions, plan),
    )
    return state, note, stats, days, versions


class Continuity(TestCase):
    def test_original_proposal_and_passive_night_survive_reload_and_dedup(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve() / "fixture"
            with closing(Book(root, "fixture")) as b:
                s, day, job = source_run(b)
                n = b.read(candidates.TRAINING, job.key)
                state = n["conditional_candidate"]
                card = b.read("learning", job.key)["cards"][0]
                self.assertEqual(state["origin"]["card"], card)
                self.assertEqual(state["registered_model"], day["model_digest"])
                self.assertEqual((state["status"], state["fresh_sessions"]), ("PENDING", 0))
                self.assertEqual(n["decision"], "RETAIN")
                self.assertFalse(n["trials"])
                counts = b.verify()
                s.e.execute(job)
                self.assertEqual(counts, b.verify())
            with closing(Book(root, "fixture")) as b:
                s.reopen(b)
                later = (job.when + timedelta(days=1)).isoformat()
                x = approved_view.project(b, later, symbol="AA", day=DAY, slot=0)
                self.assertEqual(x["training"][0]["conditional_candidate"], state)
                days, _ = signal_training.schedule(s.e.calendar, later)
                with self.subTest("same source with no new learning"):

                    def recover():
                        self.assertIsNone(b.read("learning", "quiet"))
                        new = candidates.register(s.e, day, ["spread_bps"], later, days)
                        self.assertEqual(new, state)
                        self.assertIsNone(candidates.scope_trial(new, days, {}, False))
                        # The proposal carries over, the branch eligibility never does.
                        changed = dict(day, rule_version="changed")
                        other = candidates.register(s.e, changed, ["spread_bps"], later, days)
                        self.assertNotEqual(other["series"], state["series"])
                        self.assertGreater(other["after_day"], state["after_day"])

                    b.once("quiet", later, recover)
                self.assertEqual(b.verify()["pending"], 0)

    def test_return_to_unit_gate_starts_fresh_after_last_exclusion(self):
        with TemporaryDirectory() as temp, closing(
            Book(Path(temp).resolve() / "fixture", "fixture")
        ) as b:
            s, day, job = source_run(b)
            previous = b.read(candidates.TRAINING, job.key)
            active = dict(
                day,
                model_digest=bind("conditional"),
                frozen_model=dict(day["frozen_model"], normal=["range_bound", 0.8]),
            )
            resumed = None
            for i, now in enumerate((active, day, day), 1):
                at = (job.when + timedelta(days=i)).isoformat()
                days, _ = signal_training.schedule(s.e.calendar, at)

                def update():
                    state = candidates.register(s.e, now, ["spread_bps"], at, days)
                    self.assertEqual(state["status"], "EXCLUDED" if i == 1 else "PENDING")
                    self.assertIsNone(candidates.scope_trial(state, days, {}, True))
                    note = dict(conditional_candidate=state)
                    b.send(candidates.TRAINING, b.job, dict(note, version=bind(note)))

                b.once("return/" + str(i), at, update)
                new = b.read(candidates.TRAINING, "return/" + str(i))["conditional_candidate"]
                self.assertEqual(new["origin"], previous["conditional_candidate"]["origin"])
                if i == 2:
                    resumed = new
                    self.assertEqual(new["registered_model"], day["model_digest"])
                    self.assertEqual(new["after_day"], next(reversed(days)))
                    self.assertNotIn("submission", new)
                if i == 3:
                    self.assertEqual(new, resumed)
            self.assertEqual(b.verify()["pending"], 0)

    def test_retired_paper_removes_only_future_eligibility(self):
        with TemporaryDirectory() as temp, closing(
            Book(Path(temp).resolve() / "fixture", "fixture")
        ) as b:
            s, day, job = source_run(b)
            first = b.read(candidates.TRAINING, job.key)
            after = (job.when + timedelta(days=1)).isoformat()
            notice = dict(
                kind="edition_notice",
                retired_papers=[bind(learning.evidence("gate_lookup"))],
                available_at=after,
            )
            s.e.feed.put(dict(kind="news", record=notice, fixture=True, available_at=after))
            days, _ = signal_training.schedule(s.e.calendar, after)

            def inspect():
                new = candidates.register(s.e, day, ["spread_bps"], after, days)
                self.assertEqual((new["status"], new["reasons"]), ("WITHDRAWN", ["GATE_SOURCE_RETIRED"]))
                self.assertEqual(first["conditional_candidate"]["origin"], new["origin"])
                self.assertIsNone(candidates.scope_trial(new, days, {}, True))

            b.once("withdrawal", after, inspect)
            self.assertEqual(b.read(candidates.TRAINING, job.key), first)
            self.assertEqual(first["conditional_candidate"]["status"], "PENDING")
            self.assertEqual(b.verify()["pending"], 0)

    def test_fresh_single_change_crosses_all_controls_and_only_creates_a_review_package(self):
        with TemporaryDirectory() as temp, closing(
            Book(Path(temp).resolve() / "fixture", "fixture")
        ) as b:
            state, note, stats, days, versions = numerical(b)
            self.assertEqual(state["status"], "REVIEW_REQUIRED", state)
            self.assertEqual(note["decision"], "RETAIN")
            key = state["submission"]
            draft = b.read(candidates.DRAFT, key)
            self.assertEqual(bind(draft), key)
            self.assertEqual(draft["trial"]["common_sessions"], 60)
            self.assertEqual(draft["trial"]["first"], list(days)[253])
            self.assertEqual(draft["fit_days"], list(days)[-253:-1])
            self.assertEqual(draft["fit"]["observations"], 252)
            self.assertNotEqual(draft["fit"]["observations"], stats["study"]["observations"])
            self.assertEqual(len(draft["family"]["hypotheses"]), 16)
            self.assertTrue(all(r["passed"] for r in draft["trial"]["comparisons"].values()))
            self.assertEqual(state["table_ref"], bind(draft["fit"]["gate"]))
            self.assertEqual(draft["day_credit"], 0)
            self.assertFalse(draft["orders"] or draft["production"])
            self.assertIsNone(candidates.scope_trial(state, days, versions, True))
            self.assertEqual(b.verify()["pending"], 0)

    def test_withdrawn_supplements_cannot_keep_a_submission_alive_or_reopen_the_test(self):
        from copy import deepcopy

        with TemporaryDirectory() as temp, closing(
            Book(Path(temp).resolve() / "fixture", "fixture")
        ) as b:
            state, _, _, days, versions = numerical(b)
            key = state["submission"]
            draft = b.read(candidates.DRAFT, key)
            _, base, now = panel_data()
            last = next(reversed(days))
            for i, kind in enumerate(("intact", "cost", "ofi", "execution", "replacement", "panel"), 1):
                with self.subTest(kind=kind):
                    panel = deepcopy(base)
                    active = versions.copy()
                    point = panel[last][1]
                    if kind == "cost":
                        point["cost"] = point["row"]["features"]["quality"]["cost_receipt"] = None
                        point["row"].pop("execution")
                    if kind == "ofi":
                        point["z"].pop("ofi")
                        point.pop("comparison_ref")
                    if kind == "execution":
                        point["row"].pop("execution")
                    if kind == "replacement":
                        point["row"]["execution"]["verified_ref"] = "new"
                    if kind == "panel":
                        active.pop(last)
                        panel[last] = []
                    note = dict(at=(now + timedelta(days=i)).isoformat())
                    current = deepcopy(state)
                    b.once(
                        "later/" + kind,
                        note["at"],
                        lambda: candidates.finish(b, current, note, {}, days, panel, active, None),
                    )
                    self.assertEqual(
                        current["status"], "REVIEW_REQUIRED" if kind == "intact" else "WITHDRAWN"
                    )
                    self.assertEqual(current["after_day"], last)
                    self.assertIsNone(candidates.scope_trial(current, days, active, True))
            self.assertEqual(b.read(candidates.DRAFT, key), draft)
            self.assertEqual(b.verify()["pending"], 0)

    def test_unused_embargo_or_fit_only_cost_is_not_a_holdout_withdrawal(self):
        with TemporaryDirectory() as temp, closing(
            Book(Path(temp).resolve() / "fixture", "fixture")
        ) as b:
            state, _, stats, days, versions = numerical(b, count=318)
            draft = b.read(candidates.DRAFT, state["submission"])
            self.assertNotIn(next(reversed(days)), draft["panels"])
            self.assertEqual(sum(bool(v) for v in draft["used_windows"].values()), 60)
            _, panel, _ = panel_data(count=318)
            for d in (list(days)[-1], list(days)[-2], list(days)[0]):
                panel[d][1]["cost"] = None
                panel[d][1]["row"].pop("execution")
            self.assertTrue(candidates.supported(draft, panel, versions))
            panel[list(days)[-2]][1]["z"].pop("ofi")
            self.assertFalse(candidates.supported(draft, panel, versions))
            self.assertFalse(candidates.supported(dict(draft, used_windows={}), panel, versions))

    def test_changing_execution_venue_keeps_prices_but_never_combines_thirty_plus_thirty(self):
        a, b = ["A", "first"], ["B", "second"]
        settings = selection("TEST", "MKT", "SEC")

        def scope(source):
            row = dict(settings=settings, rule_version="r", feeds={}, controls={"execution": source})
            return candidates.series(row, ["x"])

        self.assertNotEqual(scope(a), scope(b))
        days, panel, now = panel_data()
        for j, d in enumerate(days):
            p = panel[d][1]
            tape = p["row"]["execution"]
            f = p["row"]["features"]
            venue, source = a if j < 283 else b
            tape.update(
                issued_at=f["available_at"],
                forecast_id=bind(d),
                opening_pin=bind(["grant", venue, d]),
                minute_ref=bind(["m", d]),
                venue_scope=venue,
                source_ref=source,
            )
            f["quality"]["approved_execution"] = bind(tape)
        plan = dict(after_day=list(days)[252], through=next(reversed(days)), execution_scope=b)
        stats = train._learn(panel, days, ["x"], settings, now, True, registered=True, forward=plan)
        trial = stats["trials"][candidates.NAME]
        self.assertEqual(trial["common_sessions"], 30)
        self.assertEqual(trial["sessions"], 60)
        self.assertEqual(stats["train_days"], 252)
        self.assertIn("INSUFFICIENT_COMMON_OOS_DAYS", trial["reasons"])
        self.assertTrue(all("execution" in v[1]["row"] for v in panel.values()))

    def test_gate_recheck_uses_the_unit_comparison_but_cannot_relax_a_new_factor(self):
        from math import exp
        from trading_system.runtime import signal_checks

        days, panel, now = panel_data()
        settings = selection("TEST", "MKT", "SEC")
        names = ["x", "a", "b", "c"]
        for j, d in enumerate(days):
            p = panel[d][1]
            if 253 <= j < 263 and j % 3:
                p["y"] = -5.15 if j % 2 else 5.15
                p["row"]["execution"]["points"][1]["adjusted_price"] = 100 * exp(p["y"] / 10000)
            for k, factor in enumerate(names[1:]):
                panel[d][0]["z"][factor] = 0
                p["z"][factor] = 0.000001 * ((j + k) % 5 - 2)
        plan = dict(after_day=list(days)[252], through=next(reversed(days)))
        stats = train._learn(panel, days, names, settings, now, True, registered=True, forward=plan)
        tested = stats["trials"][candidates.NAME]
        check = tested["comparisons"]["without"]
        self.assertGreater(check["t"], 2)
        self.assertLess(check["t"], 3)
        self.assertGreaterEqual(check["q_adjusted"], 0.1)
        self.assertEqual(check, tested["comparisons"]["unit_gate"])
        self.assertEqual(tested["reasons"], [])
        reports = candidates._family("test", stats["trials"], stats["family"])["reports"]
        # A name alone can never turn forward selection into a g-only review.
        detail = dict(
            daily={d: {k: 1 for k in signal_checks.GAINS} for d in list(days)[-60:]},
            gated=True,
            observed={},
            folds=[],
        )
        new = dict(before=names[:-1], after=names, base_gate=False, gate=True)
        strict = signal_checks._classify(candidates.NAME, reports, stats["family"], detail, new)
        self.assertIn("WITHOUT_DID_NOT_PASS", strict["reasons"])

    def test_bad_forward_results_are_rejected_and_the_same_holdout_is_not_reused(self):
        with TemporaryDirectory() as temp, closing(
            Book(Path(temp).resolve() / "fixture", "fixture")
        ) as b:
            state, note, _, days, versions = numerical(b, adjust=True)
            self.assertEqual(state["status"], "REJECTED", state)
            self.assertIn("UNIT_GATE_DID_NOT_PASS", state["reasons"])
            self.assertEqual(state["after_day"], next(reversed(days)))
            self.assertFalse(list(b.rows(candidates.DRAFT, note["at"])))
            self.assertIsNone(candidates.scope_trial(state, days, versions, True))

    def test_missing_execution_cannot_promote_and_consumes_the_complete_test_block(self):
        with TemporaryDirectory() as temp, closing(
            Book(Path(temp).resolve() / "fixture", "fixture")
        ) as b:
            state, note, _, days, versions = numerical(b, missing=True)
            self.assertEqual(state["last_test"]["common"], 59)
            self.assertEqual(state["status"], "WAITING")
            self.assertEqual(state["fresh_sessions"], 0)
            self.assertIsNone(candidates.scope_trial(state, days, versions, True))
            self.assertEqual(state["fresh_sessions"], 0)
            self.assertFalse(list(b.rows(candidates.DRAFT, note["at"])))

    def test_only_full_future_folds_can_be_used(self):
        for kwargs in (dict(after=253), dict(today=False), dict(count=312)):
            with self.subTest(options=kwargs), TemporaryDirectory() as temp, closing(
                Book(Path(temp).resolve() / "fixture", "fixture")
            ) as b:
                state, _, stats, _, _ = numerical(b, **kwargs)
                self.assertEqual(state["status"], "PENDING")
                self.assertNotIn("gate_lookup", stats["trials"])
                self.assertNotIn("submission", state)
