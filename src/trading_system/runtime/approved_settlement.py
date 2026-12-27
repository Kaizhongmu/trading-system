"""Consume only previously issued shadow messages. Never sent back as intraday inputs."""
from __future__ import annotations
from math import erfc, expm1, isclose, sqrt

from ..calibration import log_score
from .. import slot_momentum, slot_volume, slot_opening, slot_residual, slot_flow, slot_reversal
from ..costs import cost_display, checked_cost
from ..core import canonical, check, instant, validate
from ..observations import log_bps
from ..slots import MINUTE, HORIZON
from . import approved_source as source, restrictions
from .approved_shadow import DAY, SLOT, _message
from . import flow_switch as switch
from .clock import et
from .inputs import names
from .outcomes import bind


def check_day(row):
    check(
        row["schema"] == source.VERSION
        and row["symbol"] == row["settings"]["symbol"]
        and row["orders"] is False
        and row["production"] is False
        and type(row["day_credit"]) is int
        and row["day_credit"] == 0
        and type(row["issued"]) is bool
        and type(row["slot_ready"]) is bool,
        "SHADOW_DAY",
    )
    if not row["issued"]:
        check(not row["slot_ready"] and row["gaps"] and "prior" not in row, "SHADOW_UNISSUED")
        return
    p, v = row["prior"], row["prior_envelope"]
    validate("communicate.envelope", v)
    validate("predictions.prior", p)
    check(
        row["day"] == p["target_session"]
        and row["symbol"] == p["instrument_id"]
        and v["snapshot_hash"] == bind(p)
        and v["payload_ref"] == "local:" + v["snapshot_hash"]
        and v["message_type"] == "predictions.prior"
        and v["consumer"] == "part2"
        and v["status"] == "READY"
        and v["is_shadow"]
        and not v["is_backfill"]
        and instant(v["as_of"]) == instant(p["cutoff_at"])
        and instant(row["received_at"])
        <= instant(row["at"])
        < instant(row["valid_until"])
        <= instant(v["valid_until"])
        and row["weekly"]["baseline"]["baseline_id"] == p["baseline_id"]
        and bind(row["sources"]["previous_close"]) == row["sources"]["previous_close_digest"],
        "SHADOW_PRIOR",
    )


class ExcludedOpening(ValueError):
    """Old directional drift results may only be mentioned as excluded in history."""


def checked(row, rec):
    """Verify the payload independently of transport before either reading or scoring."""
    check_day(row)
    return _checked(row, rec)


def historical_checker(row):
    """One read-only query, one activation. Still check each issue independently."""
    check_day(row)

    def status(rec):
        try:
            return _checked(row, rec)
        except ExcludedOpening:
            return None

    return status


