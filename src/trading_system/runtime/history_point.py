"""Local-only single-stock inspection of an original six-minute research record."""
from __future__ import annotations

from contextlib import ExitStack
from itertools import islice
from math import erfc, sqrt
import plistlib
import re
from zipfile import BadZipFile
from zlib import error as ZipError

from .. import history_fit, minute_replay, replay_terminal
from ..calibration import log_score
from ..core import ET, canonical, check, digest, instant
from ..slots import HORIZON, slot_schedule
from .history_day import settle_day, verify_estimate, verify_prefixes
from .history_point_source import Ledger


def _empty(status, reason=None):
    return dict(
        status=status,
        reason=reason,
        history_only=True,
        point_in_time=False,
        day_credit=0,
        orders=False,
        production=False,
        eligible=False,
        symbols=[],
        days=[],
        slots=[],
        symbol=None,
        day=None,
        slot=None,
        point=None,
        day_review=None,
        evidence=None,
        follow_up=None,
        as_of=None,
        reviewed_at=None,
        checked_at=None,
        valid_until=None,
        limitations=[
            "DEVELOPMENT_REUSE",
            "NO_RECEIPT_TIME",
            "NO_SECTOR",
            "NO_HALT_PROOF",
            "RAW_PRICES",
            "NO_TRUE_OFI",
            "NO_EXECUTION_COST",
        ],
    )


def _choose(view, symbol, day, slot, out):
    out.update(symbols=view.symbols, days=view.days, reviewed_at=view.reviewed_at)
    symbol = view.symbols[0] if symbol is None else symbol
    if symbol not in view.symbols:
        out["reason"] = "SYMBOL_OUT_OF_SCOPE"
        return None
    out["symbol"] = symbol
    day = view.days[0] if day is None else day
    if day not in view.days:
        out["reason"] = "DAY_OUT_OF_SCOPE"
        return None
    out["day"] = day
    index, member = view.days.index(day), view.members.index(symbol)
    issued, pin = view.forecast(index)
    session = view.sessions[index]
    grid = slot_schedule(session, slot_minutes=2, as_of=session["available_at"])
    sequence = issued["records"][member::4]
    check(len(issued["records"]) == len(grid) * 4, "POINT_LENGTH")
    for i, record in enumerate(sequence):
        check(
            type(record["member"]) is int
            and record["member"] == member
            and grid[i] == record["slot_end"]
            and record["status"] in ("issued", "short_window", "gap_slots"),
            "POINT_ORDER",
        )
        out["slots"].append(dict(slot=i, end=grid[i], issued=record["status"] == "issued"))
    if slot is None:
        slot = next((s["slot"] for s in out["slots"] if s["issued"]), None)
        if slot is None:
            out.update(status="gap", reason="NO_ISSUED_SLOT")
            return None
    if type(slot) is str and re.fullmatch("0|[1-9][0-9]{0,2}", slot):
        slot = int(slot)
    if type(slot) is not int or not 0 <= slot < len(grid):
        out["reason"] = "SLOT_OUT_OF_SCOPE"
        return None
    out["slot"] = slot
    if sequence[slot]["status"] != "issued":
        out.update(status="gap", reason=sequence[slot]["status"].upper())
        return None
    return index, member, issued, pin, sequence[slot], grid[: slot + 1]


