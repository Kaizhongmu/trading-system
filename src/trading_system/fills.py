"""Offline Q31 execution audit. No orders. Forecast horizon and fills stay separate.

The independent caller checks permission, source identity, complete executable
sequence (including exclusions and interruptions), adjustment history and the
original, same-stock/same-bucket slippage sample. A digest binds the reviewed
inputs but does not establish any permission or authenticity on its own.
"""
from __future__ import annotations

from datetime import timedelta
from fractions import Fraction
from math import ceil
from statistics import median

from .baseline import _number, _references
from .core import canonical, check, digest, instant, validate
from .costs import checked_cost, cost_display
from .observations import log_bps
from .sessions import validate_session
from .slots import HORIZON, latency_status, step


def _quantiles(values, method):
    """No implicit choice of interpolation for S36 stress reporting."""
    xs = sorted(Fraction(str(_number(x))) for x in values)
    check(xs and xs[0] >= 0, "NO_SLIPPAGE_SAMPLE")
    if method == "nearest_rank":
        upper = xs[ceil(Fraction(3 * len(xs), 4)) - 1]
    else:
        check(method == "linear", "QUANTILE_POLICY")
        pos, rest = divmod(3 * (len(xs) - 1), 4)
        upper = xs[pos] if not rest else xs[pos] + Fraction(rest, 4) * (xs[pos + 1] - xs[pos])
    return float(median(xs)), float(upper)


def _cost_pair(costs, issuer, bucket, issued, samples, method):
    check(len(costs) == 2, "COST_PAIR")
    estimates = tuple(checked_cost(c, instrument_id=issuer, time_bucket=bucket,
                                   as_of=issued, method=m) for c, m in
                      zip(costs, ("historical_median", "stress_p75")))
    if None in estimates:
        return None
    main, stress = costs
    check(all(main[k] == stress[k] for k in ("spread_bps", "cost_version",
                                             "sample_ref", "sample_count", "as_of"))
          and len(samples) == main["sample_count"], "STRESS_SCOPE")
    ids = set()
    for row in samples:
        _references(row["id"])
        check(row["id"] not in ids and row["instrument_id"] == issuer
              and row["time_bucket"] == bucket
              and instant(row["available_at"]) <= instant(main["as_of"]), "SLIPPAGE_SCOPE")
        ids.add(row["id"])
    for key in ("entry_slippage_bps", "exit_slippage_bps"):
        check(_quantiles([s[key] for s in samples], method) == (main[key], stress[key]),
              "SLIPPAGE_QUANTILE")
    return estimates


def _first_pair(times, issued, close):
    """Ordered executable instants. Same-stamp priority requires explicit evidence."""
    entry = None
    for i, at in enumerate(times):
        if at > close:
            break
        if entry is None:
            if at == issued:
                return None, "AMBIGUOUS_ENTRY_ORDER"
            if at > issued:
                entry = (i, at)
        elif at >= entry[1] + HORIZON:
            return (entry[0], i), None
    return None, "NO_REGULAR_EXIT" if entry is not None else "NO_REGULAR_ENTRY"


def _schedule(forecast, session, as_of):
    validate("predictions.forecast", forecast)
    check(forecast["kind"] == "PREDICTION", "NO_FORECAST")
    validate_session(session, forecast["issued_at"])
    check(session["session_type"] != "closed"
          and session["session_date"] == forecast["target_session"], "FILL_SESSION")
    opening, close = instant(session["open_at"]), instant(session["close_at"])
    slot, issued = instant(forecast["slot_end"]), instant(forecast["issued_at"])
    check(opening < slot and (slot - opening) % step(forecast["slot_minutes"]) == timedelta()
          and latency_status(issued - slot) == "READY"
          and slot + HORIZON == instant(forecast["horizon_end"]) <= close
          and slot + HORIZON <= instant(as_of), "FILL_CLOCK")
    return opening, slot, issued, close


def execution(forecast, *, session, tape, costs, samples, time_bucket, p75_method,
              as_of, verified_digest):
    """Use a complete regular-session tape of executable, comparable prices.

    A tape is a mapping with instrument_id, session_date, source_ref,
    adjustment_version, corporate_action_as_of, price_basis, complete_through,
    available_at, interruptions and points. Each point holds at, session and
    adjusted_price, in the pre-reviewed source order. Interruptions are closed
    halt/resumption or data-gap intervals. Do not net the spread twice.
    """
    check(digest(canonical([forecast, session, tape, costs, samples, time_bucket,
                            p75_method, as_of])) == verified_digest, "EXECUTION_BINDING")
    opening, slot, issued, close = _schedule(forecast, session, as_of)
    instrument = forecast["instrument_id"]
    _references(tape["source_ref"], tape["adjustment_version"], time_bucket)
    check(tape["instrument_id"] == instrument and tape["session_date"] == session["session_date"]
          and tape["price_basis"] == "adjusted"
          and instant(tape["corporate_action_as_of"]) <= issued, "FILL_BASIS")
    through = instant(tape["complete_through"])
    check(slot <= through <= instant(tape["available_at"]) <= instant(as_of), "FILL_AVAILABILITY")
    estimates = _cost_pair(costs, instrument, time_bucket, forecast["issued_at"], samples, p75_method)
    if estimates is None:
        return dict(status="UNAVAILABLE", reason="MISSING_COST_EVIDENCE")
    cost, stress = estimates
    prediction = _number(forecast["r_hat_bps"])
    decision = forecast["cost"]
    check(decision == cost_display(prediction, cost, decision.get("cost_ref", "")), "SIGNAL_COST")
    sign = {"UP": 1, "DOWN": -1, "NONE": 0}[decision["direction"]]
    if not sign:
        return dict(status="UNAVAILABLE", reason="NO_DIRECTION")
    points = tape["points"]
    times = tuple(instant(point["at"]) for point in points)
    check(all(opening <= at <= min(close, through) and point["session"] == "regular"
              for point, at in zip(points, times)) and all(
                  left <= right for left, right in zip(times, times[1:])), "FILL_SEQUENCE")
    pair, reason = _first_pair(times, issued, close)
    if pair is None:
        return dict(status="UNAVAILABLE", reason=reason)
    entry, exit_index = pair
    for left, right in tape["interruptions"]:
        start, end = instant(left), instant(right)
        check(start <= end, "INTERRUPTION_ORDER")
        if start <= times[exit_index] and end >= slot:
            return dict(status="UNAVAILABLE", reason="INTERRUPTED")
    gross = sign * _number(log_bps(points[entry]["adjusted_price"],
                                   points[exit_index]["adjusted_price"]))
    return dict(status="MEASURED", entry_at=points[entry]["at"], exit_at=points[exit_index]["at"],
                cost_version=costs[0]["cost_version"], adjustment_version=tape["adjustment_version"],
                gross_bps=gross, net_bps=_number(gross - cost),
                pressure_75_bps=_number(gross - stress))
