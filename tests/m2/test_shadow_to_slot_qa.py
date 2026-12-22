"""Cross-phase unit arithmetic. No business records, signatures or performance evidence."""
from test_shadow_contract_qa import (
    _sibling,
    consumed,
    runwk,
    prepare,
    build_shadow_prior,
    day,
    days,
    sy,
    sessions,
    asof,
    freeze,
    decision_ref,
)
import unittest
from trading_system.health import Signal, Guard
from trading_system.realtime import Replay
from trading_system.factor_delivery import DECISION, series_ref
from trading_system.seasonality import normalize_seasonal
from trading_system.observations import log_bps
from trading_system.factor_delivery import RULE


controls = _sibling("slot_controls", "m3/test_factor_delivery.py")
pin, point, minutes = controls.pin, controls.point, controls.minutes
validation = controls.validation


def m3(card, asof3="2026-03-31T08:35:00-04:00", audit3="2026-03-31T08:31:00-04:00", model_ref=None):
    before = [s for s in days[:-1] if s["session_type"] == "regular"][-252:]
    feeds = {
        k: dict(
            instrument_id=v,
            source_ref=k,
            venue_scope="v",
            currency="USD",
            adjustment_version="a" if k == "equity" else None,
        )
        for k, v in [("equity", sy), ("market", "m"), ("sector", "s")]
    }
    roster = {sy: dict(market_index="m", sector_index="s", peers=["b", "c"])}
    evaluation, family = validation(before)
    rw = dict(
        decision=DECISION,
        feeds=feeds,
        roster=roster,
        evaluation=evaluation,
        method_ref=decision_ref("R02"),
        family=family,
        t22=0.05,
        training_end=before[-1]["close_at"],
        fit_at="2026-03-31T05:00:00-04:00",
        reviewed_at=audit3,
    )
    clock = dict(sessions=sessions, cutoff_at=asof, frozen_at=freeze)
    dl = dict(minutes=minutes(day, feeds), history={})
    key = "spread_bps"
    ref = series_ref(sy, key, feeds)
    pts = [
        point(row, bucket, ref, feeds, i % 10)
        for bucket in range(3)
        for i, row in enumerate(before)
    ]
    dl["history"][key] = pts
    cur = point(day, 0, ref, feeds, 3)
    z = normalize_seasonal(
        cur, pts, sessions=sessions, fit_at=rw["fit_at"], series_ref=ref, binary=False
    )["value"]
    end = cur["slot_end"]
    fct = [
        dict(
            factor_id=key,
            source_bar_end=end,
            effective_from=end,
            value=dict(
                transform="WINSOR_Z", z=z, r02_decision_ref=DECISION, raw=3, reference_ref=ref
            ),
        )
    ]
    coeff = [dict(factor_id=key, weight_bps=1, uncertainty_ref="u")]
    model = dict(
        run_id="run",
        part1_snapshot_ref=model_ref or card["prior_card_id"],
        feature_snapshot_ref="f",
        training_window_ref="w",
        rule_version=RULE,
        candidate_model_version="m",
        task=dict(kind="RECHECK", comparison_ref="c"),
        coefficients={k: coeff for k in card["regime"]},
        g=dict(mode="FALLBACK", value=1, reason="test"),
        training_sessions=252,
        training_observations=252,
        uncertainty_ref="u",
        g_diagnostics_ref="g",
        evaluation_id="e",
        review_ref="r",
        disposition="PROPOSE_SHADOW",
        reason="test",
    )
    f = dict(
        instrument_id=sy,
        target_session=day["session_date"],
        slot_minutes=2,
        slot_end=end,
        prior_card_id=card["prior_card_id"],
        last_bar_start=day["open_at"],
        last_bar_end=end,
        received_at=end,
        available_at=end,
        feature_snapshot_id="f",
        rule_version=RULE,
        ofi_mode="MISSING",
        order_flow_quality_ref="o",
        realized_overnight_bps=log_bps(card["previous_close"], 100),
        r_sofar_bps=log_bps(100, 102),
        factors=fct,
        flag_updates=[],
    )
    inputs = [card, day, model, {}, asof3, 2, 0.8]
    rw.update(
        input_hash=pin(inputs + [clock]),
        history={key: {"0": pin(pts)}},
        training_digest=pin([model, evaluation, family, 0.05]),
    )
    rw["prior_route"] = ["daily", "part2"]
    rw["prior_envelope"] = dict(
        message_id="prior", run_id="day", parent_run_id="week", producer="daily",
        consumer="part2", message_type="predictions.prior", schema_version="0.1.0",
        payload_ref="local:" + pin(card), snapshot_hash=pin(card), as_of=asof,
        available_at=consumed, generated_at=consumed, ingested_at=consumed, effective_from=consumed,
        valid_until=day["close_at"], time_zone="America/New_York",
        calendar_version=day["calendar_version"], versions=dict(data="d", code="c", model="m",
        rules=RULE, parameter="RUN-01.6", prompt=None, factor=None), input_snapshot_refs=["b"],
        status="READY", reason_codes=[], missing_fields=[], quality_ref="quality",
        is_backfill=False, is_shadow=True, review_ref="review", approval_ref=None, depends_on=[])
    gates = [
        "quality", "review", pin([rw["prior_route"], rw["prior_envelope"]]),
        "g",
        "r",
        card["agent3_review_ref"],
        "eval",
        pin(roster),
        rw["training_digest"],
        pin(rw),
    ]
    verified = pin(inputs + [gates, clock, rw])
    replay = Replay(
        prior=card,
        session=day,
        model=model,
        table={},
        as_of=asof3,
        slot_minutes=2,
        threshold=0.8,
        gate_evidence=gates,
        clock=clock,
        verified_digest=verified,
        factor_review=rw,
    )
    signal = Signal(sy, day["session_date"], 2, end, "q")
    health = {k: dict(end=end, available_at=end, status="READY") for k in feeds}
    f.update(market_snapshot_ref=pin(dl["minutes"]), transform_audit_ref=pin(dl))
    refs = {DECISION, "o", f["market_snapshot_ref"], f["transform_audit_ref"], ref}
    slot = [verified, vars(signal), health, False, True, f, None, None, None, {}, sorted(refs), end]
    result = replay.evaluate(
        signal,
        guard=Guard({}),
        health=health,
        halted=False,
        warm=True,
        features=f,
        cost=None,
        cost_ref=None,
        bucket=None,
        flags={},
        approved_refs=refs,
        at=end,
        receipt=pin(slot + [dl]),
        delivery=dl,
    )

    return result


class CheckTiming(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.card = build_shadow_prior(**prepare(*runwk()))["prior_card"]

    def test_closed_slot_is_offline(self):
        result = m3(self.card)
        self.assertIsNotNone(result["diagnostic"])
        self.assertEqual(result["message"]["reason_codes"], ["OFFLINE_ONLY"])
        self.assertFalse(result["published"])

    def test_before_daily_replay_must_fail(self):
        with self.assertRaises(ValueError):
            m3(self.card, asof3="2026-03-31T07:30:00-04:00", audit3="2026-03-31T07:00:00-04:00")

    def test_prior_method_substitution_must_fail(self):
        with self.assertRaises(ValueError):
            m3(dict(self.card, calibration=dict(self.card["calibration"], version="unrelated")))


if __name__ == "__main__":
    unittest.main()
