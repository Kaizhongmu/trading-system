"""Shared Q31/S36 cost identity and display suppression. No order interface."""
from __future__ import annotations

from decimal import Decimal
from fractions import Fraction
from math import isfinite

from .core import check, instant, validate


def _exact(v):
    check(type(v) in (float, int) and isfinite(v), "COST_VALUE")
    return Fraction(Decimal(str(v)))


def checked_cost(payload, *, instrument_id, time_bucket, as_of, method):
    """Caller verifies same-instrument historical sample, approval and time bucket."""
    validate("markets.cost", payload)
    check(instrument_id.strip() and time_bucket.strip() and payload["cost_version"].strip()
          and payload["instrument_id"] == instrument_id and payload["time_bucket"] == time_bucket
          and instant(payload["as_of"]) <= instant(as_of), "COST_SCOPE")
    check(method in ("historical_median", "stress_p75"), "COST_METHOD")
    if payload["method"] == "unavailable":
        return None
    check(payload["method"] == method and payload["sample_ref"].strip()
          and type(payload["sample_count"]) is int, "COST_BASIS")
    total = payload["round_trip_bps"]
    parts = (payload[key] for key in ("spread_bps", "entry_slippage_bps", "exit_slippage_bps"))
    check(sum(map(_exact, parts)) == _exact(total), "COST_TOTAL")
    return total


def cost_display(predicted_bps, cost, ref):
    prediction = _exact(predicted_bps)
    if cost is None:
        return dict(outcome="UNKNOWN", direction="NONE", reason="UNVERIFIED_COST")
    check(ref.strip() and _exact(cost) >= 0, "COST_REFERENCE")
    enough = abs(prediction) > _exact(cost)
    return dict(round_trip_cost_bps=cost, cost_ref=ref,
                outcome="COVERED" if enough else "BELOW_COST",
                direction=("UP" if prediction > 0 else "DOWN") if enough else "NONE")
