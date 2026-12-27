"""Isolated end-to-end checks of the extra accuracy tables. No approval or fitting."""
from copy import deepcopy
from math import log
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import canonical, digest
from trading_system.runtime import evaluation, learn, metrics, outcomes, result, signal_review
from trading_system.runtime.book import Book
from trading_system.runtime.engine import Engine
from test_application import FIRST, LAST, SETTINGS, fill
from test_learn import evidence
from test_recovery import stamp
from test_research_runtime import article


class Accuracy(TestCase):
    def fixture(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        book = Book(Path(temp.name) / "fixture", "fixture")
        self.addCleanup(book.close)
        book.select(stamp(), **SETTINGS)
        engine = Engine(book, FIRST, LAST)
        fill(engine, n=12)
        return book, engine

    def test_early_close_no_flow_missing_labels_and_original_export(self):
        book, engine = self.fixture()
        at = stamp(LAST, "17:00")
        engine.run(through=at)
        report = metrics.report(book, FIRST, LAST, at)
        result = report["accuracy"]
        self.assertEqual(evaluation.audit(book, report)["accuracy"], result)
        minute = result["six_minutes"]
        self.assertEqual([minute[k] for k in ("planned", "issued", "labeled", "paired")], [294, 6, 3, 0])
        trial = minute["drift_comparison"]
        self.assertEqual(trial["version"], "SV120-D1")
        self.assertEqual(trial["pairs"]["original"]["n"], 3)
        self.assertEqual(trial["pairs"]["original"]["days"], 1)
        daily_residual = result["close"]["residual_comparison"]
        self.assertEqual(daily_residual["issued"], 2)
        self.assertEqual(daily_residual["labeled"], 2)
        self.assertEqual(daily_residual["probability"]["pairs"]["original"]["n"], 2)
        residual = minute["residual_comparison"]
        self.assertEqual([residual[k] for k in ("planned", "issued", "labeled")], [294, 6, 3])
        self.assertEqual(residual["probability"]["pairs"]["original"]["n"], 3)
        self.assertEqual(residual["probability"]["pairs"]["d1"]["n"], 3)
        self.assertEqual(residual["probability"]["paired"], 0)
        self.assertEqual(residual["gated"], 0)
        self.assertNotIn("gated", daily_residual)
        window = minute["window_comparison"]
        self.assertEqual(window["version"], "SV136-W6")
        self.assertEqual(
            [
                window[k]
                for k in (
                    "planned",
                    "original_issued",
                    "previous_issued",
                    "issued",
                    "labeled",
                    "votes",
                    "probability_n",
                    "gated",
                )
            ],
            [294, 6, 6, 4, 1, 1, 1, 0],
        )
        self.assertEqual(window["days"][0]["gaps"], {"SHORT_WINDOW": 2})
        self.assertEqual(window["days"][1]["planned"], 192)
        self.assertIsNone(window["days"][1]["brier"]["alternative"])
        self.assertEqual(window["probability_days"], 1)
        y = book.recorded("slot", FIRST + "/2", at)["actual_bps"]
        slot = book.read("slot", FIRST + "/2")
        for name, field in (("residual", "residual_comparison"), ("alternative", "window_comparison")):
            saved = slot[field]
            self.assertAlmostEqual(window["brier"][name], (saved["p_up"] - int(y > 0)) ** 2)
            self.assertEqual(window["hits"][name], int((saved["mean_bps"] > 0) == (y > 0)))
        segment = result["close"]["segment_comparison"]
        self.assertEqual([segment[k] for k in ("issued", "labeled", "probability_n")], [2, 2, 2])
        self.assertEqual([r["day"] for r in segment["days"]], [FIRST, LAST])
        self.assertEqual(trial["paired"], 0)
        self.assertIsNone(trial["direction_stats"]["se"])
        self.assertEqual(minute["pairs"]["zero"]["n"], 3)
        self.assertEqual(minute["pairs"]["zero"]["days"], 1)
        self.assertIsNone(minute["pairs"]["zero"]["se"])
        self.assertIsNone(minute["pairs"]["ofi"]["delta"])
        self.assertIsNone(minute["common"]["model"]["direction"])
        self.assertEqual(report["counts"]["no_prediction"], 288)
        slices = minute["slices"]
        self.assertEqual(sum(slices[k]["planned"] for k in ("open", "middle", "close")), 294)
        self.assertEqual(slices["open"]["model"]["n"], 3)
        self.assertEqual(slices["close"]["model"]["n"], 0)
        self.assertEqual(slices["unknown"]["planned"], 294)
        for key in ("close", "up", "heat"):
            self.assertEqual(
                [result[key][k] for k in ("planned", "issued", "labeled", "paired")], [2] * 4
            )
        first, last = result["daily"]
        card = book.read("daily", FIRST)["card"]
        self.assertEqual(first["version"], card["version"])
        self.assertEqual(first["parameters"], card["day_slot"]["parameters"]["ref"])
        self.assertEqual(first["heat_samples"], 16)
        self.assertEqual(last["heat_samples"], 0)
        self.assertEqual(last["heat_all"], 16)
        # 210-minute day, then 390-minute day. The first volume is exceptional at its rate.
        self.assertTrue(first["hot"])
        self.assertFalse(last["hot"])
        loss = ((1 - first["heat"]) ** 2 + last["heat"] ** 2) / 2
        self.assertAlmostEqual(result["heat"]["model"]["brier"], loss)
        self.assertAlmostEqual(
            result["heat"]["pairs"]["pooled"]["delta"],
            ((1 - first["pooled"]) ** 2 + last["pooled"] ** 2) / 2 - loss,
        )
        self.assertAlmostEqual(
            result["close"]["mae_price"],
            sum(abs(d["actual_price"] - d["price"]) for d in (first, last)) / 2,
        )
        self.assertEqual(report["live_shadow_days"], 0)
        self.assertNotIn("accuracy", book.read("review", FIRST))
        old = dict(report)
        del old["accuracy"]
        self.assertEqual(evaluation.audit(book, old)["accuracy"], result)
        corrupt = deepcopy(report)
        corrupt["accuracy"]["heat"]["model"]["brier"] = 0
        with self.assertRaisesRegex(ValueError, "AUDIT_ACCURACY"):
            evaluation.audit(book, corrupt)
        text = "\n".join(evaluation._accuracy_tables(result))
        self.assertIn("未来六分钟 | 294 | 6 | 3 | 3 | 0", text)
        self.assertIn(first["version"][:12], text)
        self.assertIn("SV133-R1 | 294 | 6 | 3", text)
        self.assertIn("day-residual/1 | 2 | 2 | 2", text)
        self.assertIn("启用门控格数", text)
        self.assertIn("SV136-W6 同时点对照", text)
        self.assertIn("day-segments/1 同时点对照", text)
        self.assertIn("合计 | 294 | 6 / 6 / 4", text)

    def test_sealed_replay_readers_exclude_only_the_wrong_anchor(self):
        from math import sin
        from trading_system.runtime import desk, workspace
        from trading_system.runtime.clock import calendar, et
        from trading_system.runtime.inputs import names

        # Isolated anonymous inputs for two sessions. Only the first issue
        # uses a revised previous close that differs from the original print.
        def sources(feed, settings, at, **kwargs):
            sample = [r for r in calendar(FIRST, LAST) if r["close_at"] and r["session_date"] <= LAST][
                -36:
            ]
            with feed.book.transaction():
                for i, session in enumerate(sample):
                    for j, symbol in enumerate(names(SETTINGS)):
                        value = 70 + 2 * j + sin((0.5 + j) * i)
                        bar = dict(
                            kind="daily",
                            symbol=symbol,
                            day=session["session_date"],
                            open=value,
                            close=value + 0.1 * sin(i),
                            high=value + 0.2,
                            low=value - 0.2,
                            volume=1100 + i,
                            source="anonymous",
                            available_at=session["close_at"],
                            adjustment="adjusted",
                            adjustment_version="a1",
                        )
                        feed.put(bar)
                        if symbol == SETTINGS["symbol"] and bar["day"] == "2026-11-25":
                            feed.put(
                                dict(
                                    bar,
                                    available_at=stamp("2026-11-26", "15:12"),
                                    close=bar["close"] - 2,
                                    low=value - 2.2,
                                )
                            )
            return dict(daily=[], news=[], gaps=[])

        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve()
        run = "legacy"
        at = stamp(LAST, "17:00")
        with patch.object(workspace, "sources", side_effect=sources), patch.object(
            workspace,
            "initialization",
            return_value=dict(first=None, eligible_sessions=0, required_sessions=20, receipts={}),
        ), patch.object(outcomes, "close_anchor_mismatch", return_value=False):
            old = workspace.replay(home, run, settings=SETTINGS, start=FIRST, end=LAST, as_of=at)
            original = Path(evaluation.export(home, run)["file"])
        archive = original.parent
        preserved = {
            p: p.read_bytes()
            for p in (archive / "report.json", archive / "plan.json", original, home / "latest.json")
        }
        self.assertEqual(old["close"]["model"]["n"], 2)
        self.assertEqual(old["accuracy"]["close"]["labeled"], 1)
        saved = workspace.read_report(home)
        self.assertEqual(saved, old)
        with self.assertRaisesRegex(ValueError, "REPORT_CHANGED"):
            workspace.report_view(home, dict(saved, production=True))
        view = workspace.report_view(home, saved)
        self.assertEqual(view["original_report"], digest(canonical(old)))
        self.assertEqual(view["anchor_exclusions"], [FIRST])
        self.assertIsNone(view["days"][0]["actual_close"])
        self.assertIsNone(view["days"][0]["actual_on"])
        self.assertEqual(view["days"][-1], saved["days"][-1])
        for key, n in (("close", 1), ("overnight", 1), ("intraday", 2)):
            self.assertEqual(view[key]["model"]["n"], n)
            self.assertEqual(view["part1_review"]["targets"][key]["n"], n)
            self.assertEqual(view[key]["paired"]["zero"]["n"], n)
        self.assertEqual(view["six_minutes"], saved["six_minutes"])
        self.assertEqual(view["accuracy"]["heat"], saved["accuracy"]["heat"])
        book = Book(home / "fixture", "fixture")
        book.close()
        for params in ({"view": ["report"]}, {"run": [run]}, {"study": [desk.study_key(run)]}):
            page = desk.display(home, params, None, lambda: et(LAST, "17:00"), "fixture")
            self.assertEqual(page["report"], view)
        note = evaluation.export(home)
        self.assertEqual(note, evaluation.export(home, run))
        self.assertEqual(note["pairs"], dict(intraday=2, overnight=1, close=1, six_minutes=0))
        fresh = Path(note["file"])
        self.assertNotEqual(fresh.parent, archive)
        self.assertIn(FIRST + " 的隔夜和收盘评分", fresh.read_text())
        self.assertEqual(saved, workspace.read_report(home, run))
        self.assertEqual(saved, old)
        self.assertEqual(preserved, {p: p.read_bytes() for p in preserved})
        fresh.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "EVALUATION_CHANGED"):
            evaluation.export(home, run)

    def test_daily_same_scope_correction_keeps_price_heat_and_intraday_only(self):
        symbol = SETTINGS["symbol"]
        start, at = stamp(t="09:34:09"), stamp(t="13:01")
        for correction, legacy in ((0, False), (2, False), (-2, False), (2, True), (-2, True)):
            revised = bool(correction)
            with self.subTest(correction=correction, legacy=legacy):
                book, engine = self.fixture()
                previous = engine.feed.price(symbol, engine.dates[FIRST]["previous_session"], start)
                if revised:
                    engine.feed.put(
                        dict(
                            previous,
                            available_at=stamp("2026-11-26", "15:12"),
                            close=previous["close"] + correction,
                            high=previous["high"] + max(0, correction),
                            low=previous["low"] + min(0, correction),
                        )
                    )
                engine.run(through=start)
                issued = result.project(book, start, symbol=symbol, day=FIRST)
                trial = issued["residual_comparison"]
                self.assertIsNone(trial["forecast"]["error_bps"])

                def settle():
                    outcomes.settle_daily(book, engine.feed, engine.dates, at)

                if legacy:
                    # Emulate the older writer. The read and learning paths must
                    # protect this sealed row independently of the new writer.
                    with patch.object(outcomes, "close_anchor_mismatch", return_value=False):
                        book.once("close", at, settle)
                else:
                    book.once("close", at, settle)
                original = book.verify()
                label = book.recorded("daily", FIRST, at)
                self.assertEqual(
                    label.get("close_gap") == "CLOSE_ANCHOR_MISMATCH", revised and not legacy
                )
                self.assertEqual(label["close"] is None, revised and not legacy)
                self.assertEqual(label["on"] is None, revised and not legacy)
                view = result.project(book, at, symbol=symbol, day=FIRST)
                saved = metrics.report(book, FIRST, FIRST, at)
                report = saved["accuracy"]
                audited = evaluation.audit(book, saved)
                self.assertEqual(audited["accuracy"], report)
                line = saved["days"][0]
                self.assertEqual("CLOSE_ANCHOR_MISMATCH" in line["gaps"], revised)
                for key, field in (("id", "intraday"), ("on", "overnight"), ("close", "close")):
                    eligible = key == "id" or not revised
                    self.assertEqual(line["actual_" + key], label[key] if eligible else None)
                    self.assertEqual(saved[field]["model"]["n"], int(eligible))
                    self.assertEqual(audited["pairs"][field], int(eligible))
                    self.assertEqual(saved[field]["paired"]["zero"]["n"], int(eligible))
                errors = engine._errors(SETTINGS, at)
                self.assertEqual(view["status"], "mature")
                self.assertEqual(view["card_version"], issued["card_version"])
                self.assertEqual(view["residual_comparison"]["price"], trial["price"])
                actual = view["prices"]["session"]
                self.assertEqual(view["prices"]["previous"]["close"], previous["close"])
                self.assertEqual(view["closing"]["inputs"][FIRST]["close"], actual["close"])
                self.assertEqual(view["day_outcome"]["heat_brier"], label["day_slot"]["heat_brier"])
                self.assertEqual(report["heat"]["labeled"], 1)
                self.assertEqual(report["close"]["residual_comparison"]["labeled"], int(not revised))
                points = {x["target"]: x for x in view["points"]}
                realized = 1e4 * log(actual["close"] / actual["open"])
                self.assertAlmostEqual(points["intraday"]["actual_bps"], realized)
                self.assertAlmostEqual(errors["id"][0]["error"], points["intraday"]["model"]["error_bps"])
                segments = report["close"]["segment_comparison"]
                self.assertEqual(segments["labeled"], int(not revised))
                self.assertEqual(segments["probability_n"], int(not revised))
                next_trial = view["residual_comparison"]["alternative"]["forecast"]
                self.assertEqual(next_trial["error_bps"] is None, revised)
                candidate = view["residual_comparison"]["forecast"]
                self.assertEqual(candidate["mean_bps"], trial["forecast"]["mean_bps"])
                if revised:
                    self.assertEqual(view["close_gap"], "CLOSE_ANCHOR_MISMATCH")
                    self.assertEqual(report["daily"][0]["gap"], view["close_gap"])
                    self.assertEqual(view["card_previous_close"], previous["close"] + correction)
                    self.assertFalse({"up", "up_brier", "error_bps"} & set(view["day_outcome"]))
                    self.assertFalse(errors["on"] or errors["close"])
                    for key in ("overnight", "close"):
                        self.assertIsNone(points[key]["actual_bps"])
                        for p in (points[key]["model"], candidate, *points[key]["controls"]):
                            for k in ("error_bps", "absolute_error_bps", "log_score", "hit"):
                                self.assertIsNone(p[k])
                else:
                    y = 1e4 * log(actual["close"] / previous["close"])
                    self.assertAlmostEqual(candidate["error_bps"], y - candidate["mean_bps"])
                    self.assertAlmostEqual(
                        errors["close"][0]["error"], points["close"]["model"]["error_bps"]
                    )
                self.assertEqual(book.verify(), original)
                self.assertEqual(book.recorded("daily", FIRST, at), label)

    def test_gate_count_requires_a_rank_and_an_active_coefficient(self):
        on = dict(gate_branch="trend_weak", gate=1.2, mean_bps=0, g_equal_one=0)
        self.assertTrue(metrics._gate_active(on, dict(q_sigma=0)))
        self.assertFalse(metrics._gate_active(on, dict(q_sigma=None)))
        for off in (dict(gate=1), dict(gate_branch="unclassified"), dict(gate_branch="no_quantile")):
            self.assertFalse(metrics._gate_active(dict(on, **off), dict(q_sigma=0.3)))

    def test_audit_recounts_pending_issues_and_each_day_from_the_book(self):
        book, engine = self.fixture()
        at = stamp(t="09:44:09")
        engine.run(through=at)
        report = metrics.report(book, FIRST, FIRST, at)
        self.assertEqual([report["counts"][k] for k in ("checked", "issued", "labeled")], [7, 6, 3])
        self.assertEqual(evaluation.audit(book, report)["accuracy"], report["accuracy"])
        corrupt = deepcopy(report)
        corrupt["days"][0]["issued"] = corrupt["counts"]["issued"] = 3
        corrupt["accuracy"]["six_minutes"]["issued"] = 3
        with self.assertRaisesRegex(ValueError, "AUDIT_COUNTS"):
            evaluation.audit(book, corrupt)
        corrupt["counts"]["no_prediction"] = 4
        del corrupt["accuracy"]
        with self.assertRaisesRegex(ValueError, "AUDIT_COUNTS"):
            evaluation.audit(book, corrupt)

        corrupt = deepcopy(report)
        corrupt["days"][0]["residual_gated"] = 1
        with self.assertRaisesRegex(ValueError, "AUDIT_COUNTS"):
            evaluation.audit(book, corrupt)
        corrupt = deepcopy(report)
        corrupt["days"][0]["residual_issued"] = 3
        with self.assertRaisesRegex(ValueError, "AUDIT_COUNTS"):
            evaluation.audit(book, corrupt)

        for key in ("window_gated", "window_issued", "window_gaps"):
            corrupt = deepcopy(report)
            corrupt["days"][0][key] = 42
            with self.assertRaisesRegex(ValueError, "AUDIT_COUNTS"):
                evaluation.audit(book, corrupt)

        for field in report["counts"]:
            with self.subTest(field=field):
                corrupt = deepcopy(report)
                corrupt["counts"][field] += 1
                with self.assertRaisesRegex(ValueError, "AUDIT_COUNTS"):
                    evaluation.audit(book, corrupt)

        whole = metrics.report(book, FIRST, LAST, at)
        self.assertEqual(evaluation.audit(book, whole)["accuracy"], whole["accuracy"])
        whole["days"][0]["issued"] -= 1
        whole["days"][-1]["issued"] += 1
        with self.assertRaisesRegex(ValueError, "AUDIT_COUNTS"):
            evaluation.audit(book, whole)

    def test_audit_excludes_mature_labels_from_initialization(self):
        book, _ = self.fixture()
        engine = Engine(book, LAST, LAST, initialization=dict(first=FIRST, minute_from=FIRST))
        at = stamp(LAST, "09:32:09")
        engine.run(through=at)
        self.assertEqual(len(list(book.rows("slot", at, labeled=True))), 3)
        report = metrics.report(book, FIRST, LAST, at)
        self.assertTrue(report["days"][0]["initialization"])
        self.assertEqual(report["counts"]["sessions"], 1)
        verified = evaluation.audit(book, report)["accuracy"]
        self.assertEqual(verified["six_minutes"]["issued"], 1)
        self.assertEqual(verified["six_minutes"]["labeled"], 0)
        self.assertEqual(verified["close"]["labeled"], 0)

    def test_future_receipts_do_not_revise_prediction_or_score_prefix(self):
        def prefix(add_later):
            book, engine = self.fixture()
            at, later = stamp(t="09:42:08"), stamp(t="09:42:30")
            if add_later:
                bar = engine.feed.price("AAA", FIRST, at, end=stamp(t="09:32"))
                engine.feed.put(dict(bar, available_at=later, close=80, high=81))
                source = article(
                    symbols=["AAA"],
                    revision=2,
                    published_at=stamp(t="07:00"),
                    first_seen_at=stamp(t="07:01"),
                    body_seen_at=stamp(t="07:02"),
                    first_knowable_at=stamp(t="07:03"),
                    available_at=stamp(t="07:04"),
                )
                engine.feed.put(dict(kind="news", fixture=True, record=source, available_at=later))
                self.assertFalse(engine.feed.records("news", at))
                self.assertTrue(engine.feed.records("news", later))
            engine.run(through=at)
            report = metrics.report(book, FIRST, FIRST, at)
            result = evaluation.audit(book, report)["accuracy"]
            for key in ("close", "heat", "up"):
                self.assertEqual(result[key]["issued"], 1)
                self.assertEqual(result[key]["labeled"], 0)
                self.assertIsNone(result[key]["model"]["brier"])
            self.assertEqual(result["six_minutes"]["labeled"], 3)
            self.assertEqual(result["six_minutes"]["window_comparison"]["labeled"], 1)
            return (
                digest(
                    canonical(
                        [
                            book.read("slot", FIRST + "/0")["prediction"],
                            book.read("slot", FIRST + "/2")["window_comparison"],
                            book.read("daily", FIRST)["segment_comparison"],
                        ]
                    )
                ),
                result,
            )

        self.assertEqual(prefix(False), prefix(True))

    def test_only_same_issue_direction_votes_and_equal_day_brier(self):
        def packet(y, mu):
            return FIRST, y, dict(model=(1, 2), residual=(-1, 2), alternative=(mu, 2))

        points = [packet(0, 1), packet(1, 0), packet(-1, -1), (LAST, 1, packet(1, 1)[2])]
        lines = [
            dict(day=day, session="regular", planned=n, issued=n, window_issued=n, residual_issued=n)
            for day, n in [(FIRST, 3), (LAST, 1)]
        ]
        x = metrics._three_way(points, lines, version="SV136-W6")
        self.assertEqual([x[k] for k in ("flat", "neutral", "votes", "probability_n")], [1, 1, 2, 3])
        self.assertEqual(x["hits"], dict(model=1, residual=1, alternative=2))
        self.assertEqual(x["always_down"], 1)
        self.assertAlmostEqual(
            x["brier"]["alternative"], sum(r["brier"]["alternative"] for r in x["days"]) / 2
        )
        daily = metrics._three_way(
            [points[0]],
            [dict(lines[0], daily=True)],
            version="day-segments/1",
            activations={FIRST: (1, 1, {})},
            daily_up=[(FIRST, False, dict(model=0.6, residual=0.3, alternative=0.25))],
        )
        self.assertEqual((daily["votes"], daily["probability_n"]), (0, 1))
        self.assertEqual(daily["brier"]["alternative"], 0.25**2)

    def test_overlapping_slots_and_flow_proxy(self):
        def point(day, y, mode):
            receipt = dict(reference="ref", venue="test", version="1", source="fixture")
            row = dict(
                day=day,
                prediction=dict(ofi_mode=mode),
                features=dict(ofi_mode=mode, quality=dict(flow_receipt=receipt)),
            )
            return metrics.minute_point(row, y, 1, 1, dict(zero=(0, 1), ofi=(0, 1)))[1]

        rows = [point(FIRST, 1, "TRUE_OFI"), point(FIRST, 1, "PROXY"), point(LAST, -1, "TRUE_OFI")]
        info = metrics._comparison(rows, ("zero", "ofi"))
        self.assertEqual(info["paired"], 2)
        self.assertEqual(info["pairs"]["ofi"]["n"], 2)
        self.assertEqual(info["pairs"]["zero"]["n"], 3)
        # Daily differences +0.5 and -1.5, not three independent slots.
        self.assertAlmostEqual(info["pairs"]["zero"]["delta"], -0.5)
        self.assertAlmostEqual(info["pairs"]["zero"]["se"], 1.0)
        self.assertEqual(info["common"]["model"]["direction"], 0.5)
        self.assertIsNone(info["common"]["zero"]["direction"])

    def test_renaming_and_reordering_a_seen_candidate_does_not_reopen_validation(self):
        at = stamp(LAST, "17:00")
        card = learn._card(evidence(), [FIRST], at, {})
        renamed = dict(card, candidate_id="different")
        reordered = dict(reversed(list(card.items())))
        valid, rejected = learn.review_candidates([renamed, reordered], [FIRST], at, {})
        self.assertEqual(valid, [card])
        self.assertEqual(rejected[0]["status"], "REJECTED")
        state = dict(
            last_tests={card["candidate_id"]: LAST},
            candidate_decisions=[],
            shadow=None,
            active=None,
            scope=["AAA", "BBB", "CCC", 2],
            training=dict(review_due=False, refit=False, complete_sessions=400),
        )
        signal_review.advance(state, [FIRST, LAST], {}, valid, [], at, {})
        self.assertEqual(state["candidate_decisions"][0]["reasons"], ["FRESH_OOS_REQUIRED"])

    def test_warmup_matures_separately_from_model_and_missing_heat_is_unknown(self):
        book, engine = self.fixture()
        at = stamp(t="09:32")
        row = dict(
            day=FIRST,
            symbol="AAA",
            slot=0,
            at=at,
            end=at,
            features={},
            prediction=dict(status="RESEARCH_DRIFT", mean_bps=0.15, model_used="WARMUP_DRIFT"),
        )
        book.once("issue", at, lambda: book.send("slot", "test", row))
        due = stamp(t="09:38")
        book.once("label", due, lambda: book.label("slot", "test", dict(actual_bps=0.2)))
        minute = metrics.report(book, FIRST, FIRST, due)["accuracy"]["six_minutes"]
        self.assertEqual(minute["issued"], 1)
        self.assertEqual(minute["warmup_labeled"], 1)
        self.assertEqual(minute["labeled"], 1)
        self.assertEqual(minute["model"]["n"], 0)
        self.assertEqual(minute["pairs"]["zero"]["n"], 0)

        book, engine = self.fixture()
        until = stamp(t="13:02")
        engine.run(through=until)
        records, labels, _ = metrics.daily_coverage.history(book, FIRST, FIRST, until)
        report = metrics.report(book, FIRST, FIRST, until)
        sessions = {FIRST: engine.dates[FIRST]}

        def observed():
            return metrics.accuracy(
                engine.feed, report["counts"], sessions, records, labels, [], report["days"]
            )

        records[FIRST]["card"]["previous_close"] += 1
        result = observed()
        self.assertEqual(result["daily"][0]["gap"], "CLOSE_ANCHOR_MISMATCH")
        self.assertIsNone(result["close"]["mae_price"])
        self.assertIsNone(result["up"]["model"]["brier"])
        self.assertEqual(result["heat"]["labeled"], 1)
        del labels[FIRST]["day_slot"]["hot"]
        del labels[FIRST]["day_slot"]["heat_brier"]
        result = observed()
        self.assertEqual(result["heat"]["issued"], 1)
        self.assertEqual(result["heat"]["labeled"], 0)
        self.assertIsNone(result["heat"]["model"]["brier"])
        records[FIRST]["card"]["day_slot"]["heat"] = dict(status="unavailable")
        self.assertEqual(observed()["heat"]["issued"], 0)

    def test_drift_comparator_does_not_issue_live_or_learn_from_outcomes(self):
        from trading_system.runtime.signal_kernel import drift_comparison

        card = dict(day_slot={"target": FIRST}, version="c", mu_id=-100, sigma_day=10)
        p = dict(mean_bps=2.1, sigma_bps=2, drift=2, digest="p")
        before = deepcopy(p)
        trial = drift_comparison("replay", p, card, at=stamp())
        self.assertEqual(trial["drift"], -1)
        self.assertAlmostEqual(trial["mean_bps"], -0.9)
        self.assertEqual(p, before)
        self.assertIsNone(drift_comparison("local", p, card, at=stamp()))
        self.assertIsNone(drift_comparison("replay", p, dict(card, day_slot={}), at=stamp()))
        self.assertIsNone(drift_comparison("replay", dict(p, mean_bps=None), card, at=stamp()))
        self.assertIsNone(
            drift_comparison("replay", dict(p, model_used="WARMUP_DRIFT"), card, at=stamp())
        )
        sample = [(FIRST, y, dict(model=(mu, 2))) for y, mu in ((0, -1), (-1, 0), (-1, -1), (2, -1))]
        stats = metrics._direction(sample)
        self.assertEqual(
            (stats["neutral"], stats["flat"], stats["predicted_down"], stats["predicted_up"]),
            (1, 1, 2, 0),
        )
        self.assertEqual(stats["always_down"], 1)
        self.assertIsNone(stats["se"])