def _checked(row, rec):
    row = switch.selected(row, rec)
    f, v = rec["forecast"], rec["envelope"]
    validate("predictions.forecast", f)
    # The premarket activation is immutable. An upgrade can report a stop
    # under its own version, but cannot issue forecasts against the old one.
    code = rec.get("code", v["versions"]["code"])
    check(
        source._pin(code)
        and (
            code == row["code"]
            or (f["kind"] == "NO_PREDICTION" and f["reason_codes"] == ["SHADOW_CODE_CHANGED"])
        ),
        "SHADOW_CODE_CHANGED",
    )
    check(
        rec["schema"] == source.VERSION
        and rec["day"] == row["day"] == f["target_session"]
        and rec["symbol"] == row["symbol"] == f["instrument_id"]
        and rec["selection"] == bind(row["settings"])
        and rec["orders"] is False
        and rec["production"] is False
        and type(rec["day_credit"]) is int
        and rec["day_credit"] == 0
        and type(rec["slot"]) is int
        and rec["slot"] >= 0
        and instant(rec["end"]) == instant(f["slot_end"])
        and canonical(v) == canonical(_message(row, rec, code=code)),
        "SHADOW_BINDING",
    )
    if f["kind"] != "PREDICTION":
        check(f["observed_at"] == rec["at"] and not rec.get("proof"), "SHADOW_STOP")
        return False
    features, proof = rec["features"], rec["proof"]
    validate("predictions.features", features)
    start, notice = instant(rec["end"]), instant(rec["at"])
    if "conditional" in row.get("frozen_model", {}):
        from .. import conditional_gate, realtime

        frozen = row["frozen_model"]
        conditional_gate.check_frozen(frozen, row["prior"])
        major = realtime._new_event(
            features["flag_updates"],
            rec["flags"],
            opening=et(row["day"], "09:30"),
            end=start,
            minutes=2,
            threshold=frozen["threshold"],
        )
        check([f["g_branch"], f["g"]] == frozen["news" if major else "normal"], "SHADOW_FIT_CHANGED")
    check("validity" not in rec or rec["validity"] is not None, "SHADOW_VALIDITY")
    signal = {
        k: f[k] for k in ("instrument_id", "target_session", "slot_minutes", "slot_end", "quality_ref")
    }
    check(
        row["issued"]
        and row["slot_ready"]
        and row["settings"]["minutes"] == f["slot_minutes"] == 2
        and start == et(row["day"], "09:30") + (rec["slot"] + 1) * 2 * MINUTE
        and start + HORIZON == instant(f["horizon_end"])
        and proof["slot"] == rec["slot"]
        and proof["opening_pin"] == row["opening_pin"]
        and proof["reviewer"] == row["reviewer"]
        and f["issued_at"] == rec["at"]
        and start <= instant(proof["verified_at"]) <= instant(rec["input_cutoff"]) <= notice
        and (notice - start).total_seconds() * 1000 == f["latency_ms"]
        and notice
        < instant(rec["expires_at"])
        == source.expires_at(start, row, proof, rec.get("validity"))
        and (notice - start).total_seconds() <= 10
        and f["forecast_id"] == bind([row["model_digest"], signal, proof["receipt"], f["issued_at"]])
        and features["feature_snapshot_id"] == f["feature_snapshot_id"]
        and features["prior_card_id"] == f["prior_card_id"] == row["prior"]["prior_card_id"]
        and features["rule_version"] == row["rule_version"]
        and instant(features["slot_end"]) == start,
        "SHADOW_SNAPSHOT",
    )
    phase = slot_opening.checked(row, rec)
    opening_ref = phase["reference"] if phase and phase["waiting"] else None
    slot_momentum.reviewed(row, features, proof)
    slot_volume.checked(row, rec)
    slot_residual.checked(row, rec)
    slot_flow.checked(row, rec)
    slot_reversal.checked(row, rec)
    if "ofi_control" in rec:
        from .approved_flow import checked as flow_checked

        flow_checked(row, rec)
    if "market_control" in rec:
        control = rec["market_control"]
        check(
            control["schema"] == "market-beta/1"
            and control["forecast_id"] == f["forecast_id"]
            and control["slot"] == rec["slot"]
            and control["at"] == f["issued_at"]
            and control["end"] == f["slot_end"]
            and control["sigma_bps"] == f["sigma_6min_bps"]
            and control["baseline_id"] == row["prior"]["baseline_id"]
            and control["beta"] == row["weekly"]["baseline"]["beta_market"]["estimate"]
            and control["stop_ref"] == rec["anchors"]["market"]["bar_hash"]
            and control["stop_price"] == rec["anchors"]["market"]["close"]
            and control["observed_bps"] == log_bps(control["start_price"], control["stop_price"])
            and control["mean_bps"] == control["beta"] * control["observed_bps"],
            "SHADOW_MARKET_CHANGED",
        )
    value = f["drift_bps"] + sum(x["contribution_bps"] for x in f["contributions"])
    cost = f["cost"]
    cost_proof = rec.get("cost_proof")
    excluded = False
    if cost_proof is None:
        check(cost == cost_display(value, None, None), "SHADOW_COST_UNVERIFIED")
    else:
        c = cost_proof
        amount = checked_cost(
            c["cost"],
            instrument_id=row["symbol"],
            time_bucket=str(rec["slot"]),
            as_of=c["available_at"],
            method="historical_median",
        )
        ordinary = cost_display(value, amount, c["verified_ref"])
        excluded = bool(opening_ref and ordinary["outcome"] == "COVERED" and cost == ordinary)
        check(
            amount is not None
            and c["round_trip_bps"] == amount
            and c["pressure_bps"] >= amount
            and c["instrument_id"] == row["symbol"]
            and c["slot"] == rec["slot"]
            and c["minute_ref"] == rec["anchors"]["equity"]["bar_hash"]
            and source._pin(c["digest"])
            and c["verified_ref"] in proof["approved_refs"]
            and start
            <= instant(c["available_at"])
            <= instant(c["cutoff"])
            <= instant(features["available_at"])
            <= instant(proof["verified_at"])
            <= notice
            < instant(c["valid_until"])
            and (excluded or cost == slot_opening.cost(ordinary, opening_ref)),
            "SHADOW_COST_UNVERIFIED",
        )
    if excluded:
        raise ExcludedOpening("R02_OPENING_DIRECTION")
    covered = cost.get("round_trip_cost_bps") is not None and abs(value) > cost["round_trip_cost_bps"]
    check(
        value == f["r_hat_bps"]
        and isclose(f["r_hat_percent"], 100 * expm1(value / 10000), abs_tol=1e-12)
        and isclose(f["p_up"], 0.5 * erfc(-value / f["sigma_6min_bps"] / sqrt(2)), abs_tol=1e-12)
        and (cost["outcome"] == "COVERED") == covered
        and cost["direction"]
        == (("UP" if value > 0 else "DOWN") if covered and not opening_ref else "NONE"),
        "SHADOW_NUMBERS",
    )
    return True


