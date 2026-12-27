"""Anonymous numerical history supplies the panel boundary. All subsequent joins use the local app."""
from contextlib import closing
from copy import deepcopy
from math import log
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import instant
from trading_system.runtime import approved_view, approved_training, approved_candidates, gate_handoff
from trading_system.runtime.book import Book
from trading_system.runtime.engine import Engine
from trading_system.runtime.outcomes import bind

if __package__:
    from .test_approved_candidates import panel_data, learning, sf
    from .test_conditional_gate import package, deliver
else:
    from test_approved_candidates import panel_data, learning, sf
    from test_conditional_gate import package, deliver

DAY = sf.DAY
FRIDAY = "2026-03-27"
TICKERS = sf.SETTINGS
CONTROLS = dict(execution=["venues", "fills"], best_quotes=["quotes", "feed"])
F = ["spread_bps"]


def panels(calendar):
    """The anonymous March M3 clock has only 309 trading days. Four earlier
    numerical observations are local arithmetic fixtures and never app receipts."""
    earlier = [
        dict(session_date=d, open_at=d + "T09:30:00-05:00", close_at=d + "T16:00:00-05:00")
        for d in ("2024-12-26", "2024-12-27", "2024-12-30", "2024-12-31")
    ]
    days, panel, _ = panel_data(sessions=[*earlier, *calendar])
    assert next(reversed(days)) == FRIDAY
    # A range-state exposure in training makes the actual March card use
    # a non-unit entry, distinct from the fixed-gate control.
    from trading_system.runtime.signal_kernel import probabilities

    example = panel[list(days)[88]][1]
    example["card"]["regime"] = dict(trend=0.2, range=0.7, event=0.1)
    example.update(key="range_bound", probs=probabilities(example["card"]))
    for d, ps in panel.items():
        for p in ps:
            p["z"]["spread_bps"] = p["z"].pop("x")
            row = p["row"]
            f = row["features"]
            tape = row["execution"]
            f["scope"][:3] = ["AA", "MB", "SC"]
            for r in (tape, *tape["costs"], *tape["samples"]):
                r["instrument_id"] = "AA"
            tape.update(
                forecast_id=bind([d, p["slot"]]),
                opening_pin=bind(d),
                minute_ref=bind(p["slot"]),
                issued_at=f["available_at"],
                venue_scope="venues",
                source_ref="fills",
            )
            f["quality"].update(
                approved_execution=bind(tape),
                cost_receipt=dict(digest=bind([tape["costs"], tape["samples"]])),
            )
    return days, panel, {d: bind(["test panel", d]) for d in days}


def history(b):
    """Register the original proposal by its real checkpoint before the six testing folds."""
    assert b.mode == "fixture"
    b.select("2025-12-23T00:00:00-05:00", **TICKERS)
    e = Engine(b, "2025-12-23", DAY)
    original = learning.evidence("gate_lookup")
    e.feed.put(dict(kind="learning", record=original, fixture=True, available_at=original["verified_at"]))
    task = next(t for t in e.tasks("2025-12-23", TICKERS) if t.name == "prepare" and t.part == "v1")
    e.execute(task)
    root = sf.original(0, "current")[0]
    base = dict(
        settings=TICKERS,
        rule_version=root["model"]["rule_version"],
        feeds=root["factor_review"]["feeds"],
        controls=CONTROLS,
        model_digest=root["verified_digest"],
        frozen_model=dict.fromkeys(("normal", "news"), ["validated_unit_fallback", 1]),
    )
    days, panel, versions = panels(e.calendar)
    now = task.when.isoformat()

    def register():
        before = {d: v for d, v in days.items() if d <= "2025-12-23"}
        state = approved_candidates.register(e, base, F, now, before)
        note = dict(conditional_candidate=state)
        b.send(approved_candidates.TRAINING, b.job, dict(note, version=bind(note)))

    b.once("fixture/registration", now, register)
    at = sf.et(FRIDAY, "23:59")

    def fit():
        state = approved_candidates.register(e, base, F, at.isoformat(), days)
        plan = approved_candidates.scope_trial(state, days, versions, True)
        stats = approved_training._learn(
            panel, days, F, TICKERS, instant(at.isoformat()), True, registered=True, forward=plan
        )
        note = dict(
            symbol="AA",
            settings=bind(TICKERS),
            source_day=FRIDAY,
            at=b.at,
            cutoff=at.isoformat(),
            model=base["model_digest"],
            decision="RETAIN",
            revision="friday",
            weekly=True,
            target="2026-03-30",
            factors=F,
            panels=versions,
            **stats
        )
        approved_candidates.finish(b, state, note, stats, days, panel, versions, plan)
        assert state["status"] == "REVIEW_REQUIRED", state["reasons"]
        b.send(approved_candidates.TRAINING, b.job, dict(note, version=bind(note)))

    b.once("fixture/weekly", at.isoformat(), fit)
    note = b.read(approved_candidates.TRAINING, "fixture/weekly")
    key = note["conditional_candidate"]["submission"]
    draft, _ = gate_handoff._trial(b, key, at.isoformat())
    return draft, panel, versions


