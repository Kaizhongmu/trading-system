"""Two approved, individually reviewable inputs. No fallback by relabeling."""
from copy import deepcopy
from datetime import timedelta
from math import log
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import canonical, instant
from trading_system.runtime import approved_view, flow_switch as sw
from trading_system.runtime.book import Book
from trading_system.runtime.inputs import utc
from trading_system.runtime.outcomes import bind
from trading_system.seasonality import normalize_seasonal

if __package__:
    from . import test_primary_flow as tf, test_approved_execution as exe
    from .test_approved_cost import cost_packet
else:
    import test_primary_flow as tf, test_approved_execution as exe
    from test_approved_cost import cost_packet

sf = tf.sf
DAY = tf.DAY
SEC = timedelta(seconds=1)


def setup(b, *, change=None, indices=(0, 1, 4), execution=False):
    quote, pq = tf.fixture(indices, quotes=True)
    trade, pt = tf.fixture(indices)
    grant = dict(
        method="quote-first/1",
        deadline_ms=7000,
        review_ref="independent-pair",
        model_pin=bind(trade),
        profile=trade["factor_review"]["flow_profile"],
    )
    if change:
        grant.update(change)
    alter = dict(
        producer=tf.PRODUCER,
        controls={"best_quotes": tf.ROUTES["best_quotes"]},
        primary_flow=quote["factor_review"]["flow_profile"],
        flow_pair=grant,
    )
    if execution:
        alter["controls"]["execution"] = ["A", "executable"]
    with patch.object(sf, "original", return_value=(quote, None, None)):
        s = sf.Sample(b, event="current", alter=alter)
    sf.store_new(s.delivery / "proxy-model.json", canonical(trade))
    s.models = {"": (quote, pq), "proxy-": (trade, pt)}
    return s


def stage(s, i, *, quote_at=3, trade_at=2, quote_done=6, trade_done=5, lock_at=7, spread=None):
    _, sig, item = deepcopy(
        sf.original(i, "current")
        if spread is None
        else sf.qa._slot_inputs(s.daily, i, rising=True, spread=spread)
    )
    cost = None
    if spread is not None:
        cost, _, packet = cost_packet(i, sig, item, spread)
        s.e.feed.put(packet)
    end = instant(sig.slot_end)
    sf.stocks.deliver(s.root, s.pin, s.e.feed, sf.SETTINGS, item)
    offset = i * 2 % 30
    actions = {}
    for prefix, arrive, verified, quantity in (
        ("", quote_at, quote_done, 5),
        ("proxy-", trade_at, trade_done, -10),
    ):
        if arrive is None:
            continue
        m, panels = s.models[prefix]
        review = m["factor_review"]
        profile = review["flow_profile"]
        key = profile["factor_id"]
        series = profile["series_ref"]
        ev = deepcopy(item)
        history = panels[offset]
        ev["delivery"]["history"] = history
        path = s.delivery / (prefix + "r02-" + str(offset) + ".json")
        if not path.exists():
            sf.store_new(path, canonical(history))
        minute = ev["delivery"]["minutes"]["equity"][-1]["sha256"]
        record = tf.evidence(end, quantity=quantity, dual=False, quotes=not prefix)
        at = (end + SEC * arrive).isoformat()
        packet = dict(record=record, minute_ref=minute)
        kind = "proxy_flow_evidence" if prefix else "flow_evidence"
        s.e.feed.put(dict(kind=kind, fixture=True, available_at=at, **packet))
        receipt = dict(
            fixture=True,
            slot=i,
            symbol="AA",
            day=DAY,
            opening_pin=s.op,
            reviewer=s.plan["reviewer"],
            complete=True,
            review_ref=record["verified_ref"],
            verified_at=at,
            payload=bind(packet),
        )
        if not prefix:
            sf.store_new(
                s.verifier / ("flow-" + str(i) + ".json"),
                canonical(dict(receipt, schema="reviewed-control/1", kind="flow")),
            )
        proof = dict(receipt, schema="reviewed-flow-factor/1", purpose="M3_FACTOR", series_ref=series)
        sf.store_new(s.verifier / (prefix + "primary-flow-" + str(i) + ".json"), canonical(proof))
        ev["delivery"]["flow"] = dict(
            evidence=dict(record, minute_ref=minute, transport_at=utc(at)), proof=proof
        )
        f = ev["features"]
        state = dict(
            model_used="VALIDATED",
            waiting=[],
            first_factor_slot=1,
            plan_digest=bind(review["opening_plan"]),
        )
        f["transform_audit_ref"] = bind(ev["delivery"])
        ev["approved_refs"] = {
            "o",
            "LIVE-01/R02",
            series,
            f["market_snapshot_ref"],
            f["transform_audit_ref"],
            bind([tf.PLAN["method"], f["prior_card_id"], end.isoformat(), state]),
        }
        target = dict(
            session_date=DAY,
            series_ref=series,
            slot_minutes=2,
            slot_end=sig.slot_end,
            available_at=sig.slot_end,
            value=quantity,
        )
        norm = normalize_seasonal(
            target,
            history[key],
            sessions=sf.daily("current")[1]["clock"]["sessions"],
            fit_at=review["fit_at"],
            series_ref=series,
            binary=False,
        )
        assert not norm["reason"], norm
        value = dict(
            raw=float(quantity),
            transform="WINSOR_Z",
            reference_ref=series,
            r02_decision_ref="LIVE-01/R02",
            z=norm["value"],
        )
        f["factors"] = [
            dict(factor_id=key, value=value, source_bar_end=sig.slot_end, effective_from=sig.slot_end)
        ]
        if verified is not None:
            actions.setdefault(verified, []).append((m, ev, prefix))
    for at in sorted({1, 2, 3, 4, 5, 6, lock_at, *actions}):
        if at >= 8:
            continue
        for m, ev, prefix in actions.get(at, []):
            sf.witness_proposal(s, i, m, ev, time=at, prefix=prefix, verified_cost=cost)
        s.e.shadow.prime(s.e, end + at * SEC)
    return end