def _bar(feed, row, symbol, stamp, at):
    settings = row["settings"]
    b = feed.price(symbol, row["day"], at, end=stamp.isoformat())
    check(
        b is not None
        and instant(b["end"]) == stamp
        and instant(b["start"]) == stamp - MINUTE
        and b.get("approval") == row["minute_pin"]
        and instant(b["available_at"]) <= instant(at),
        "SHADOW_LABEL_GAP",
    )
    source.check_import(feed, settings, row["minute_pin"], stamp, b, at)
    return b


def _basis(a, b):
    return all(
        a[k] == b[k]
        for k in ("symbol", "source", "price_basis", "adjustment_version", "venue_scope", "currency")
    )


def minute_label(feed, row, rec, at):
    check(checked(row, rec), "SHADOW_UNISSUED")
    switch.verify_record(feed.book, rec["day"] + "/" + str(rec["slot"]), rec)
    row = switch.selected(row, rec)
    if "primary_flow" in rec:
        source.checked_trade(feed, row, rec)
    if "reversals" in rec:
        check(source.reversals_from_feed(feed, row, rec) == rec["reversals"], "R02_REVERSAL_PRICES")
    if "residual" in rec:
        check(source.residual_from_feed(feed, row, rec) == rec["residual"], "R02_RESIDUAL_PRICES")
    if rec.get("cost_proof"):
        source.verify_cost(feed, row, rec, rec["input_cutoff"])
    f = rec["forecast"]
    start, stop = instant(rec["end"]), instant(f["horizon_end"])
    check(instant(at) >= stop, "SHADOW_UNMATURED")
    points, prices = {}, {}
    for role, symbol in zip(("equity", "market", "sector"), names(row["settings"])):
        base = rec["anchors"][role]
        first = _bar(feed, row, symbol, start, rec["input_cutoff"])
        check(base == source.anchor(first), "SHADOW_ANCHOR")
        if "validity" in rec:
            check(rec["validity"]["anchors"][role] == first["valid_until"], "SHADOW_VALIDITY")
        # Preserve the price actually used at issue. A halt or resumption
        # confirming its own minute was interrupted invalidates this pair.
        check(
            not restrictions.window_interrupted(
                feed, symbol, row["day"], at, start - MINUTE, start, row["settings"]["peers"]
            ),
            "SHADOW_ANCHOR_INTERRUPTED",
        )
        check(
            not restrictions.window_interrupted(
                feed, symbol, row["day"], at, start, stop, row["settings"]["peers"]
            ),
            "SHADOW_WINDOW_INTERRUPTION",
        )
        bars = [_bar(feed, row, symbol, start + i * MINUTE, at) for i in range(1, 7)]
        check(all(_basis(base, b) for b in bars), "SHADOW_LABEL_BASIS")
        prices[role] = source.anchor(bars[-1])
        points[role] = log_bps(base["close"], bars[-1]["close"])
    y = points["equity"]
    controls = {
        "zero": 0.0,
        "drift": f["drift_bps"],
        "unit_gate": f["drift_bps"] + sum(v["contribution_bps"] / f["g"] for v in f["contributions"]),
    }
    if "market_control" in rec:
        frozen = rec["market_control"]
        check(source.market_from_feed(feed, row, rec) == frozen, "SHADOW_MARKET_CHANGED")
        controls["market"] = frozen["mean_bps"]
    if rec.get("ofi_control", {}).get("mean_bps") is not None:
        controls["ofi"] = rec["ofi_control"]["mean_bps"]
    sigma = f["sigma_6min_bps"]
    return dict(
        schema=source.VERSION,
        forecast_id=f["forecast_id"],
        start=rec["end"],
        end=f["horizon_end"],
        available_at=at,
        prices=prices,
        realized=points,
        actual_bps=y,
        error_bps=y - f["r_hat_bps"],
        log_score=log_score(y, f["r_hat_bps"], sigma),
        controls={
            k: dict(mean_bps=v, error_bps=y - v, log_score=log_score(y, v, sigma))
            for k, v in controls.items()
        },
    )


