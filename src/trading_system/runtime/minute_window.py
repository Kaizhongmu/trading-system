"""One isolated change to SV133-R1: average the last six closed minutes.

Only the feature packets frozen with the original issues can enter the
window. Historical labels, revised candles and quote proxies are not inputs.
"""
from __future__ import annotations

from datetime import timedelta
from math import erfc, fsum, sqrt

from ..core import ET, canonical, check, instant
from ..slots import HORIZON, step
from . import minute_residual
from .integrity import BASIS_FIELDS
from .signal_factors import number, pin, scope

VERSION = "SV136-W6"
_ERRORS = (KeyError, IndexError, TypeError, ValueError, ArithmeticError, AttributeError)


def history(book, row, daily):
    """Read only earlier slot messages. Missing positions are never backfilled."""
    if book.mode not in ("fixture", "replay") or not row.get("residual_comparison"):
        return []
    n = HORIZON // step(daily["settings"]["minutes"]) - 1
    slot = row["slot"]
    if not n or slot < n:
        return []
    end = instant(row["end"])
    older = book.rows(
        "slot",
        (end - timedelta(microseconds=1)).isoformat(),
        after=(end - HORIZON).isoformat(),
        descending=True,
        limit=n,
    )
    found = {key: item for key, item, _ in older}
    return [found.get(f"{row['day']}/{i}") for i in range(slot - n, slot)]


def _series(row):
    quality = row["features"]["quality"]
    feeds = [quality["feeds"][k] for k in ("symbol", "market", "sector")]
    check(
        all(
            type(feed["source"]) is str
            and feed["source"].strip()
            and type(feed["basis"]) is list
            and len(feed["basis"]) == len(BASIS_FIELDS)
            for feed in feeds
        ),
        "WINDOW_MISMATCH",
    )
    prediction = row["prediction"]
    return (
        row["features"]["duration"],
        prediction["state_digest"],
        prediction["model_version"],
        prediction["seasonal_version"],
        prediction["transform_at"],
        [(feed["source"], feed["basis"]) for feed in feeds],
    )


def _average(mode, row, daily, previous, trial, width, count):
    card, settings = daily["card"], daily["settings"]
    ref, expected = pin(settings), scope(settings)
    checkpoint = daily["checkpoint"]
    first = row["slot"] - count + 1
    check(
        daily["issued"] is True
        and daily["minute_scheduled"] is True
        and checkpoint["eligible"] is True
        and not checkpoint["holds"]
        and checkpoint["card"] == pin(card)
        and checkpoint["at"] == card["at"]
        and checkpoint["settings"] == settings
        and checkpoint["target"] == daily["day"] == card["target"]
        and settings["symbol"] == daily["symbol"] == card["symbol"]
        and card["selection_ref"] == ref
        and instant(card["at"])
        <= instant(daily["at"])
        < instant(row["end"]) - (row["slot"] + 1) * step(width),
        "WINDOW_MISMATCH",
    )
    check(len(previous) == count - 1, "WINDOW_GAP")
    series = _series(row)
    restart = row["features"]["quality"]["restart_minute"]
    check(type(restart) is int and 0 <= restart <= first * width, "WINDOW_RESTART")
    residuals, references = [], []
    for i, item in enumerate((*previous, row), first):
        check(item and item.get("residual_comparison"), "WINDOW_GAP")
        r1 = trial if item is row else minute_residual.recorded(mode, item, daily)
        p, f = item["prediction"], item["features"]
        check(
            r1
            and item["symbol"] == daily["symbol"]
            and item["day"] == daily["day"]
            and item["selection"] == ref
            and type(item["slot"]) is int
            and item["slot"] == i == p["slot"]
            and instant(item["end"]) == instant(p["slot_end"])
            and item["input_cutoff"] == p["input_cutoff"]
            and f["scope"] == expected
            and f["transform_at"] == p["transform_at"]
            and _series(item) == series,
            "WINDOW_MISMATCH",
        )
        check(f["quality"]["restart_minute"] == restart, "WINDOW_RESTART")
        residuals.append(f["raw"]["residual_bps"])
        references.append([i, p["digest"], pin(r1)])
    return fsum(residuals) / count, pin([ref, references])


def comparison(mode, row, daily, history):
    """Issue alongside R1. A short or broken prefix blocks only this candidate."""
    if mode not in ("fixture", "replay") or not row or not row.get("residual_comparison"):
        return None
    try:
        trial = minute_residual.recorded(mode, row, daily)
        if not trial:
            return None
        width = daily["settings"]["minutes"]
        count = HORIZON // step(width)
        end = instant(row["end"]).astimezone(ET)
        short = row["slot"] < count - 1
        result = dict(
            version=VERSION,
            mode=mode,
            parameters=trial["parameters"],
            status="blocked",
            gap="SHORT_WINDOW" if short else "WINDOW_MISMATCH",
            issued_at=row["at"],
            primary=trial["primary"],
            card=trial["card"],
            window_start=None if short else (end - HORIZON).isoformat(),
            window_end=end.isoformat(),
            horizon_end=row["prediction"]["horizon_end"],
            slots=count,
            inputs_digest=None,
            phase=trial["phase"],
            risk_state=trial["risk_state"],
            reversal_fraction=trial["reversal_fraction"],
            residual_bps=trial["residual_bps"],
            window_bps=None,
            drift=None,
            sigma_bps=None,
            mean_bps=None,
            p_up=None,
        )
    except _ERRORS:
        return None
    if short:
        return result
    try:
        averaged, ref = _average(mode, row, daily, history, trial, width, count)
        p, risk = row["prediction"], trial["sigma_bps"]
        cap = daily["minute_residual_parameters"]["cap_sigma"] * risk
        drift = min(cap, max(-cap, -trial["reversal_fraction"] * averaged))
        mu = (p["mean_bps"] - p["drift"]) + drift
        check(number(averaged) and number(mu), "WINDOW_MISMATCH")
        return dict(
            result,
            status="research",
            gap=None,
            inputs_digest=ref,
            window_bps=averaged,
            drift=drift,
            sigma_bps=risk,
            mean_bps=mu,
            p_up=0.5 * erfc(-mu / risk / sqrt(2)),
        )
    except _ERRORS as exc:
        if str(exc) in ("WINDOW_GAP", "WINDOW_RESTART"):
            result["gap"] = str(exc)
        return result


def recorded(mode, row, daily, history):
    """Return only a byte-equivalent, contemporaneously recorded comparison."""
    try:
        saved = row.get("window_comparison")
        if saved:
            expected = comparison(mode, row, daily, history)
            if expected and canonical(saved) == canonical(expected):
                return saved
    except _ERRORS:
        return None
    return None