def project(b, i):
    return approved_view.project(b, sf.et(DAY, "23:59:01").isoformat(), symbol="AA", day=DAY, slot=i)


class DualModel(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve() / "fixture"
        self.b = Book(self.path, "fixture")
        self.addCleanup(lambda: self.b.close())

    def _active(self):
        s = setup(self.b)
        day = s.activate()
        self.assertTrue(day["slot_ready"], day.get("gaps"))
        return s, day

    def test_proxy_rechecks_the_originals_after_a_shared_idle_scan_and_first_proposal(self):
        from trading_system.runtime import feature_producer as producer

        s, _ = self._active()
        m, panels = s.models[""]
        first = tf.issue(s, m, panels, 0)
        old = next(s.root.glob("*.bar"))
        held = old.with_suffix(".held")
        ordinary, write = s.e.shadow.prime, producer._write
        task = s.jobs["slot", "1"]

        def idle(e, current):
            if not e.shadow._bar_phase:
                e.shadow.prepare_history(e, task, task.when - 48 * SEC)
                self.assertEqual(e.shadow._bar_phase[0], DAY + "/1")
                self.assertEqual(e.shadow._bar_phase[2][0], 3)
            ordinary(e, current)

        def withdraw(path, raw):
            write(path, raw)
            if path.name == "1.json":
                old.rename(held)

        with patch.object(s.e.shadow, "prime", side_effect=idle), patch.object(
            producer, "_write", side_effect=withdraw
        ):
            stage(s, 1, quote_at=4, trade_at=4, quote_done=None, trade_done=None)
        self.assertTrue(held.exists())
        self.assertFalse((s.delivery / "proxy-1.json").exists())
        self.assertIsNone(self.b.read(sw.READY, DAY + "/1/" + tf.NAME))
        self.assertIn("MARKET_MINUTE_EVIDENCE", s.slot(1)["forecast"]["reason_codes"])
        self.assertEqual(self.b.read("approved_forecast", DAY + "/0"), first)
        self.assertIsNone(s.e.shadow._bar_phase)

    def test_book_review_at_the_gate_outranks_an_earlier_trade(self):
        s, day = self._active()
        stage(s, 1, quote_done=7)
        rec = s.slot(1)
        self.assertEqual(rec["forecast"]["kind"], "PREDICTION", rec["forecast"])
        self.assertEqual(rec["primary_flow"]["raw"], 5)
        self.assertEqual(rec["forecast"]["ofi_mode"], "TRUE_OFI")
        self.assertEqual(rec["flow_choice"]["branch"], "primary_ofi")
        self.assertFalse(rec["flow_choice"]["degraded"])
        self.assertTrue(all(rec["flow_choice"]["qualified"].values()))
        self.assertEqual(day["model_digest"], rec["flow_choice"]["model"])
        self.assertEqual(
            approved_view.current(self.b, rec["at"], enabled=True)["live"]["forecast"], rec["forecast"]
        )

    def test_worker_crosses_gate_between_polls_and_keeps_the_real_first_lock(self):
        s, day = self._active()
        end = stage(s, 1, quote_done=None, lock_at=6)
        key = DAY + "/1"
        self.assertIsNone(self.b.read(sw.CHOICE, key))
        # The ordinary estimator moves its clock before the reviewed path runs.
        # Its completion time cannot become a backdated choice receipt.
        started = end + 8 * SEC
        later = started + timedelta(milliseconds=17)
        times = iter([started])
        s.e.clock = lambda: next(times, later)
        r = s.slot(1)
        self.assertEqual(r["forecast"]["kind"], "PREDICTION", r["forecast"])
        choice = r["flow_choice"]
        self.assertEqual(instant(choice["at"]), started)
        self.assertEqual(instant(r["at"]), later)
        self.assertEqual(choice["model"], day["flow_pair"]["backup"]["model_digest"])
        self.assertEqual(choice, self.b.read(sw.CHOICE, key))
        self.assertEqual(project(self.b, 1)["first_issue"]["flow_branch"], tf.NAME)
        self.assertEqual(self.b.verify()["pending"], 0)

    def test_proxy_choice_with_independent_cost_and_execution_survives_night(self):
        s = setup(self.b, execution=True)
        day = s.activate()
        self.assertTrue(day["slot_ready"], day.get("gaps"))
        stage(s, 1, quote_done=None, spread=0.01)
        rec = s.slot(1)
        f = rec["forecast"]
        self.assertEqual(f["kind"], "PREDICTION", f)
        self.assertEqual(f["cost"]["direction"], "DOWN")
        original = exe.evidence(s, rec)
        s.e.execute(s.jobs["review", ""])
        s.e.execute(s.jobs["intake", ""])
        s.e.execute(s.jobs["prepare", "v1"])
        result = project(self.b, 1)
        issued = rec["flow_choice"]["model"]
        self.assertNotEqual(day["model_digest"], issued)
        self.assertEqual(result["execution"]["model_used_digest"], issued)
        self.assertEqual(result["execution"]["flow_branch"], tf.NAME)
        self.assertEqual(result["execution"]["forecast"], f["forecast_id"])
        self.assertEqual(result["executions"]["execution"]["completed"], 1)
        self.assertIsNone(result["executions"]["net_return"])
        self.assertAlmostEqual(result["execution"]["outcome"]["net_bps"], -1e4 * log(0.99) - 0.03)
        point = dict(
            slot=1,
            row=dict(
                features=dict(quality=dict(cost_receipt=rec["cost_proof"])),
                prediction=dict(model_version=issued, forecast_id=f["forecast_id"]),
            ),
        )
        excluded = deepcopy(point)
        excluded["row"]["prediction"]["model_version"] = day["model_digest"]
        exe.execution.attach_training(self.b, day, [point, excluded], sf.et(DAY, "23:59").isoformat())
        self.assertEqual(point["row"]["execution"], original)
        self.assertNotIn("execution", excluded["row"])
        self.assertEqual(self.b.verify()["pending"], 0)

    def test_withdrawn_winner_cannot_be_hidden_by_another_models_grant(self):
        s, _ = self._active()
        stage(s, 1, quote_done=None)
        r = s.slot(1)
        self.assertEqual(r["forecast"]["kind"], "PREDICTION", r["forecast"])
        mark = s.delivery / "proxy-model.json"
        mark.rename(mark.with_suffix(".withdrawn"))
        self.assertFalse(approved_view.current(self.b, r["at"], enabled=True).get("live"))
        self.assertEqual(project(self.b, 1)["issue"]["forecast"], r["forecast"])

    def test_availability_of_a_control_is_not_primary_approval(self):
        s, day = self._active()
        stage(s, 1, quote_done=None)
        r = s.slot(1)
        self.assertEqual(r["forecast"]["kind"], "PREDICTION", r["forecast"])
        self.assertTrue(r["flow_choice"]["degraded"])
        self.assertEqual(r["primary_flow"]["raw"], -10)
        self.assertEqual(r["forecast"]["ofi_mode"], "SIGNED_VOLUME_PROXY")
        self.assertNotEqual(day["model_digest"], r["flow_choice"]["model"])
        self.assertEqual(r["ofi_control"]["mode"], "TRUE_OFI")
        self.assertEqual(r["ofi_control"]["raw"]["raw"], 5)
        live = approved_view.current(self.b, r["at"], enabled=True)
        self.assertEqual(live.get("live", {}).get("forecast"), r["forecast"], live.get("gaps"))
        self.assertEqual(live["daily"]["model_digest"], r["flow_choice"]["model"])

    def test_one_microsecond_late_stays_on_proxy_even_after_restart(self):
        s, day = self._active()
        end = stage(s, 1, quote_done=7.000001, lock_at=7.3)
        key = DAY + "/1"
        before = self.b.read(sw.CHOICE, key)
        self.assertEqual(before["branch"], tf.NAME)
        self.assertGreater(instant(before["at"]), end + 7 * SEC)
        self.assertIsNone(before["qualified"][tf.OFI])
        self.b.close()
        self.b = Book(self.path, "fixture")
        s.reopen(self.b)
        r = s.slot(1)
        self.assertEqual(r["forecast"]["kind"], "PREDICTION", r["forecast"])
        self.assertEqual(r["primary_flow"]["raw"], -10)
        self.assertEqual(r["flow_choice"], before)
        self.assertIn(bind(before), r["envelope"]["input_snapshot_refs"])
        self.assertEqual(r["envelope"]["versions"]["model"], day["flow_pair"]["backup"]["model_version"])
        self.assertEqual(s.slot(1), r)
        self.assertEqual(self.b.read(sw.CHOICE, key), before)

    def _dual_withdrawal(self, quote, *, cold, during_current=False):
        s, day = self._active()
        end = stage(s, 1, quote_done=6 if quote else None)
        key = DAY + "/1"
        choice = self.b.read(sw.CHOICE, key)
        expected = sw.QUOTE if quote else sw.PROXY
        self.assertEqual(choice["branch"], expected)
        if during_current:
            issued = s.slot(1)
            self.assertEqual(issued["forecast"]["kind"], "PREDICTION")
            self.assertTrue(approved_view.current(self.b, issued["at"], enabled=True)["live"])
        unused = s.delivery / ("proxy-model.json" if quote else "model.json")
        unused.rename(s.delivery / "withdrawn-model")
        if cold:
            self.b.close()
            self.b = Book(self.path, "fixture")
            s.reopen(self.b)
        if during_current:
            view = approved_view.current(self.b, (end + 9 * SEC).isoformat(), enabled=True)
            self.assertFalse(view.get("live"))
            self.assertTrue(view.get("daily"))
            self.assertEqual(view["gaps"], ["NO_VALIDATED_SLOT_MODEL"])
            r = issued
        else:
            r = s.slot(1)
            self.assertEqual(r["forecast"]["reason_codes"], ["NO_VALIDATED_SLOT_MODEL"])
        self.assertEqual(r["flow_choice"], choice)
        self.assertEqual(self.b.read(sw.CHOICE, key), choice)
        self.assertEqual(r["envelope"]["versions"]["model"], sw.model(day, expected)["model_version"])
        self.assertEqual(project(self.b, 1)["issue"]["forecast"], r["forecast"])

    def test_unselected_proxy_model_is_still_required_warm(self):
        self._dual_withdrawal(True, cold=False)

    def test_unselected_proxy_model_is_still_required_cold(self):
        self._dual_withdrawal(True, cold=True)

    def test_unselected_quote_model_is_still_required_warm(self):
        self._dual_withdrawal(False, cold=False)

    def test_unselected_quote_model_is_still_required_cold(self):
        self._dual_withdrawal(False, cold=True)

    def test_current_quote_reacts_to_unselected_proxy_withdrawal_but_history_is_frozen(self):
        self._dual_withdrawal(True, cold=False, during_current=True)

    def test_current_proxy_reacts_to_unselected_quote_withdrawal_after_restart(self):
        self._dual_withdrawal(False, cold=True, during_current=True)

    def _expiry(self, expire, *, skip=False):
        from trading_system.core import decode
        from trading_system.shadow_exchange import private_read

        s, _ = self._active()
        ordinary = sf.witness_proposal

        def witness(sample, i, m, ev, **kw):
            original = ordinary(sample, i, m, ev, **kw)
            if kw.get("prefix"):
                return original
            path = sample.verifier / (str(i) + ".json")
            raw = decode(private_read(path))
            raw["valid_until"] = (instant(ev["features"]["slot_end"]) + SEC * expire).isoformat()
            path.rename(path.with_suffix(".unissued"))
            return sf.store_new(path, canonical(raw))

        with patch.object(sf, "witness_proposal", side_effect=witness):
            stage(s, 1, lock_at=6 if skip else 7)
        self.b.close()
        self.b = Book(self.path, "fixture")
        s.reopen(self.b)
        rec = s.slot(1)
        self.assertEqual(project(self.b, 1)["issue"]["forecast"], rec["forecast"])
        self.assertEqual(rec["flow_choice"], self.b.read(sw.CHOICE, DAY + "/1"))
        return rec

    def _proxy_after_veto(self, rec, reason):
        c = rec["flow_choice"]
        self.assertEqual(c["branch"], sw.PROXY)
        self.assertEqual(c["gaps"][sw.QUOTE], reason)
        self.assertEqual(c["excluded"][sw.QUOTE], self.b.read(sw.READY, DAY + "/1/" + sw.QUOTE))
        self.assertIsNone(c["qualified"][sw.QUOTE])
        self.assertEqual(rec["forecast"]["kind"], "PREDICTION", rec["forecast"])
        self.assertEqual(rec["primary_flow"]["raw"], -10)
        self.assertEqual(
            approved_view.current(self.b, rec["at"], enabled=True)["live"]["forecast"], rec["forecast"]
        )
        self.assertEqual(project(self.b, 1)["issue"]["flow_choice"], c)

    def test_quote_expiry_is_exclusive_even_at_the_exact_cutoff(self):
        self._proxy_after_veto(self._expiry(7), "R09_GATE_EXPIRED")

    def test_late_poll_uses_known_deadline_not_discovery_time(self):
        self._proxy_after_veto(self._expiry(7, skip=True), "R09_GATE_EXPIRED")

    def test_quote_expires_after_cutoff_cannot_replace_with_proxy(self):
        r = self._expiry(7.5, skip=True)
        self.assertEqual(r["flow_choice"]["branch"], sw.QUOTE)
        self.assertEqual(r["forecast"]["reason_codes"], ["SHADOW_RECEIPT_CLOCK"])

    def test_original_withdrawn_before_choice_qualifies_only_proxy(self):
        s, _ = self._active()
        end = stage(s, 1, lock_at=6)
        proof = s.verifier / "primary-flow-1.json"
        proof.rename(s.verifier / "withdrawn")
        s.e.shadow.prime(s.e, end + 7 * SEC)
        (s.verifier / "withdrawn").rename(proof)
        self._proxy_after_veto(s.slot(1), "R09_GATE_WITHDRAWN")

    def test_unknown_file_removal_time_cannot_promote_the_other_route_on_late_poll(self):
        s, _ = self._active()
        stage(s, 1, lock_at=6)
        (s.verifier / "primary-flow-1.json").rename(s.verifier / "withdrawn")
        r = s.slot(1)
        c = r["flow_choice"]
        self.assertIsNone(c["branch"])
        self.assertEqual(c["gaps"][sw.QUOTE], "R09_GATE_UNCERTAIN")
        self.assertEqual(r["forecast"]["kind"], "NO_PREDICTION")
        self.assertEqual(project(self.b, 1)["issue"]["flow_choice"], c)

    def _conflict(self, delta):
        s, _ = self._active()
        end = stage(s, 1, lock_at=6)
        recorded = self.b.read(sw.READY, DAY + "/1/" + sw.QUOTE)
        s.e.feed.put(
            dict(
                kind="flow_evidence",
                fixture=True,
                minute_ref=recorded["minute"],
                available_at=(end + SEC * delta).isoformat(),
                record=tf.evidence(end, quantity=8, dual=False, quotes=True),
            )
        )
        return s.slot(1)

    def test_timed_quote_conflict_at_cutoff_allows_previously_ready_proxy_on_late_poll(self):
        self._proxy_after_veto(self._conflict(7), "R09_GATE_CONFLICT")

    def test_later_timed_quote_conflict_stops_release_without_changing_winner(self):
        r = self._conflict(7.000001)
        self.assertEqual(r["flow_choice"]["branch"], sw.QUOTE)
        self.assertEqual(r["forecast"]["reason_codes"], ["R02_FLOW_CONFLICT"])
        self.assertEqual(project(self.b, 1)["issue"]["flow_choice"], r["flow_choice"])

    def test_revoking_the_selected_quote_cannot_resurrect_the_valid_proxy(self):
        s, _ = self._active()
        stage(s, 1)
        (s.verifier / "primary-flow-1.json").rename(s.verifier / "withdrawn")
        r = s.slot(1)
        self.assertEqual(r["forecast"]["reason_codes"], ["R02_FLOW_REVIEW"])
        self.assertEqual(r["flow_choice"]["branch"], tf.OFI)
        self.assertNotIn("primary_flow", r)
        self.assertIsNone(project(self.b, 1).get("label"))

    def test_no_independently_finished_branch_holds_and_preserves_reasons(self):
        s, _ = self._active()
        stage(s, 1, quote_at=None, trade_done=None)
        r = s.slot(1)
        self.assertEqual(r["forecast"]["reason_codes"], ["R09_NO_READY_FLOW"])
        self.assertIsNone(r["flow_choice"]["branch"])
        self.assertEqual(set(r["flow_choice"]["gaps"]), {tf.OFI, tf.NAME})

    def test_two_different_grants_and_exact_deadline_are_required_at_activation(self):
        s = setup(self.b, change={"deadline_ms": 7001})
        d = s.activate()
        self.assertTrue(d["issued"])
        self.assertFalse(d["slot_ready"])
        self.assertIn("R09_DUAL_APPROVAL", d["gaps"])

    def test_stored_mixed_session_uses_each_models_own_weights_and_leave_out_rule(self):
        s, day = self._active()
        data = sample(s)
        for i in (1, 4):
            row = project(self.b, i)
            self.assertEqual(row["status"], "mature", row.get("gaps"))
            self.assertEqual(row["first_issue"]["model_digest"], day["model_digest"])
            self.assertEqual(row["first_issue"]["flow_policy_ref"], day["flow_pair"]["digest"])
            self.assertIsNone(row["first_issue"]["flow_branch"])
            self.assertEqual(row["daily"]["model_digest"], data[i]["flow_choice"]["model"])
            self.assertEqual(row["issue"]["flow_choice"], data[i]["flow_choice"])
            self.assertAlmostEqual(
                row["label"]["actual_bps"] - data[i]["forecast"]["r_hat_bps"], row["label"]["error_bps"]
            )
            self.assertEqual(row["training"][0]["decision"], "RETAIN")
            self.assertEqual(row["review"]["metrics"]["n"], 3)
            self.assertEqual(row["review"]["flow_scope"]["counts"], {tf.OFI: 1, tf.NAME: 1})
            self.assertIsNone(row["review"]["flow_scope"]["fit_branch"])
            branch = row["review"]["flow_metrics"][data[i]["flow_choice"]["branch"]]
            self.assertEqual(branch["model"]["n"], 1)
            self.assertAlmostEqual(branch["model"]["mae_bps"], abs(row["label"]["error_bps"]))
            self.assertEqual(branch["paired"]["market"]["n"], 1)
            self.assertEqual(branch["paired"]["ofi"]["n"], 0)
        self.assertEqual(self.b.verify()["pending"], 0)


def sample(s):
    m, panels = s.models[""]
    out = {0: tf.issue(s, m, panels, 0)}
    for i, kwargs in (
        (1, dict(quote_done=None)),
        (4, dict(quote_done=7)),
        (7, dict(quote_at=None, trade_done=None)),
    ):
        if i == 7:
            _, _, ev = sf.original(i, "current")
            sf.stocks.deliver(s.root, s.pin, s.e.feed, sf.SETTINGS, ev)
            end = instant(sf.original(i, "current")[1].slot_end)
            s.e.shadow.prime(s.e, end + 7 * SEC)
        else:
            stage(s, i, **kwargs)
        out[i] = s.slot(i)
    for i in (0, 1, 4):
        assert out[i]["forecast"]["kind"] == "PREDICTION", out[i]["forecast"]
    assert out[7]["forecast"]["reason_codes"] == ["R09_NO_READY_FLOW"]
    s.e.execute(s.jobs["review", ""])
    s.e.execute(s.jobs["prepare", "v1"])
    return out
