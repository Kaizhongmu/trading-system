"""Consume only previously issued shadow messages. Never sent back as intraday inputs."""
from __future__ import annotations
from math import erfc, expm1, isclose, sqrt

from ..calibration import log_score
from ..core import canonical, check, instant, validate
from ..observations import log_bps
from ..slots import MINUTE, HORIZON
from . import approved_source as source, restrictions
from .approved_shadow import DAY, SLOT, _message
from .clock import et
from .inputs import names
from .metrics import scores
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


def checked(row, rec):
    """Verify the payload independently of transport before either reading or scoring."""
    check_day(row)
    f, v = rec["forecast"], rec["envelope"]
    validate("predictions.forecast", f)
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
        and canonical(v) == canonical(_message(row, rec, code=row["code"])),
        "SHADOW_BINDING",
    )
    if f["kind"] != "PREDICTION":
        check(f["observed_at"] == rec["at"] and not rec.get("proof"), "SHADOW_STOP")
        return False
    features, proof = rec["features"], rec["proof"]
    validate("predictions.features", features)
    start, notice = instant(rec["end"]), instant(rec["at"])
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
        == min(start + 2 * MINUTE, instant(row["valid_until"]), instant(proof["valid_until"]))
        and f["forecast_id"] == bind([row["model_digest"], signal, proof["receipt"], f["issued_at"]])
        and features["feature_snapshot_id"] == f["feature_snapshot_id"]
        and features["prior_card_id"] == f["prior_card_id"] == row["prior"]["prior_card_id"]
        and features["rule_version"] == row["rule_version"]
        and instant(features["slot_end"]) == start,
        "SHADOW_SNAPSHOT",
    )
    value = f["drift_bps"] + sum(x["contribution_bps"] for x in f["contributions"])
    cost = f["cost"]
    covered = cost.get("round_trip_cost_bps") is not None and abs(value) > cost["round_trip_cost_bps"]
    check(
        value == f["r_hat_bps"]
        and isclose(f["r_hat_percent"], 100 * expm1(value / 10000), abs_tol=1e-12)
        and isclose(f["p_up"], 0.5 * erfc(-value / f["sigma_6min_bps"] / sqrt(2)), abs_tol=1e-12)
        and (cost["outcome"] == "COVERED") == covered
        and cost["direction"] == (("UP" if value > 0 else "DOWN") if covered else "NONE"),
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
    f = rec["forecast"]
    start, stop = instant(rec["end"]), instant(f["horizon_end"])
    check(instant(at) >= stop, "SHADOW_UNMATURED")
    points, prices = {}, {}
    for role, symbol in zip(("equity", "market", "sector"), names(row["settings"])):
        base = rec["anchors"][role]
        check(base == source.anchor(_bar(feed, row, symbol, start, rec["input_cutoff"])), "SHADOW_ANCHOR")
        spans = restrictions.trade_spans(feed, symbol, row["day"], at, row["settings"]["peers"])
        check(not restrictions.crosses(spans, start, stop), "SHADOW_WINDOW_INTERRUPTION")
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
            label = minute_label(e.feed, row, rec, at)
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
            b.label(DAY, day, label)
        except source.ERRORS as exc:
            gaps.add(source.reason(exc))
    if job == "review":
        triples = [
            (v["actual_bps"], r["forecast"]["r_hat_bps"], r["forecast"]["sigma_6min_bps"])
            for _, r, v in b.rows(SLOT, at, labeled=True, after=begin)
            if r["day"] == day
        ]
        b.send(
            "approved_review",
            day,
            dict(
                day=day,
                symbol=row["symbol"],
                at=at,
                metrics=scores(triples),
                model=row.get("model_digest"),
                day_credit=0,
                gaps=sorted(gaps),
                orders=False,
                production=False,
            ),
        )
    return dict(matured=n, settlement_gaps=sorted(gaps))