def daily_label(feed, row, session, at):
    check_day(row)
    check(row["issued"] and instant(at) >= instant(session["close_at"]), "SHADOW_UNMATURED")
    start, stop = instant(session["open_at"]), instant(session["close_at"])
    spans = restrictions.trade_spans(feed, row["symbol"], row["day"], at, row["settings"]["peers"])
    check(not restrictions.crosses(spans, start, stop), "SHADOW_DAY_INTERRUPTION")
    a = _bar(feed, row, row["symbol"], start + MINUTE, at)
    b = _bar(feed, row, row["symbol"], stop, at)
    check(_basis(a, b), "SHADOW_LABEL_BASIS")
    p = row["prior"]
    previous = row["sources"]["previous_close"]
    check(
        previous["session_date"] == session["previous_session"]
        and previous["instrument_id"] == row["symbol"]
        and p["previous_close"] == previous["close"]
        and all(
            previous[k] == b[k] for k in ("currency", "price_basis", "venue_scope", "adjustment_version")
        ),
        "SHADOW_LABEL_BASIS",
    )
    realized = dict(
        overnight=log_bps(previous["close"], a["open"]),
        intraday=log_bps(a["open"], b["close"]),
        close=log_bps(previous["close"], b["close"]),
    )
    forecast = dict(
        overnight=p["mu_on_bps"], intraday=p["mu_id_bps"], close=p["mu_on_bps"] + p["mu_id_bps"]
    )
    return dict(
        schema=source.VERSION,
        prior_card_id=p["prior_card_id"],
        available_at=at,
        previous_close=previous["close"],
        open=a["open"],
        close=b["close"],
        first_bar=a["bar_hash"],
        last_bar=b["bar_hash"],
        realized=realized,
        errors={k: v - forecast[k] for k, v in realized.items()},
    )


def endpoint_gap(book, session, at, *, settling=False):
    """The approved daily label uses two minute originals even on a day with no slot issues."""
    from .minute_resume import stream_veto, window_veto

    first = instant(session["open_at"]) + MINUTE
    last = instant(session["close_at"])
    for end in (first, last):
        reason = window_veto(book, end, end, at)
        if not reason and settling:
            reason = stream_veto(book, end, at)
        if reason:
            return reason
    return None


def settle(e, at, day, job):
    b = e.b
    n = 0
    gaps = set()
    row = b.read(DAY, day)
    if not row or not row["issued"]:
        return dict(matured=0)
    begin = et(day, "00:00").isoformat()
    for key, rec, _ in b.rows(SLOT, at, labeled=False, after=begin):
        if (
            rec["day"] != day
            or rec["forecast"]["kind"] != "PREDICTION"
            or instant(rec["forecast"]["horizon_end"]) > instant(at)
        ):
            continue
        try:
            from .minute_resume import settlement_gap

            label = minute_label(e.feed, row, rec, at)
            start, end = instant(rec["end"]), instant(rec["forecast"]["horizon_end"])
            if reason := settlement_gap(b, start, end, at):
                gaps.add(reason)
                continue
        except source.ERRORS as exc:
            gaps.add(source.reason(exc))
            continue
        b.label(SLOT, key, label)
        n += 1
    if (
        instant(at) >= instant(e.dates[day]["close_at"])
        and not b.conn.execute("SELECT 1 FROM labels WHERE topic=? AND id=?", (DAY, day)).fetchone()
    ):
        try:
            label = daily_label(e.feed, row, e.dates[day], at)
            if reason := endpoint_gap(b, e.dates[day], at, settling=True):
                gaps.add(reason)
            else:
                b.label(DAY, day, label)
        except source.ERRORS as exc:
            gaps.add(source.reason(exc))
    if job == "review":
        from .approved_feedback import REVIEW, review

        b.send(REVIEW, day, review(e, row, at, gaps))
    return dict(matured=n, settlement_gaps=sorted(gaps))
