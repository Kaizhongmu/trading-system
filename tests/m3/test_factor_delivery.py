"""Anonymous method tests only. No external data, approvals or published forecasts."""
from copy import deepcopy
from datetime import date, timedelta
import unittest

from trading_system.core import canonical, digest, instant
from trading_system.factor_delivery import RULE, DECISION, series_ref
from trading_system.health import Signal, Guard
from trading_system.observations import log_bps
from trading_system.prior import variance_shares
from trading_system.realtime import Replay
from trading_system.run_policy import decision_ref
from trading_system.seasonality import normalize_seasonal
from trading_system.trading_clock import calendar_rows
from trading_system.training import day_test, family_tests


def pin(obj):
    return digest(canonical(obj))


def validation(days):
    names = ["market_beta", "zero_prediction", "ofi_only", "g_equal_one"]
    report = day_test({i: [i % 2] for i in range(60)}, aggregation="mean", alternative="greater")
    reports = {name: report for name in names}
    family = dict(family_id="family", hypotheses=names, reports=reports,
                  comparison_ids={k: k for k in names})
    q = family_tests(names, reports)["q_adjusted"]
    controls = {k: dict(status="MEASURED", baseline_version=k, paired_sessions=60,
                        mean_log_score_delta_nats_day=report["mean"], t=report["t"],
                        p_raw=report["p_raw"], q_adjusted=q[k]) for k in names}
    controls["ofi_only"] = dict(mode="TRUE_OFI", result=controls["ofi_only"])
    net = dict(status="MEASURED", cost_version="c", net_bps_per_day=1, p_negative=.7,
               pressure_75_bps_per_day=1, execution_audit_ref="a")
    evaluation = dict(evaluation_id="e", target="return_6min_bps", model_version="m",
                      window_start=days[-60]["session_date"], window_end=days[-1]["session_date"],
                      split_ref="s", exclusion_report_ref="x", cluster="TRADING_DAY",
                      distribution="GAUSSIAN", effective_sessions=60, observations=60,
                      log_score_nats=1, coverage_80=.8, coverage_90=.9, uncertainty_ref="u",
                      calibration_report_ref="c", controls=dict(controls, part="PART2"),
                      net_return=net, new_factor=dict(status="NOT_APPLICABLE"), family_id="family",
                      test_count=4, adjustment="BY", tests_ref="t", review_ref="eval")
    return evaluation, family


def minutes(day, feeds):
    result = {}
    for name, kind in (("equity", "equity"), ("market", "market_index"), ("sector", "sector_index")):
        result[name] = []
        start = instant(day["open_at"])
        for i in range(2):
            end = start + timedelta(minutes=1)
            bar = dict(feeds[name], kind=kind, session_date=day["session_date"], session="regular",
                       bar_start=start.isoformat(), bar_end=end.isoformat(), received_at=end.isoformat(),
                       available_at=end.isoformat(), open=100+i, high=102+i, low=99+i, close=101+i,
                       volume=10, vwap=100+i, spread_bps=3, missing_fields=[], halt_status="trading",
                       price_basis="adjusted" if name == "equity" else "index_points",
                       corporate_action_as_of=start.isoformat() if name == "equity" else None)
            result[name].append(dict(raw=canonical(bar).decode(), sha256=pin(bar),
                                     frozen_at=end.isoformat()))
            start = end
    return result


def point(row, bucket, ref, feeds, value):
    end = (instant(row["open_at"]) + timedelta(minutes=2 + bucket*30)).isoformat()
    sources = {name: dict(feed=f, sha256=pin([f, end]), end=end, available_at=end)
               for name, f in feeds.items()}
    return dict(session_date=row["session_date"], slot_minutes=2, slot_end=end,
                available_at=end, value=value, series_ref=ref, sources=sources)