def reviewed(draft, *, change=None):
    """Independent party's test contract. No corresponding writer exists in the service."""

    def prepare(m):
        tr, r = m["model"], m["factor_review"]
        ev = r["evaluation"]
        r["family"] = deepcopy(draft["family"])
        r["training_end"] = sf.et(FRIDAY, "16:00").isoformat()
        trial = draft["trial"]
        ev.update(
            window_start=trial["first"],
            window_end=trial["last"],
            family_id=r["family"]["family_id"],
            test_count=sum(v["status"] == "MEASURED" for v in r["family"]["reports"].values()),
            model_version="sample/gate",
        )
        tr.update(deepcopy(draft["bindings"]), candidate_model_version=ev["model_version"])
        tr["task"]["comparison_ref"] = approved_candidates.PREFIX + bind(draft)
        m["gate_evidence"][m["gate_evidence"].index("g")] = tr["g_diagnostics_ref"]
        scores = trial["comparisons"]
        for key, ref in r["family"]["comparison_ids"].items():
            score = scores[ref.split("/")[1]]
            row = ev["controls"][key]
            if key == "ofi_only":
                row = row["result"]
            row.update(
                {k: score[k] for k in ("t", "paired_sessions", "q_adjusted", "p_raw")},
                mean_log_score_delta_nats_day=score["mean"],
            )
        ev["net_return"].update(
            net_bps_per_day=scores["net"]["mean"],
            p_negative=1 - scores["net"]["p_raw"],
            pressure_75_bps_per_day=scores["stress"]["mean"],
        )
        if change:
            change(m)

    return package(table=deepcopy(draft["fit"]["gate"]), mutate=prepare)


def activate(b, m):
    with patch.object(sf, "original", return_value=(m, None, None)):
        s = sf.Sample(b, event="current", alter=dict(controls=CONTROLS))
    return s, s.activate()


