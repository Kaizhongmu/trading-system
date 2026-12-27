"""Single member of an authenticated development day, using only its own forecast clock."""
from __future__ import annotations

from collections import Counter
from math import isfinite, sqrt
from statistics import fmean

from .. import historical_factors, history_fit, minute_replay, replay_beta as beta, replay_terminal
from ..core import ET, canonical, check, instant
from ..slots import HORIZON


def verify_estimate(sample, x, model):
    mean = history_fit._predict(model, x)
    check(isfinite(mean), "POINT_NUMBER")
    replay_terminal.limits(
        sample,
        dict(
            features=x,
            mean_bps=mean,
            sigma_bps=model["sigma_bps"],
            zero_bps=0,
            zero_sigma_bps=model["zero_sigma_bps"],
        ),
    )
    return mean


def verify_prefixes(session, grid, bars, sequence, model):
    """Each estimate sees just the prefix ending at that grid point. No outcomes."""
    stream = minute_replay._prefix(bars, instant(session["open_at"]), grid)
    for row, (end, status, x) in zip(sequence, stream, strict=True):
        check(row["slot_end"] == end and row["status"] == status, "POINT_DAY_ISSUE")
        if x is not None:
            verify_estimate(row, x, model)


def _labels(member, sequence, closed, bars):
    labels = historical_factors.historical_labels(bars, day=closed["day"], close="16:00")
    issued = [r for r in sequence if r["status"] == "issued"]
    receipts = [r for r in closed["results"] if r["member"] == member]
    scored = {}
    for row, receipt in zip(issued, receipts, strict=True):
        end = row["slot_end"]
        label = labels.get(end)
        expected = dict(member=member, slot_end=end)
        if label:
            horizon = (instant(end) + HORIZON).astimezone(ET).isoformat()
            check(label["horizon_end"] == horizon, "POINT_HORIZON")
            expected.update(horizon_end=horizon, **minute_replay._score(row, label["return_bps"]))
            scored[end] = expected
        else:
            check(len(bars) < 390, "POINT_MISSING_LABEL")
            expected.update(reason="MISSING_SIX_MINUTES")
        check(canonical(expected) == canonical(receipt), "POINT_SCORE")
    return scored


def _side(values, direction):
    votes = [x["hit"] for x in values if direction and x["hit"] is not None]
    return dict(
        log_score=fmean(x["log_score"] for x in values),
        mae_bps=fmean(x["abs_bps"] for x in values),
        mse=fmean(x["squared"] for x in values),
        votes=len(votes),
        hits=sum(votes),
        hit_rate=fmean(votes) if votes else None,
        **{"covered_" + p: fmean(x["covered"][p] for x in values) for p in beta._Z},
    )


def _all(scored, model):
    if not scored:
        return None
    sides = {}
    for key, sigma in (("model", model["sigma_bps"]), ("original_zero", model["zero_sigma_bps"])):
        sides[key] = _side(
            [beta._side(y, row["mean_bps"] if key == "model" else 0, sigma) for row, y, _ in scored],
            key == "model",
        )
    return dict(
        n=len(scored),
        sides=sides,
        delta={"original_zero": fmean(x["delta"] for _, _, x in scored)},
    )


def _widths(group, model):
    if group:
        for key, side in group["sides"].items():
            sigma = model["zero_sigma_bps" if key == "original_zero" else "sigma_bps"]
            side.update(sigma_bps=sigma, rmse_bps=sqrt(side.pop("mse")))
            for p, z in beta._Z.items():
                side["width_" + p + "_bps"] = 2 * z * sigma
    return group


def settle_day(member, sequence, bars, model, closed, controls, pairs):
    """Score all labeled stock issues first, then the narrower contemporaneous comparison."""
    labels = _labels(member, sequence, closed, bars)
    counts = Counter(r["status"] for r in sequence)
    usable = [
        (r, labels[r["slot_end"]]["actual_bps"], labels[r["slot_end"]])
        for r in sequence
        if r["slot_end"] in labels
    ]
    active = [r for r in controls if r["member"] == member and r["slot_end"] in labels]
    matched = [r for r in pairs if r["member"] == member]
    check([r["slot_end"] for r in active] == list(labels), "POINT_DAY_COMPARISON")
    available = [r["slot_end"] for r in active if "reason" not in r]
    check(
        [r["slot_end"] for r in matched] == available
        and all(r["actual_bps"] == labels[r["slot_end"]]["actual_bps"] for r in matched),
        "POINT_DAY_PAIRS",
    )
    return labels, dict(
        day=closed["day"],
        version=closed["version"],
        scheduled=len(sequence),
        short_window=counts["short_window"],
        gap_slots=counts["gap_slots"],
        issued=counts["issued"],
        labeled=len(labels),
        missing_targets=counts["issued"] - len(labels),
        unpaired=len(labels) - len(matched),
        unmatched_reasons=dict(Counter(r["reason"] for r in active if "reason" in r)),
        paired=len(matched),
        all_labeled=_widths(_all(usable, model), model),
        common=_widths(beta._metrics(matched), model),
    )