class Delivery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cut = "2026-03-09T08:30:00-04:00"
        rows = calendar_rows(date(2025, 1, 1), date(2026, 3, 9), available_at="2025-01-01T00:00:00Z")
        cls.clock = dict(sessions=rows, cutoff_at=cls.cut, frozen_at="2026-03-09T12:30:15Z")
        day = rows[-1]
        days = [r for r in rows[:-1] if r["session_type"] == "regular"][-252:]
        feeds = {k: dict(instrument_id=v, source_ref=k, venue_scope="v", currency="USD",
                         adjustment_version="a" if k == "equity" else None)
                 for k, v in (("equity", "i"), ("market", "m"), ("sector", "s"))}
        roster = {"i": dict(market_index="m", sector_index="s", peers=["x"])}
        evaluation, family = validation(days)
        cls.base_review = dict(decision=DECISION, feeds=feeds, roster=roster, evaluation=evaluation,
                               method_ref=decision_ref("R02"),
                               family=family, t22=.05, training_end=days[-1]["close_at"],
                               fit_at="2026-03-09T12:55:00Z", reviewed_at="2026-03-09T13:05:00Z")
        cls.base_delivery = dict(minutes=minutes(day, feeds), history={})
        cls.factors = []
        for key, current in (("spread_bps", 3), ("candle_2m.doji_body_ratio", False)):
            binary = type(current) is bool
            ref = series_ref("i", key, feeds)
            panel = [point(r, bucket, ref, feeds, bool(i % 2) if binary else i % 10)
                     for bucket in range(1 if binary else 3)
                     for i, r in enumerate(days[-20:] if binary else days)]
            cls.base_delivery["history"][key] = panel
            cur = point(day, 0, ref, feeds, current)
            value = normalize_seasonal(cur, panel, sessions=rows, fit_at=cls.base_review["fit_at"],
                                       series_ref=ref, binary=binary)["value"]
            summary = (dict(transform="CENTER_BINARY", centered=value) if binary else
                       dict(transform="WINSOR_Z", z=value, r02_decision_ref=DECISION))
            cls.factors.append(dict(factor_id=key, source_bar_end=cur["slot_end"],
                                    effective_from=cur["slot_end"],
                                    value=dict(summary, raw=current, reference_ref=ref)))
        cls.end = cur["slot_end"]

    def setUp(self):
        day = self.clock["sessions"][-1]
        from trading_system.calibration import _interval
        intervals = [dict(target=k, coverage_80=_interval(100, mu, 1), coverage_90=_interval(100, mu, 2))
                     for k, mu in (("overnight", 1), ("close_to_close", 3))]
        prior = dict(prior_card_id="p", instrument_id="i", target_session=day["session_date"],
                     cutoff_at=self.cut, premarket_session=day["session_date"], half_day=False,
                     baseline_id="b", response_refs=[], agent3_review_ref="a3",
                     structure_snapshot_ref="s", events_snapshot_ref="e", previous_close=100,
                     mu_on_bps=1, mu_id_bps=2, sigma_day_bps=15, q_sigma=0.6,
                     variance_shares=variance_shares(day["open_at"], day["close_at"], [1]*13),
                     regime=dict(trend=1, range_bound=0, event=0), event_flags=[],
                     flag_available_at=self.cut, iv_mode="OFF", rv_basis="RV_5MIN",
                     calibration=dict(method="ACI", version=decision_ref("S22"), intervals=intervals),
                     cold_start=dict(mature_sessions=1, h_status="h", g_status="g",
                                     factor_shadow_sessions=1),
                     method_report_ref="m", premarket_snapshot_ref="pre")
        factors = [dict(factor_id=f["factor_id"], weight_bps=1, uncertainty_ref="u") for f in self.factors]
        model = dict(run_id="run", part1_snapshot_ref="p", feature_snapshot_ref="f",
                     training_window_ref="w", rule_version=RULE, candidate_model_version="m",
                     task=dict(kind="RECHECK", comparison_ref="c"),
                     coefficients={k: factors for k in prior["regime"]},
                     g=dict(mode="FALLBACK", value=1, reason="test"), training_sessions=252,
                     training_observations=252, uncertainty_ref="u", g_diagnostics_ref="g",
                     evaluation_id="e", review_ref="r", disposition="PROPOSE_SHADOW", reason="test")
        self.prior, self.model = prior, model
        self.review, self.delivery = deepcopy(self.base_review), deepcopy(self.base_delivery)
        issued = "2026-03-09T13:04:00Z"
        self.review["prior_route"] = ["daily", "part2"]
        self.review["prior_envelope"] = dict(
            message_id="prior", run_id="day", parent_run_id="week", producer="daily",
            consumer="part2", message_type="predictions.prior", schema_version="0.1.0",
            payload_ref="local:" + pin(prior), snapshot_hash=pin(prior), as_of=self.cut,
            available_at=issued, generated_at=issued, ingested_at=issued, effective_from=issued,
            valid_until=day["close_at"], time_zone="America/New_York",
            calendar_version=day["calendar_version"], versions=dict(data="d", code="c", model="m",
            rules=RULE, parameter="RUN-01.6", prompt=None, factor=None), input_snapshot_refs=["b"],
            status="READY", reason_codes=[], missing_fields=[], quality_ref="quality",
            is_backfill=False, is_shadow=True, review_ref="review", approval_ref=None, depends_on=[])
        self.as_of = "2026-03-09T13:10:00Z"
        self.features = dict(instrument_id="i", target_session=day["session_date"], slot_minutes=2,
                             slot_end=self.end, prior_card_id="p", last_bar_start=day["open_at"],
                             last_bar_end=self.end, received_at=self.end, available_at=self.end,
                             feature_snapshot_id="f", rule_version=RULE, ofi_mode="MISSING",
                             order_flow_quality_ref="o", realized_overnight_bps=0,
                             r_sofar_bps=log_bps(100, 102), factors=deepcopy(self.factors), flag_updates=[])

    def run_slot(self, *, legacy=False, missing=False, guard=None, invalid_receipt=False, threshold=.8,
                 idle=False):
        day = self.clock["sessions"][-1]
        inputs = [self.prior, day, self.model, {}, self.as_of, 2, threshold]
        gates = ["g", "r"]
        r = self.review
        r["input_hash"] = pin(inputs + [self.clock])
        r["history"] = {k: {"0": pin(v)} for k, v in self.delivery["history"].items()}
        r["training_digest"] = pin([self.model, r["evaluation"], r["family"], r["t22"]])
        if not legacy:
            gates.extend(["a3", "eval", pin(r["roster"]), r["training_digest"], pin(r),
                          "quality", "review", pin([r["prior_route"], r["prior_envelope"]])])
        verified = pin(inputs + [gates, self.clock] + ([] if legacy else [r]))
        replay = Replay(prior=self.prior, session=day, model=self.model, table={}, as_of=self.as_of,
                        slot_minutes=2, threshold=threshold, gate_evidence=gates, clock=self.clock,
                        verified_digest=verified, factor_review=None if legacy else r)
        signal = Signal("i", day["session_date"], 2, self.end, "q")
        health = {k: dict(end=self.end, available_at=self.end, status="READY") for k in r["feeds"]}
        f = self.features
        f.update(market_snapshot_ref=pin(self.delivery["minutes"]), transform_audit_ref=pin(self.delivery))
        refs = {DECISION, "o", f["market_snapshot_ref"], f["transform_audit_ref"]}
        refs.update(x["value"]["reference_ref"] for x in self.factors)
        slot = [verified, vars(signal), health, False, True, f, None, None, None, {}, sorted(refs), self.end]
        delivery = None if legacy or missing else self.delivery
        receipt = pin(slot + ([] if delivery is None else [delivery]))
        if idle:
            from trading_system.factor_delivery import HistoryPanel

            # The independent receipt above covers the original wire dictionary.
            delivery = dict(delivery, history=HistoryPanel(canonical(delivery["history"])))
        if invalid_receipt:
            receipt = "unverified"
        return replay.evaluate(signal, guard=guard or Guard({}), health=health, halted=False, warm=True,
                               features=f, cost=None, cost_ref=None, bucket=None, flags={},
                               approved_refs=refs, at=self.end, receipt=receipt, delivery=delivery)

    def test_idle_history_matches_original_receipt_continuous_and_binary(self):
        result = self.run_slot()
        prepared = self.run_slot(idle=True)
        self.assertIsNotNone(prepared["diagnostic"])
        self.assertEqual(prepared["diagnostic"], result["diagnostic"])
        self.assertEqual(prepared["message"], result["message"])
        self.assertIsNone(self.run_slot(idle=True, invalid_receipt=True)["diagnostic"])
        self.features["factors"][1]["value"]["centered"] += .0001
        self.assertIsNone(self.run_slot(idle=True)["diagnostic"])

    def test_changed_history_gets_no_old_fit_even_after_review_is_rebuilt(self):
        self.assertIsNotNone(self.run_slot(idle=True)["diagnostic"])
        self.delivery["history"]["spread_bps"][0]["sources"]["market"]["sha256"] = "changed"
        self.assertIsNone(self.run_slot(idle=True)["diagnostic"])

    def test_idle_normalization_preserves_missing_panel_and_warmup(self):
        self.delivery["history"]["spread_bps"].pop(0)
        self.assertEqual(self.run_slot(idle=True)["message"]["reason_codes"], ["R02_MISSING_OR_WARMUP"])

    def test_kernel_and_stop(self):
        result = self.run_slot()
        self.assertFalse(result["published"])
        self.assertEqual(result["message"]["kind"], "NO_PREDICTION")
        self.assertEqual(result["message"]["reason_codes"], ["OFFLINE_ONLY"])
        self.assertEqual({r["factor_id"]: r["contribution_bps"]
                          for r in result["diagnostic"]["contributions"]},
                         {f["factor_id"]: f["value"].get("z", f["value"].get("centered"))
                          for f in self.factors})

    def test_prior_cannot_follow_review_or_expire(self):
        env = self.review["prior_envelope"]
        env["effective_from"] = "2026-03-09T13:05:00.000001Z"
        with self.assertRaisesRegex(ValueError, "R02_PRIOR_CLOCK"):
            self.run_slot()
        env.update(effective_from=env["available_at"], valid_until=self.as_of)
        with self.assertRaisesRegex(ValueError, "R02_PRIOR_CLOCK"):
            self.run_slot()

    def test_early_expiry_is_checked_again_at_issue(self):
        self.review["prior_envelope"]["valid_until"] = self.end
        report = self.run_slot()
        self.assertEqual(report["message"]["reason_codes"], ["PRIOR_EXPIRED"])
        self.assertIsNone(report["diagnostic"])

    def test_prior_must_match_original_packet_and_two_targets(self):
        self.prior["calibration"]["intervals"].pop()
        with self.assertRaisesRegex(ValueError, "R02_PRIOR_PACKET"):
            self.run_slot()
        self.review["prior_envelope"].update(snapshot_hash=pin(self.prior),
                                              payload_ref="local:" + pin(self.prior))
        with self.assertRaisesRegex(ValueError, "R02_PRIOR_TARGETS"):
            self.run_slot()

    def test_legacy_or_missing_delivery(self):
        self.assertIsNone(self.run_slot(legacy=True)["diagnostic"])
        self.assertEqual(self.run_slot(missing=True)["message"]["reason_codes"], ["R02_EVIDENCE_REQUIRED"])

    def test_short_history(self):
        self.delivery["history"]["spread_bps"].pop(0)
        self.assertEqual(self.run_slot()["message"]["reason_codes"], ["R02_MISSING_OR_WARMUP"])

    def test_forged_score(self):
        self.features["factors"][0]["value"]["z"] += .001
        self.assertIsNone(self.run_slot()["diagnostic"])

    def test_mixed_source_even_with_rebuilt_receipts(self):
        self.delivery["history"]["spread_bps"][0]["sources"]["market"]["feed"]["source_ref"] = "other"
        self.assertIsNone(self.run_slot()["diagnostic"])

    def test_missing_minute(self):
        self.delivery["minutes"]["sector"].pop(0)
        self.assertIsNone(self.run_slot()["diagnostic"])

    def test_failing_evaluation(self):
        self.review["evaluation"]["net_return"] = dict(status="UNAVAILABLE", reason="gap")
        with self.assertRaisesRegex(ValueError, "R02_MODEL_GATE"):
            self.run_slot()

    def test_stale_decision(self):
        self.review["decision"] = "validation-v1"
        with self.assertRaisesRegex(ValueError, "R02_VERSION"):
            self.run_slot()

    def test_late_fit(self):
        self.review["fit_at"] = "2026-03-09T13:00:00Z"
        with self.assertRaisesRegex(ValueError, "R02_FIT_CLOCK"):
            self.run_slot()

    def test_self_in_peer_list(self):
        self.review["roster"]["i"]["peers"] = ["i"]
        with self.assertRaisesRegex(ValueError, "R02_ROSTER"):
            self.run_slot()

    def test_mislabelled_binary(self):
        self.features["factors"][1]["value"]["raw"] = True
        self.assertIsNone(self.run_slot()["diagnostic"])

    def test_wrong_slot_even_if_the_feature_envelope_matches(self):
        self.features["factors"][0]["source_bar_end"] = self.features["last_bar_start"]
        self.assertIsNone(self.run_slot()["diagnostic"])

    def test_changed_basis(self):
        self.review["feeds"]["equity"]["adjustment_version"] = "different"
        self.assertIsNone(self.run_slot()["diagnostic"])

    def test_historical_slot_mismatch(self):
        self.delivery["history"]["spread_bps"][0]["slot_minutes"] = 3
        self.assertIsNone(self.run_slot()["diagnostic"])

    def next_signal(self, guard, symbol):
        next_end = (instant(self.end) + timedelta(minutes=2)).isoformat()
        signal = Signal(symbol, self.features["target_session"], 2, next_end, "q")
        health = {k: dict(end=next_end, available_at=next_end, status="READY")
                  for k in self.review["feeds"]}
        return guard.inspect(signal, at=next_end, health=health, halted=False, warm=True,
                             within_window=True)

    def test_benchmark_outage_latches_across_instruments(self):
        late = (instant(self.end) + timedelta(seconds=10, microseconds=1)).isoformat()
        for name, fault in (("market", "gap"), ("market", "empty"), ("sector", "empty"),
                            ("market", "late"), ("sector", "absent")):
            with self.subTest(name=name, fault=fault):
                self.delivery = deepcopy(self.base_delivery)
                minutes = self.delivery["minutes"]
                if fault == "gap":
                    minutes[name].pop(0)
                elif fault == "empty":
                    minutes[name].clear()
                elif fault == "late":
                    minutes[name][-1]["frozen_at"] = late
                else:
                    del minutes[name]
                guard = Guard({})
                result = self.run_slot(guard=guard)
                self.assertIsNone(result["diagnostic"])
                self.assertEqual(result["message"]["affected_scope"], "ALL")
                self.assertTrue(any(code.startswith(name + "_") for code in guard.snapshot()["global"]))
                self.assertEqual(self.next_signal(guard, "other")["affected_scope"], "ALL")
                restored = Guard(guard.snapshot())
                self.assertEqual(self.next_signal(restored, "other")["affected_scope"], "ALL")

    def test_all_sources_checked_before_history(self):
        guard = Guard({})
        self.delivery["minutes"]["equity"].clear()
        self.delivery["minutes"]["market"].pop(0)
        self.delivery["minutes"]["sector"].pop()
        self.delivery["history"]["spread_bps"].clear()
        self.assertEqual(self.run_slot(guard=guard)["message"]["affected_scope"], "ALL")
        state = guard.snapshot()
        self.assertEqual(len(state["global"]), 2)
        self.assertIn("i", state["instruments"])

    def test_equity_gap_latches_locally(self):
        guard = Guard({})
        self.delivery["minutes"]["equity"].pop(0)
        self.assertEqual(self.run_slot(guard=guard)["message"]["affected_scope"], "INSTRUMENT")
        self.assertIsNone(self.next_signal(guard, "other"))
        self.assertEqual(self.next_signal(guard, "i")["affected_scope"], "INSTRUMENT")

    def test_history_gap_does_not_trip_source_circuit(self):
        guard = Guard({})
        self.delivery["history"]["spread_bps"].pop(0)
        self.assertIsNone(self.run_slot(guard=guard)["diagnostic"])
        self.assertEqual(guard.snapshot(), {})

    def test_unverified_snapshot_does_not_trip_source_circuit(self):
        guard = Guard({})
        self.delivery["minutes"]["sector"].pop()
        self.assertIsNone(self.run_slot(guard=guard, invalid_receipt=True)["diagnostic"])
        self.assertEqual(guard.snapshot(), {})

    def test_benchmarks_not_peers(self):
        for symbol in ("m", "s"):
            self.review["roster"]["i"]["peers"] = ["another", symbol]
            with self.assertRaisesRegex(ValueError, "R02_ROSTER"):
                self.run_slot()

    def test_nested_label_rejection(self):
        self.delivery["history"]["spread_bps"][0]["sources"]["equity"]["target_return_bps"] = 1
        self.assertIsNone(self.run_slot()["diagnostic"])
        self.delivery = deepcopy(self.base_delivery)
        self.delivery["minutes"]["market"][0]["label"] = 1
        self.assertIsNone(self.run_slot()["diagnostic"])
        self.delivery = deepcopy(self.base_delivery)
        self.review["labels"] = []
        with self.assertRaisesRegex(ValueError, "R02_REVIEW_KEYS"):
            self.run_slot()

    def test_other_roster_rows_cannot_smuggle_labels_or_baselines(self):
        for peers in ([{"result": 30}], ["s"], ["m"], ["other"], ["x", "x"], [""], []):
            self.review["roster"]["other"] = dict(market_index="m", sector_index="s", peers=peers)
            with self.assertRaisesRegex(ValueError, "R02_ROSTER"):
                self.run_slot()

    def test_feature_clock_cannot_hide_or_cause_benchmark_fault(self):
        for field in ("received_at", "available_at"):
            for outage, verified in ((False, True), (True, True), (True, False)):
                self.delivery = deepcopy(self.base_delivery)
                if outage:
                    self.delivery["minutes"]["market"] = []
                original = self.features[field]
                self.features[field] = "invalid"
                guard = Guard({})
                result = self.run_slot(guard=guard, invalid_receipt=not verified)
                self.features[field] = original
                self.assertIsNone(result["diagnostic"])
                if outage and verified:
                    self.assertEqual(result["message"]["affected_scope"], "ALL")
                    self.assertEqual(self.next_signal(guard, "other")["affected_scope"], "ALL")
                else:
                    self.assertEqual(guard.snapshot(), {})

    def test_fixed_shadow_policy(self):
        with self.assertRaisesRegex(ValueError, "R02_POLICY"):
            self.run_slot(threshold=.7)
        original = self.review
        for change in (dict(t22=.1), dict(method_ref="unverified")):
            self.review = dict(original, **change)
            with self.assertRaisesRegex(ValueError, "R02_POLICY"):
                self.run_slot()
        self.review = original
        self.model["training_sessions"] = 60
        with self.assertRaisesRegex(ValueError, "R02_POLICY"):
            self.run_slot()

    def test_verified_v1_survives_optional_v2_window(self):
        cutoff = "2026-03-08T23:59:00-04:00"
        self.clock = dict(self.clock, cutoff_at=cutoff, frozen_at=cutoff)
        self.prior.update(cutoff_at=cutoff, flag_available_at=cutoff, premarket_session="2026-03-06")
        self.review["prior_envelope"].update(as_of=cutoff, snapshot_hash=pin(self.prior),
                                              payload_ref="local:" + pin(self.prior))
        self.assertIsNotNone(self.run_slot()["diagnostic"])

    def test_legacy_review_cannot_reinterpret_factor(self):
        self.review["decision"] = "RUN-01.1/R02"
        with self.assertRaisesRegex(ValueError, "R02_VERSION"):
            self.run_slot()
