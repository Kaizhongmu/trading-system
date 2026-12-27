"""Isolated six-minute comparator. Change only the incumbent drift.

Test a partial reversal of the last closed slot's market/sector residual.
No returns after the decision, realized volatility, labels, or quote proxies
are read here. The coefficients are fixed hypotheses, not fitted estimates.
"""
from __future__ import annotations

from math import erfc, sqrt
from pathlib import Path

from ..core import ET, check, decode, instant
from ..slots import HORIZON, latency_status, step
from .signal_factors import number, pin
from .signal_kernel import verified


# A parameter change requires another named trial, even on a process restart.
PARAMETERS = "372eec543bdf925c8b7649c821fa118c6d746db2cdb1107d3b4ff793e2225b64"


class MissingSpecification(ValueError):
    """Only the optional comparison must stop when its frozen inputs are missing."""


_LOAD = object()


def freeze_parameters():
    """Read once at activation, never reuse a different run's file contents."""
    path = Path(__file__).resolve().parents[3] / "config/parameters/minute-residual-v1.json"
    try:
        spec = decode(path.read_bytes())
        return spec if pin(spec) == PARAMETERS else None
    except (OSError, ValueError):
        return None


def _closed_slot(p, card, features, at):
    """Bind the three feed receipts to the same signed, pre-label feature packet."""
    check(
        verified(p)
        and verified(features)
        and not p["gaps"]
        and not features["gaps"]
        and p["features_digest"] == features["digest"]
        and p["card_version"] == features["card_version"] == card["version"]
        and features["card_digest"] == pin(card)
        and p["day"] == features["day"] == card["target"]
        and features["scope"][0] == card["symbol"]
        and p["issued_at"] == at
        and p["input_cutoff"] == features["available_at"],
        "RESIDUAL_BINDING",
    )
    slot, width, duration = p["slot"], features["scope"][3], features["duration"]
    end, cutoff, issued = instant(p["slot_end"]), instant(p["input_cutoff"]), instant(at)
    opening = end - (slot + 1) * step(width)
    offset = (slot + 1) * width
    local = opening.astimezone(ET)
    check(
        type(slot) is int
        and slot >= 0
        and slot == features["slot"]
        and type(duration) is int
        and offset + 6 <= duration <= 390
        and local.date().isoformat() == p["day"]
        and (local.hour, local.minute, local.second, local.microsecond) == (9, 30, 0, 0)
        and instant(features["slot_end"]) == end <= cutoff <= issued
        and latency_status(issued - end) == "READY"
        and instant(p["horizon_end"]) == end + HORIZON,
        "RESIDUAL_WINDOW",
    )
    for name in ("symbol", "market", "sector"):
        feed = features["quality"]["feeds"][name]
        check(
            feed["bars"] == offset
            and instant(feed["end"]) == end
            and end <= instant(feed["available_at"]) <= cutoff,
            "RESIDUAL_FEED",
        )
    raw = features["raw"]
    stock, market, sector, residual = (raw[k + "_bps"] for k in ("slot", "market", "sector", "residual"))
    bm, bs = card["beta_market"], card["beta_sector"]
    check(
        all(number(v) for v in (stock, market, sector, bm, bs, residual))
        and stock - bm * market - bs * sector == residual,
        "RESIDUAL_INPUT",
    )
    return offset, duration, residual


def residual_comparison(mode, prediction, card, features, *, at, parameters=_LOAD):
    """Return only a same-issue research record. An ineligible row stays absent."""
    p = prediction
    if (
        mode not in ("fixture", "replay")
        or not card
        or not card.get("day_slot")
        or not p
        or p.get("mean_bps") is None
        or p.get("model_used") == "WARMUP_DRIFT"
        or any(p.get(k) is not False for k in ("production", "published", "orders"))
    ):
        return None
    try:
        offset, duration, residual = _closed_slot(p, card, features, at)
        risk, rank = p["sigma_bps"], card.get("q_sigma")
        check(
            number(risk)
            and risk > 0
            and number(p["mean_bps"])
            and number(p["drift"])
            and (rank is None or (number(rank) and 0 <= rank <= 1)),
            "RESIDUAL_SCALE",
        )
    except (KeyError, IndexError, TypeError, ValueError, OverflowError):
        return None

    spec = freeze_parameters() if parameters is _LOAD else parameters
    if not isinstance(spec, dict) or pin(spec) != PARAMETERS:
        raise MissingSpecification("RESIDUAL_SPEC_UNAVAILABLE")
    # Match metrics._slices, using the actual session length on short days.
    phase = (
        "open"
        if offset < spec["opening_minutes"]
        else ("close" if offset >= duration - spec["closing_minutes"] else "middle")
    )
    state = "unknown" if rank is None else "low" if rank < spec["risk_split"] else "high"
    weight = spec["reversal_fraction"]
    if phase != "middle":
        weight *= spec["edge_multiplier"]
    if state != "low":
        weight *= spec["high_or_unknown_multiplier"]
    cap = spec["cap_sigma"] * risk
    drift = min(cap, max(-cap, -weight * residual))
    mean = (p["mean_bps"] - p["drift"]) + drift
    if not number(mean):
        return None
    return dict(
        version=spec["version"],
        parameters=PARAMETERS,
        issued_at=at,
        primary=p["digest"],
        card=card["version"],
        phase=phase,
        risk_state=state,
        residual_bps=residual,
        reversal_fraction=weight,
        drift=drift,
        sigma_bps=risk,
        mean_bps=mean,
        p_up=0.5 * erfc(-mean / risk / sqrt(2)),
    )


def recorded(mode, row, daily):
    """Audit with the in-book activation, never with today's parameter file."""
    trial = row.get("residual_comparison")
    if trial and trial == residual_comparison(
        mode,
        row["prediction"],
        daily["card"],
        row["features"],
        at=row["at"],
        parameters=daily.get("minute_residual_parameters"),
    ):
        return trial
    return None