def _issue(session, prefix, grid, sample, model):
    """This boundary accepts closed inputs only. No labels or later candles."""
    check(len(prefix) == len(grid) * 2 and prefix[-1]["end_at"] == sample["slot_end"], "POINT_PREFIX")
    end, status, x = list(minute_replay._prefix(prefix, instant(session["open_at"]), grid))[-1]
    check(status == "issued" and sample["slot_end"] == end and x is not None, "POINT_NOT_READY")
    check(
        model["features"] == list(history_fit._NAMES)
        and model["ridge"] == history_fit._RIDGE
        and all(len(model[k]) == len(x) for k in ("means", "scales", "weights_bps"))
        and all(s > 0 for s in model["scales"])
        and min(model["sigma_bps"], model["zero_sigma_bps"]) > 0,
        "POINT_MODEL",
    )
    mean = verify_estimate(sample, x, model)
    inputs = [
        dict(name=name, value_bps=v, contribution_bps=b * (v - m) / s)
        for name, v, b, m, s in zip(
            model["features"], x, model["weights_bps"], model["means"], model["scales"]
        )
    ]
    return dict(
        slot_end=end,
        horizon_end=(instant(end) + HORIZON).astimezone(ET).isoformat(),
        mean_bps=mean,
        p_up=0.5 * erfc(-mean / model["sigma_bps"] / sqrt(2)),
        p_up_source="DERIVED_NORMAL",
        sigma_bps=sample["sigma_bps"],
        zero_bps=0,
        zero_sigma_bps=sample["zero_sigma_bps"],
        intercept_bps=model["intercept_bps"],
        inputs=inputs,
        actual_bps=None,
        error_bps=None,
        absolute_error_bps=None,
        hit=None,
        log_score=None,
        zero_log_score=None,
        matched_zero_log_score=None,
        market_beta_log_score=None,
    )


def _settle(point, score):
    if score is None:
        return False
    check(point["horizon_end"] == score["horizon_end"], "POINT_HORIZON")
    y = score["actual_bps"]
    side = score["model"]
    point.update(
        actual_bps=y,
        error_bps=side["error_bps"],
        absolute_error_bps=abs(side["error_bps"]),
        hit=side["hit"],
        log_score=side["log_score"],
        zero_log_score=score["zero"]["log_score"],
        matched_zero_log_score=log_score(y, 0, point["sigma_bps"]),
    )
    if point["market_beta_bps"] is not None:
        point["market_beta_log_score"] = log_score(y, point["market_beta_bps"], point["sigma_bps"])
    return True


def _follow_up(view, index, closed, complete):
    """Report actual next loads in this development prefix, respecting the T-1 embargo."""
    post = closed["update"]
    check(
        digest(canonical(post["model"])) == post["version"] == closed["updated_version"]
        and post["through"] <= closed["day"]
        and (not closed["added_rows"] or post["through"] == closed["day"]),
        "POINT_UPDATE",
    )
    result = dict(
        added_rows=closed["added_rows"],
        updated_version=post["version"],
        updated_through=post["through"],
        updated_fit_rows=post["fit_rows"],
        complete_member=complete,
        next_day=None,
        next_version=None,
        next_through=None,
        effective_day=None,
        next_reason="END_OF_DEVELOPMENT",
        effective_reason="END_OF_DEVELOPMENT" if closed["added_rows"] else "NO_UPDATE",
    )
    if index + 1 < len(view.days):
        next_fit, _ = view.forecast(index + 1)
        check(
            next_fit["through"] < closed["day"]
            and next_fit["fit_rows"] + closed["added_rows"] == post["fit_rows"]
            and next_fit["version"] == (post["parent"] if closed["added_rows"] else post["version"]),
            "POINT_EMBARGO",
        )
        result.update(
            next_day=next_fit["day"],
            next_version=next_fit["version"],
            next_through=next_fit["through"],
            next_reason=None,
        )
    if index + 2 < len(view.days):
        later, _ = view.forecast(index + 2)
        replay_terminal.limits(later, {k: post[k] for k in ("version", "through", "fit_rows")})
        if closed["added_rows"]:
            result["effective_day"] = later["day"]
            result["effective_reason"] = None
    return result


def _address(view, symbol, day, slot):
    """A lookup key only. The underlying authorization is re-opened on every visit."""
    return digest(
        canonical(
            ["history-point/1", view.pins["stock_receipt_sha256"], view.archive_pin, symbol, day, slot]
        )
    )[:24]