class Acceptance(TestCase):
    def test_reviewer_matches_then_opening_first_issue_reload_and_label(self):
        with TemporaryDirectory() as tmp, closing(Book(Path(tmp).resolve() / "fixture", "fixture")) as b:
            draft, ps, versions = history(b)
            submitted = b.read(approved_candidates.TRAINING, "fixture/weekly")
            self.assertEqual(submitted["decision"], "RETAIN")
            self.assertEqual(submitted["conditional_candidate"]["status"], "REVIEW_REQUIRED")
            m = reviewed(draft)
            with patch.object(approved_training, "_panels", return_value=(ps, versions, {})):
                s, day = activate(b, m)
                self.assertTrue(day["slot_ready"], day["gaps"])
                entry = day["gate_links"][m["verified_digest"]]
                self.assertEqual(entry["submission"], bind(draft))
                before = approved_view.project(b, sf.et(DAY, "09:31").isoformat(), symbol="AA", day=DAY)
                self.assertIsNone(before["gate_adoptions"][0]["first"])
                first = deliver(s, m, 0)
                self.assertEqual(first["forecast"]["kind"], "PREDICTION", first["forecast"])
                s.reopen(b)
                second = deliver(s, m, 3)
                self.assertEqual(second["forecast"]["kind"], "PREDICTION", second["forecast"])
            r = approved_view.project(b, sf.et(DAY, "09:39").isoformat(), symbol="AA", day=DAY, slot=0)
            self.assertEqual(r["issue"]["forecast"]["forecast_id"], first["forecast"]["forecast_id"])
            used = r["gate_adoptions"][0]
            self.assertEqual(used["first"]["forecast_id"], first["forecast"]["forecast_id"])
            self.assertEqual(used["first"]["model_digest"], entry["model_digest"])
            self.assertEqual(entry["base"], submitted["model"])
            self.assertNotEqual(entry["model_digest"], entry["base"])
            times = [instant(entry[k]) for k in ("submitted_at", "fit_at", "reviewed_at", "approved_at")]
            times.append(instant(used["first"]["issued_at"]))
            times.append(instant(r["label"]["available_at"]))
            self.assertTrue(all(earlier < later for earlier, later in zip(times, times[1:])))
            self.assertEqual(b.read(approved_candidates.TRAINING, "fixture/weekly"), submitted)
            self.assertEqual(used["first"]["g"], first["forecast"]["g"])
            self.assertEqual(first["forecast"]["g"], draft["fit"]["gate"]["range_bound"])
            self.assertNotEqual(first["forecast"]["g"], 1)
            self.assertEqual(used["day"], DAY)
            self.assertEqual(used["version"], m["model"]["candidate_model_version"])
            self.assertEqual(used["prior_card_id"], first["features"]["prior_card_id"])
            self.assertIn(bind(draft), first["envelope"]["input_snapshot_refs"])
            actual = 10000 * log(102.6 / 102)
            self.assertAlmostEqual(r["label"]["error_bps"], actual - first["forecast"]["r_hat_bps"])
            self.assertEqual(b.verify()["pending"], 0)

    def test_same_model_name_but_other_coefficients_cannot_claim_the_packet(self):
        with TemporaryDirectory() as tmp, closing(Book(Path(tmp).resolve() / "fixture", "fixture")) as b:
            draft, ps, versions = history(b)

            def wrong(m):
                m["model"]["coefficients"]["event"][0]["weight_bps"] += 0.01

            m = reviewed(draft, change=wrong)
            with patch.object(approved_training, "_panels", return_value=(ps, versions, {})):
                s, day = activate(b, m)
            self.assertEqual(day["gaps"], ["GATE_FIT_CHANGED"])
            self.assertTrue(day["issued"])
            self.assertFalse(day["slot_ready"])
            self.assertNotIn("gate_links", day)
            self.assertEqual(s.slot(0)["forecast"]["kind"], "NO_PREDICTION")
            x = approved_view.project(b, sf.et(DAY, "09:39").isoformat(), symbol="AA", day=DAY)
            self.assertEqual(x["uses"], 0)
            self.assertTrue(x["daily"]["prior"])
            self.assertNotIn("gate_adoptions", x)

    def test_review_cannot_claim_training_data_from_after_the_packet_cutoff(self):
        with TemporaryDirectory() as tmp, closing(Book(Path(tmp).resolve() / "fixture", "fixture")) as b:
            draft, _, _ = history(b)

            def wrong(m):
                m["factor_review"]["training_end"] = sf.et(FRIDAY, "23:59:01").isoformat()

            _, day = activate(b, reviewed(draft, change=wrong))
            self.assertTrue(day["issued"])
            self.assertFalse(day["slot_ready"])
            self.assertEqual(day["gaps"], ["GATE_LINK_CLOCK"])

    def test_missing_original_daily_panels_do_not_pass_even_with_a_matching_review(self):
        with TemporaryDirectory() as tmp, closing(Book(Path(tmp).resolve() / "fixture", "fixture")) as b:
            draft, _, _ = history(b)
            _, day = activate(b, reviewed(draft))
            self.assertTrue(day["issued"])
            self.assertFalse(day["slot_ready"])
            self.assertEqual(day["gaps"], ["GATE_PANEL_WITHDRAWN"])

    def test_no_retired_origin_can_issue_and_a_later_notice_never_changes_the_old_forecast(self):
        with TemporaryDirectory() as tmp, closing(Book(Path(tmp).resolve() / "fixture", "fixture")) as b:
            draft, ps, versions = history(b)
            m = reviewed(draft)
            with patch.object(approved_training, "_panels", return_value=(ps, versions, {})):
                s, day = activate(b, m)
            self.assertTrue(day["slot_ready"], day["gaps"])
            first = deliver(s, m, 0)
            now = sf.et(DAY, "09:32:20").isoformat()
            notice = dict(
                kind="edition_notice",
                retired_papers=[bind(learning.evidence("gate_lookup"))],
                available_at=now,
            )
            s.e.feed.put(dict(kind="news", record=notice, fixture=True, available_at=now))
            self.assertEqual(approved_view.current(b, now, enabled=True)["gaps"], ["GATE_SOURCE_RETIRED"])
            held = deliver(s, m, 1)
            self.assertIn("GATE_SOURCE_RETIRED", held["forecast"]["reason_codes"])
            earlier = approved_view.project(b, sf.et(DAY, "09:35").isoformat(), symbol="AA", day=DAY)
            self.assertEqual(earlier["uses"], 1)
            self.assertEqual(
                earlier["gate_adoptions"][0]["first"]["forecast_id"], first["forecast"]["forecast_id"]
            )
            self.assertEqual(b.verify()["pending"], 0)

    def test_source_retraction_crossed_during_final_check_vetoes_through_the_issue_clock(self):
        from datetime import timedelta
        from trading_system.runtime import approved_source, restrictions

        for step, delay in (("confirmation", 1), ("stamp", 2), ("stamp", 3)):
            with self.subTest(step=step, delay=delay), TemporaryDirectory() as tmp, closing(
                Book(Path(tmp).resolve() / "fixture", "fixture")
            ) as b:
                draft, ps, versions = history(b)
                m = reviewed(draft)
                with patch.object(approved_training, "_panels", return_value=(ps, versions, {})):
                    s, day = activate(b, m)
                self.assertTrue(day["slot_ready"], day["gaps"])
                start = s.jobs["slot", "0"].when
                now = [start]
                retired = (start + timedelta(milliseconds=delay)).isoformat()
                notice = dict(
                    kind="edition_notice",
                    retired_papers=[bind(learning.evidence("gate_lookup"))],
                    available_at=retired,
                )
                s.e.feed.put(dict(kind="news", record=notice, fixture=True, available_at=retired))
                s.e.clock = lambda: now[0]
                owner, name = (
                    (approved_source, "confirm_slot")
                    if step == "confirmation"
                    else (restrictions, "next_veto_clock")
                )
                original = getattr(owner, name)

                def shift(*args, **kwargs):
                    value = original(*args, **kwargs)
                    now[0] = start + timedelta(milliseconds=2)
                    return value

                with patch.object(owner, name, side_effect=shift):
                    item = deliver(s, m, 0)
                self.assertEqual(instant(item["at"]), now[0])
                view = approved_view.project(
                    b, max(retired, item["at"], key=instant), symbol="AA", day=DAY, slot=0
                )
                if delay <= 2:
                    self.assertIn("GATE_SOURCE_RETIRED", item["forecast"]["reason_codes"])
                    self.assertEqual(view["uses"], 0)
                    self.assertIsNone(view["gate_adoptions"][0]["first"])
                else:
                    self.assertEqual(item["forecast"]["kind"], "PREDICTION")
                    self.assertEqual(view["uses"], 1)
                    self.assertEqual(
                        approved_view.current(b, retired, enabled=True)["gaps"], ["GATE_SOURCE_RETIRED"]
                    )

    def test_an_orphan_reference_rejects_before_loading(self):
        with TemporaryDirectory() as tmp, closing(Book(Path(tmp).resolve() / "fixture", "fixture")) as b:

            def bad(m):
                m["model"]["task"]["comparison_ref"] = approved_candidates.PREFIX + bind("missing")

            _, day = activate(b, package(mutate=bad))
            self.assertTrue(day["issued"])
            self.assertFalse(day["slot_ready"])
            self.assertEqual(day["gaps"], ["GATE_ORIGIN"])
