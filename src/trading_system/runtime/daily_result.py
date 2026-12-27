"""Show the exact return components, closing inputs and risk profile of a local Part 1 card."""
from __future__ import annotations

from datetime import date, timedelta
from math import sqrt

from ..core import check, instant
from ..trading_clock import calendar_rows
from .clock import SCHEDULE_NOTICE
from . import day_slot
from .daily import _market, estimate
from .daily_data import history, pin, premarket, sessions, verify
from .daily_factors import profile
from .inputs import names
from .integrity import adjustment_kind


def _input(day, row):
    return dict(
        day=day,
        source=row["source"],
        available_at=row["available_at"],
        adjustment=adjustment_kind(row),
        edition=row.get("adjustment_version"),
        open=row["open"],
        close=row["close"],
        high=row["high"],
        low=row["low"],
        volume=row["volume"],
    )


def breakdown(feed, settings, card, baseline, *, panel=None):
    """Read only the original cutoff. An observation delivered later cannot explain a prior."""
    symbol, market, sector = keys = names(settings)[:3]
    at, target = card["at"], card["target"]
    cutoff = instant(at)
    verify(baseline, settings, target, cutoff)
    check(
        card["version"] == pin({k: v for k, v in card.items() if k != "version"})
        and card["symbol"] == baseline["symbol"] == symbol
        and card["baseline_version"] == baseline["version"]
        and card["beta_market"] == baseline["beta_market"]
        and card["beta_sector"] == baseline["beta_sector"]
        and card["status"] == "research"
        and card["published"] is False,
        "PRIOR_INPUTS",
    )
    # Only the last 22 completed sessions and at most one lag are used by daily._prepare.
    end = date.fromisoformat(target)
    first = max(date(2025, 1, 1), end - timedelta(days=60))
    cal = sessions(calendar_rows(first, end, available_at=SCHEDULE_NOTICE), target, at)
    if panel is None:
        panel = feed.panel(settings, at, target, only=keys, since=first.isoformat())
    data, lag = history(panel, keys, cal, at, 22)
    latest = next(reversed(data))
    check(
        pin(data) == card["panel_version"]
        and latest == card["window_end"]
        and lag == card["lag"]
        and card["previous_close"] == (None if lag else data[latest][symbol]["close"]),
        "PRIOR_PRICE_WINDOW",
    )
    same = card["checkpoint"] == "v2"
    pre_day = target if same else list(cal)[-2]
    pre = {s: premarket(panel, pre_day, s, cutoff, same_day=same) for s in keys}
    broad = _market(data, market, pre[market])
    group = _market(data, sector, pre[sector])
    check(
        pre_day == card["pre_day"]
        and pre == card["pre"]
        and broad == card["market_forecast"]
        and group == card["sector_forecast"],
        "PRIOR_BENCHMARKS",
    )
    if "day_slot" in card:
        detail = day_slot.prepare(
            settings,
            data,
            cal,
            target,
            card["har"]["sigma_bps"],
            lag,
            params=card["day_slot"]["parameters"],
        )
        delta = detail["contribution_bps"]
        check(
            card["day_slot"]
            == day_slot.complete(detail, card["mu_close"], card["sigma_on"], card["sigma_day"])
            and (
                delta is None
                or card["weak"]["candle_bps"] == 2 * delta
                and card["weak"]["id"] == card["weak"]["id_before_candle"] + 2 * delta
            ),
            "PRIOR_CANDLE",
        )
    projection = estimate(baseline, broad, group, card["events"], card["weak"], with_terms=True)
    terms = projection["terms"]
    check(
        projection["mu_on_bps"] == card["mu_on"]
        and projection["mu_id_bps"] == card["mu_id"]
        and card["mu_close"] == card["mu_on"] + card["mu_id"]
        and terms["on"]["benchmark"] == card["market_on"]
        and terms["id"]["benchmark"] == card["market_id"],
        "PRIOR_MEANS",
    )
    duration = settings["minutes"]
    shares, method = profile(cal[target], duration, baseline["profiles"])
    check(
        shares == card["shares"]
        and method == card["profile_method"]
        and card["sigma_slots"] == [card["sigma_day"] * sqrt(x) for x in shares],
        "PRIOR_RISK_PROFILE",
    )
    return dict(
        symbol=symbol,
        target=target,
        version=card["version"],
        cutoff=at,
        market=market,
        sector=sector,
        market_forecast=broad,
        sector_forecast=group,
        panel_version=card["panel_version"],
        pre_day=pre_day,
        pre=pre,
        inputs={s: [_input(d, day[s]) for d, day in data.items()] for s in keys},
        terms=terms,
        day_slot=card.get("day_slot"),
        close=card["mu_close"],
        lag=lag,
        session=cal[target]["open_at"],
        end=cal[target]["close_at"],
        minutes=duration,
        method=method,
        sigma=card["sigma_day"],
        slots=card["sigma_slots"],
        shares=shares,
    )