def _inspect(view, symbol, day, slot, sample=None):
    out = _empty("out_of_scope")
    if sample is not None:
        if type(slot) is str and re.fullmatch("0|[1-9][0-9]{0,2}", slot):
            slot = int(slot)
        if (
            symbol is not None
            or type(sample) is not str
            or not re.fullmatch("[0-9a-f]{24}", sample)
            or day not in view.days
            or type(slot) is not int
            or not 0 <= slot < 1000
        ):
            return _empty("out_of_scope", "SAMPLE_UNAVAILABLE")
        matches = [s for s in view.symbols if _address(view, s, day, slot) == sample]
        if len(matches) != 1:
            return _empty("out_of_scope", "SAMPLE_UNAVAILABLE")
        symbol = matches[0]
    selected = _choose(view, symbol, day, slot, out)
    if out["slot"] is not None:
        out["sample"] = _address(view, out["symbol"], out["day"], out["slot"])
    if not selected:
        return out
    index, member, issued, pin, record, grid = selected
    model = view.model(index, issued)
    prices = view.bars(index, out["symbol"])
    prefix = list(islice(prices, len(grid) * 2))
    point = _issue(view.sessions[index], prefix, grid, record, model)
    records, estimates, pair = view.benchmark(index, issued, pin)
    (control,) = [r for r in records if r["member"] == member and r["slot_end"] == point["slot_end"]]
    point.update(
        market_beta=estimates[member]["beta"],
        market_beta_bps=control.get("market_beta"),
        market_mean_bps=control.get("market_prediction"),
        market_gap=control.get("reason"),
        **{k: issued[k] for k in ("version", "through", "fit_rows")},
    )
    # Once the forecast and same-clock comparison have been independently
    # checked, release the remaining same-day tape and the original review.
    bars = [*prefix, *prices]
    sequence = issued["records"][member::4]
    verify_prefixes(view.sessions[index], [s["end"] for s in out["slots"]], bars, sequence, model)
    closed, review_pin = view.review(index, pin)
    pairs = view.verify_pairs(pair, review_pin, records, closed)
    labels, day_review = settle_day(member, sequence, bars, model, closed, records, pairs)
    scored = _settle(point, labels.get(point["slot_end"]))
    follow = _follow_up(view, index, closed, len(bars) == 390)
    follow["included_in_update"] = scored and follow["complete_member"] and follow["added_rows"] > 0
    evidence = dict(
        source="HistoricalData.net",
        study="MINUTE-REPLAY-1",
        forecast_sha256=pin,
        review_sha256=review_pin,
        archive_sha256=view.archive_pin,
        checked_prices=True,
        beta_forecast_sha256=pair["forecast"],
        beta_review_sha256=pair["review"],
        witness_sha256=view.pins["stock_receipt_sha256"],
    )
    out.update(
        status="verified" if scored else "gap",
        reason=None if scored else "MISSING_SIX_MINUTES",
        point=point,
        day_review=dict(day_review, symbol=out["symbol"]),
        follow_up=follow,
        evidence=evidence,
    )
    return out


def project(archive, clock, *, symbol=None, day=None, slot=None, sample=None):
    """No cached results or fallback to live data. Verify the release before fetching sources."""
    try:
        with ExitStack() as stack:
            view = Ledger(archive, clock, stack=stack)
            out = _inspect(view, symbol, day, slot, sample)
            out.update(view.finish())
            return out
    except FileNotFoundError:
        return _empty("missing", "MISSING_ARCHIVE")
    except (
        ImportError,
        ValueError,
        OSError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        ArithmeticError,
        RuntimeError,
        EOFError,
        BadZipFile,
        ZipError,
        plistlib.InvalidFileException,
    ) as exc:
        return (
            _empty("expired", "POINT_EXPIRED")
            if str(exc) == "POINT_EXPIRED"
            else _empty("unverified", "POINT_VERIFICATION_FAILED")
        )
