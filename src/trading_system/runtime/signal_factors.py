"""Closed-minute converter and frozen LIVE-01 seasonal tables.

A slot is the end of an observed interval. The target starts there. There
are no labels, fits or source fetches on the converter path.
"""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from functools import lru_cache
from math import fsum, hypot, isfinite, sqrt

from .. import candles, fills, flow, intraday, seasonality
from ..core import ET, canonical, check, digest, instant
from ..live_policy import live_settings
from .inputs import absent_index_volume, is_index_bar
from ..observations import log_bps, volume_ratio
from ..slots import HORIZON, MINUTE, latency_status, step

RULE = live_settings()["R02"]
WEIGHTS = seasonality._weights(RULE)
PERIODS = (2, 6, 12)
REGIMES = ("trend", "range", "event")
RAW_VERSION = "D249-297/LIVE-01/1"
# Optional additional output only. D282 does not specify a star width.
# Keep its research version distinct from the D281 morning-star definition.
EVENING_RULE = dict(key="D282-study-1", default=0.25, low=0.1, high=0.5, status="pending_confirmation")


def evening_ratio(settings):
    ratio = settings.get("signal", {}).get("evening_ratio", EVENING_RULE["default"])
    check(number(ratio) and EVENING_RULE["low"] <= ratio <= EVENING_RULE["high"], "EVENING_RATIO")
    return ratio


_clock = lru_cache(maxsize=4096)(instant)


def number(value):
    return type(value) in (int, float) and isfinite(value)


def pin(obj):
    return digest(canonical(obj))


def scope(settings):
    trio = tuple(settings[n] for n in ("symbol", "market", "sector"))
    check(len(set(trio)) == 3 and all(type(x) is str and x.strip() for x in trio), "INSTRUMENTS")
    step(settings["minutes"])
    ratio = evening_ratio(settings)
    # Existing factors are bit-for-bit unchanged. Alternate research cutoffs
    # cannot share histories even when the other settings are identical.
    version = (
        RAW_VERSION
        if ratio == EVENING_RULE["default"]
        else RAW_VERSION + "/" + EVENING_RULE["key"] + "/" + str(ratio)
    )
    return [*trio, settings["minutes"], version]


def bounds(session):
    check(session["session_type"] in ("regular", "early_close"), "CLOSED_SESSION")
    opening, close = _clock(session["open_at"]), _clock(session["close_at"])
    local = opening.astimezone(ET)
    check(
        local.date().isoformat() == session["session_date"]
        and (local.hour, local.minute, local.second, local.microsecond) == (9, 30, 0, 0)
        and close > opening
        and (close - opening) % MINUTE == timedelta()
        and (
            close - opening == 390 * MINUTE
            if session["session_type"] == "regular"
            else close - opening < 390 * MINUTE
        ),
        "SESSION_DURATION",
    )
    return opening, close


def slot_clock(session, width, at, *, enforce_deadline=True):
    opening, close = bounds(session)
    now = instant(at)
    check(now >= opening + step(width), "NO_CLOSED_SLOT")
    elapsed = (now - opening) // step(width)
    end = opening + elapsed * step(width)
    check(end + HORIZON <= close, "INCOMPLETE_HORIZON")
    status = latency_status(now - end)
    check(not enforce_deadline or status == "READY", "SLOT_" + status)
    return opening, close, elapsed - 1, end


def shares(card, duration, width):
    values = card["shares"]
    check(
        type(values) is list
        and len(values) * width == duration
        and all(number(x) and 0 <= x <= 1 for x in values)
        and abs(fsum(values) - 1) <= 1e-10,
        "VARIANCE_SHARES",
    )
    return values


@lru_cache(maxsize=8)
def _minute_plan(opening, width):
    # Static time boundaries only. Each new prefix is still checked in full.
    size = step(width)
    result = []
    for i in range(390):
        start = opening + i * MINUTE
        end = start + MINUTE
        deadline = opening + (i // width + 1) * size + timedelta(seconds=10)
        result.append((start, end, end + size, deadline))
    return tuple(result)


def _minutes(rows, symbol, opening, end, at, width, equity):
    """Require the actual contiguous prefix. No dropping, deduping or sorting."""
    from .integrity import basis as price_basis, scope_ok

    count = (end - opening) // MINUTE
    check(type(rows) in (list, tuple) and rows, "NO_MINUTES")
    if len(rows) != count:
        latest = _clock(rows[-1]["end"])
        check(latest >= end - step(width), "STALE")
        check(latest <= end, "UNFINISHED_BAR")
        raise ValueError("MISSING_OR_DUPLICATE_MINUTE")
    reset, source, basis, ready = 0, None, None, opening
    plan = _minute_plan(opening, width)
    day = opening.astimezone(ET).date().isoformat()
    for i, row in enumerate(rows):
        begin, finish, stale, deadline = plan[i]
        check(not row.get("series_conflict"), "MINUTE_BASIS")
        check(_clock(row["start"]) == begin and _clock(row["end"]) == finish, "MINUTE_ORDER")
        known = _clock(row["available_at"])
        check(finish <= known <= at, "MINUTE_NOT_KNOWN")
        check(known <= stale, "STALE")
        # The first minute of a two-minute bar can arrive during that bar.
        check(known <= deadline, "MINUTE_LATE")
        ready = max(ready, known)
        check(row.get("day", day) == day, "MINUTE_DAY")
        check(
            row.get("symbol", symbol) == symbol and row.get("instrument_id", symbol) == symbol,
            "MINUTE_SYMBOL",
        )
        check(type(row["source"]) is str and row["source"].strip(), "MINUTE_SOURCE")
        action = row.get("corporate_action_as_of")
        check(action is None or _clock(action) <= known, "LATE_ADJUSTMENT")
        check(scope_ok(row, symbol, day), "MINUTE_BASIS")
        check(row.get("is_gap", False) is False, "MINUTE_GAP")
        check(type(row.get("halted", False)) is bool, "HALT_STATUS")
        status = "halted" if row.get("halted") else row.get("halt_status", "trading")
        if equity and status in ("halted", "resumed"):
            reset = i + 1
            continue
        check(
            status == "trading" or (not equity and status == "not_applicable" and is_index_bar(row)),
            "HALT_STATUS",
        )
        # A clock-only halt notice can arrive via an independent channel.
        # Compare price identity across all trading bars, including across a reset.
        identity = price_basis(row)
        if source is not None:
            check((source, basis) == (row["source"], identity), "MINUTE_BASIS")
        source, basis = row["source"], identity
        o, h, l, c, v = row["open"], row["high"], row["low"], row["close"], row["volume"]
        check(
            number(o) and number(h) and number(l) and number(c) and 0 < l <= o <= h and l <= c <= h,
            "OHLC",
        )
        check((number(v) and v >= 0) or (not equity and absent_index_volume(row)), "MINUTE_VOLUME")
        price = row.get("vwap")
        check(price is None or number(price) and l <= price <= h, "VWAP")
        for key in ("spread_bps", "slippage_bps", "entry_slippage_bps", "exit_slippage_bps"):
            value = row.get(key)
            check(value is None or number(value) and value >= 0, "BAD_COST")
    check(len(rows) - reset >= width, "HALTED_OR_WARMUP")
    check(
        not rows[0].get("halted")
        and (
            rows[0].get("halt_status", "trading") == "trading"
            or not equity
            and rows[0].get("halt_status") == "not_applicable"
        ),
        "OPEN_UNAVAILABLE",
    )
    return reset, dict(
        source=source, available_at=ready.isoformat(), end=end.isoformat(), bars=count, basis=list(basis)
    )


@lru_cache(maxsize=1024, typed=True)
def _shape(opened, high, low, close):
    return candles._shape(dict(open=opened, high=high, low=low, close=close))


@lru_cache(maxsize=1024)
def _wilder(level, previous, current):
    tr = max(current.high, previous) - min(current.low, previous)
    return (13 * level + tr) / 14


def _levels(shapes):
    levels = candles._atr(shapes[:14])
    for i in range(14, len(shapes)):
        levels.append(_wilder(levels[-1], shapes[i - 1].close, shapes[i]))
    return levels


def _shape_fields(shapes, ends, width, end, *, ratio):
    """Shared exact threshold comparisons and Wilder recurrence from candles."""
    if not shapes:
        return {}, ["CANDLE_WARMUP"]
    levels = _levels(shapes)
    rule = candles._exact(ratio)
    flags, terms = candles._patterns(shapes, levels, rule)
    confirmed = candles._confirmed(shapes, levels, ends, step(width), end, rule)
    current = shapes[-1]
    missing = []
    if not current.width or not current.body:
        return {}, ["ZERO_RANGE_OR_BODY"]
    fields = candles._continuous(shapes, levels[-1])
    fields.update(
        doji_degree=1 - fields["body_ratio"],
        upper_degree=float(current.upper / current.width),
        lower_degree=float(current.lower / current.width),
    )
    if len(shapes) >= 2:
        prior = shapes[-2]
        if prior.body:
            fields["engulfing_strength"] = (
                float(current.move / prior.body)
                if (
                    current.move * prior.move < 0
                    and min(current.opening, current.close) <= min(prior.opening, prior.close)
                    and max(current.opening, current.close) >= max(prior.opening, prior.close)
                )
                else 0.0
            )
    if len(shapes) >= 11:
        history = shapes[-11:-1]
        bodies = [float(c.body) for c in history]
        center = fsum(bodies) / 10
        scale = sqrt(fsum((x - center) ** 2 for x in bodies) / 10)
        if scale:
            fields["body_z"] = (fields["body"] - center) / scale
        ranges = [float(s.width) for s in history[-5:]]
        if min(ranges) > 0:
            flags.update(candles.distance_flags(float(current.opening - history[-1].close), ranges))
    else:
        missing.append("REFERENCE_WINDOW")
    if levels[-1] is None:
        missing.append("ATR_WARMUP")
    if len(shapes) < 15 or candles._trend(shapes[:-1], levels[-2]) is None:
        missing.append("TREND_WINDOW")
    else:
        for name in (
            "hammer",
            "hanging_man",
            "inverted_hammer",
            "shooting_star",
            "dragonfly_doji",
            "gravestone_doji",
            "bullish_engulfing",
            "bearish_engulfing",
            "morning_star",
            "evening_star",
        ):
            if name.endswith("_engulfing") and len(shapes) < 16:
                continue
            sign, _ = terms.get(name, (0, 0))
            fields["weak_" + name] = sign * 0.25
            fields["confirmed_" + name] = next(
                (x["direction"] for x in confirmed if x["pattern"] == name), 0
            )
    fields.update(flags)
    return fields, missing


def _periods(rows, reset, opening, end, width, raw, *, ratio):
    quality = {}
    for period in PERIODS:
        shapes, ends = [], []
        for i in intraday._blocks(len(rows), reset, period):
            group = rows[i : i + period]
            shapes.append(
                _shape(
                    group[0]["open"],
                    max(r["high"] for r in group),
                    min(r["low"] for r in group),
                    group[-1]["close"],
                )
            )
            ends.append(opening + (i + period) * MINUTE)
        fields, missing = _shape_fields(shapes, ends, width, end, ratio=ratio)
        prefix = f"c{period}_"
        raw.update({prefix + name: v for name, v in fields.items()})
        flags = {prefix + key: v for key, v in fields.items() if type(v) is bool}
        raw.update(
            candles.interactions(
                flags,
                high_distance=raw["high_distance"],
                low_distance=raw["low_distance"],
                vwap_distance=raw["vwap_distance"],
            )
        )
        quality[str(period)] = dict(end=ends[-1].isoformat() if ends else None, missing=missing)
    return quality


def _flow(rows, end, symbol, valid_from, frozen):
    # A supplier scalar cannot establish best-quote identity or completeness.
    signed = None
    if all(
        r.get("signed_method") == "tick_rule"
        and number(r.get("signed_volume"))
        and abs(r["signed_volume"]) <= r["volume"]
        for r in rows
    ):
        signed = fsum(r["signed_volume"] for r in rows)
    evidence = rows[-1].get("flow_evidence")
    if evidence is not None:
        try:
            issued = instant(evidence["available_at"])
            known = max(issued, instant(evidence.get("transport_at", evidence["available_at"])))
            check(
                evidence["instrument_id"] == symbol
                and evidence["verified_ref"].strip()
                and instant(evidence["slot_end"]) == end
                and end <= issued <= known <= instant(frozen),
                "FLOW_REVIEW",
            )
            tapes = {k: [x.encode("utf-8") for x in evidence.get(k, [])] for k in ("quotes", "trades")}
            if known > end + timedelta(seconds=7):
                tapes["quotes"] = []
            selected = flow.choose_flow(
                slot_end=end.isoformat(),
                slot_minutes=len(rows),
                frozen_at=known.isoformat(),
                valid_from=valid_from.isoformat(),
                instrument_id=symbol,
                manifests=evidence["manifests"],
                **tapes,
            )
            mode = selected["ofi_mode"]
            if mode == "TRUE_OFI":
                return signed, selected["value"], mode
            if mode == "SIGNED_VOLUME_PROXY":
                signed = selected["value"]
        except (AttributeError, TypeError, ValueError, KeyError):
            pass
    return signed, None, "SIGNED_VOLUME_PROXY" if signed is not None else "MISSING"


def _raw(trio, opening, close, end, reset, width, card, symbol, frozen, *, ratio):
    equity, market, sector = trio
    rows = equity[reset:]
    opened, last = equity[0]["open"], rows[-1]["close"]
    sigma = card["sigma_day"]
    profile = shares(card, (close - opening) // MINUTE, width)
    slot = len(equity) // width - 1
    blocks = intraday._blocks(len(equity), reset, width)
    average = (
        fsum(equity[i + width - 1]["close"] for i in blocks[-10:]) / 10 if len(blocks) >= 10 else None
    )
    vwap = None if reset else intraday._vwap((r["volume"], r.get("vwap")) for r in rows)
    raw = dict(
        slot_bps=intraday._momentum(rows, width),
        market_bps=intraday._momentum(market, width, from_open=len(rows) == width),
        sector_bps=intraday._momentum(sector, width, from_open=len(rows) == width),
        volume=fsum(r["volume"] for r in rows[-width:]),
        volume_ratio=None,
        ma10_distance=intraday._deviation(last, average, sigma),
        vwap_distance=intraday._deviation(last, vwap, sigma),
    )
    raw["residual_bps"] = (
        raw["slot_bps"]
        - card["beta_market"] * raw["market_bps"]
        - card["beta_sector"] * raw["sector_bps"]
    )
    for side, bound in (("high", max), ("low", min)):
        level = None if reset else bound(r[side] for r in rows)
        raw[side + "_distance"] = intraday._deviation(last, level, sigma)
    for n in (5, 15, 30):
        value = intraday._momentum(rows, n)
        # Scale with the variance of these exact past minutes on the frozen
        # prior, never with the full-day or future six-minute sigma.
        mass = fsum(profile[slot - i // width] / width for i in range(n)) if value is not None else 0
        raw[f"momentum_{n}m_bps"] = value
        raw[f"momentum_{n}m"] = value / (sigma * sqrt(mass)) if mass else None
    raw["signed_volume"], raw["ofi"], mode = _flow(
        rows[-width:], end, symbol, opening + reset * MINUTE, frozen
    )
    periods = _periods(equity, reset, opening, end, width, raw, ratio=ratio)
    return raw, log_bps(opened, last), mode, periods


def value(raw, key):
    """Use the exact operands even if an interaction is first proposed later."""
    if key in ("c2_doji_loose", "c2_doji_strict"):
        ratio = raw.get("c2_body_ratio")
        threshold = 0.15 if key.endswith("loose") else 0.05
        return None if ratio is None else 0 < ratio <= threshold
    if "_x_" not in key:
        return raw.get(key)
    left, right = key.split("_x_", 1)
    a, b = raw.get(left), raw.get(right)
    return None if a is None or b is None else a * b


def _volume(profile, slot, volume):
    history = profile.get("volumes", {}).get(str(slot), [])
    return volume_ratio(volume, history)


def _estimate_cost(row):
    spread = row.get("spread_bps")
    entry = row.get("entry_slippage_bps")
    exit_ = row.get("exit_slippage_bps")
    parts = (spread, entry, exit_) if None not in (entry, exit_) else (spread, row.get("slippage_bps"))
    return None if None in parts else float(sum(Decimal(str(x)) for x in parts))


def _get_cost(row, symbol, slot, end, stamp):
    """Only same-stock, same-bucket, as-of S36 evidence can give a direction."""
    proof = row.get("cost_evidence")
    if not proof:
        return None, None
    try:
        issued = instant(proof["available_at"])
        known = max(issued, instant(proof.get("transport_at", proof["available_at"])))
        check(
            proof["verified_ref"].strip()
            and proof["source"].strip()
            and proof["instrument_id"] == symbol
            and type(proof["slot"]) is int
            and proof["slot"] == slot
            and instant(proof["slot_end"]) == end
            and instant(proof["effective_at"]) <= stamp < instant(proof["valid_until"])
            and end <= issued <= known <= stamp,
            "COST_RECEIPT",
        )
        costs, samples = proof["costs"], proof["samples"]
        values = fills._cost_pair(costs, symbol, str(slot), known.isoformat(), samples, "linear")
        check(
            values is not None
            and all(number(x) and x >= 0 for x in values)
            and (row.get("spread_bps") is None or row["spread_bps"] == costs[0]["spread_bps"]),
            "COST_MISMATCH",
        )
        return values[0], dict(
            verified_ref=proof["verified_ref"],
            source=proof["source"],
            available_at=known.isoformat(),
            provider_at=proof["available_at"],
            valid_until=proof["valid_until"],
            digest=pin([costs, samples]),
            pressure_bps=values[1],
        )
    except (TypeError, ValueError, KeyError, IndexError, AttributeError, OverflowError):
        return None, None


def features(*, settings, at, session, minutes, card, model=None):
    """Transform a synchronized prefix or deliver an explicit, empty stop."""
    result = dict(slot=None, slot_end=None, cost_bps=None, raw={}, gaps=[], quality={})
    try:
        symbols = scope(settings)
        width = settings["minutes"]
        opening, close, slot, end = slot_clock(session, width, at, enforce_deadline=False)
        stamp = instant(at)
        result.update(
            slot=slot,
            slot_end=end.isoformat(),
            available_at=at,
            day=session["session_date"],
            duration=(close - opening) // MINUTE,
            scope=symbols,
        )
        check(_clock(session["available_at"]) <= stamp, "FUTURE_CALENDAR")
        gaps, feeds, trio, reset = [], {}, [], 0
        for name in ("market", "sector", "symbol"):
            symbol = settings[name]
            try:
                rows = minutes.get(symbol, [])
                start, feeds[name] = _minutes(rows, symbol, opening, end, stamp, width, name == "symbol")
                if name == "symbol":
                    reset = start
                trio.append(rows)
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                reason = str(exc) if type(exc) is ValueError else "INVALID_MINUTE"
                gaps.append(name.upper() + "_" + reason)
        result["quality"] = dict(
            feeds=feeds, global_stop=any(code.startswith(("MARKET_", "SECTOR_")) for code in gaps)
        )
        deadline = latency_status(stamp - end)
        if deadline != "READY":
            gaps.append("SLOT_" + deadline)
        if gaps:
            return dict(result, gaps=gaps)
        check(
            type(card) is dict
            and number(card.get("sigma_day"))
            and card["sigma_day"] > 0
            and all(number(card.get(k)) for k in ("mu_id", "beta_market", "beta_sector")),
            "PRIOR_UNAVAILABLE",
        )
        check(
            card.get("target", result["day"]) == result["day"]
            and card.get("symbol", settings["symbol"]) == settings["symbol"],
            "PRIOR_SCOPE",
        )
        if card.get("diagnostic") is True:
            check(
                card.get("published") is False
                and card["version"] == pin({k: v for k, v in card.items() if k != "version"}),
                "PRIOR_VERSION",
            )
        for field in ("at", "available_at", "frozen_at"):
            if card.get(field):
                check(_clock(card[field]) < opening, "PRIOR_NOT_FROZEN")
        raw, realized, mode, periods = _raw(
            (trio[2], trio[0], trio[1]),
            opening,
            close,
            end,
            reset,
            width,
            card,
            settings["symbol"],
            at,
            ratio=evening_ratio(settings),
        )
        if card.get("previous_close") is not None:
            raw["overnight_gap_bps"] = log_bps(card["previous_close"], trio[2][0]["open"])
        if model is not None:
            check(model["scope"] == symbols and _clock(model["fit_at"]) < opening, "MODEL_SCOPE")
            result["transform_at"] = model["fit_at"]
            profile = model["seasonal"].get(str(result["duration"]), {})
            raw["volume_ratio"] = _volume(profile, slot, raw["volume"])
        last = trio[2][-1]
        cost, receipt = _get_cost(last, settings["symbol"], slot, end, stamp)
        if mode == "TRUE_OFI":
            packet = last["flow_evidence"]
            venue, source, _ = packet["manifests"]["best_quotes"]
            result["quality"]["flow_receipt"] = dict(
                source=source, venue=venue, reference=packet["verified_ref"], version=pin(packet)
            )
        result.update(
            raw=raw,
            r_sofar_bps=realized,
            close=last["close"],
            ofi_mode=mode,
            cost_bps=cost,
            estimated_cost_bps=_estimate_cost(last),
            card_version=card["version"],
            card_digest=pin(card),
        )
        result["quality"].update(
            periods=periods,
            cost_receipt=receipt,
            supplement_conflicts=last.get("supplement_conflicts", []),
            restart_minute=reset,
            missing=[k for k, v in raw.items() if v is None],
            evening_ratio=evening_ratio(settings),
            evening_rule=EVENING_RULE.copy(),
            ofi=mode,
            vwap=raw["vwap_distance"] is not None,
            interactions=["high_distance", "low_distance", "vwap_distance"],
        )
        result["digest"] = pin(result)
        return result
    except (ValueError, KeyError, TypeError, OverflowError, AttributeError, ZeroDivisionError) as exc:
        reason = str(exc) if type(exc) is ValueError else "INVALID_FEATURE_INPUT"
        return dict(result, raw={}, cost_bps=None, gaps=[reason])


def table(history, duration, width, names):
    """Compress the fixed same-length calendar into lookup parameters.

    history consists of date dictionaries indexed by zero-based slot. Gaps
    are kept in place. This is normalize_seasonal batched by common offset.
    """
    from .signal_plan import first_slot

    bucket = RULE["bucket_minutes"]
    count, tail = divmod(duration, bucket)
    check(not tail, "PARTIAL_BUCKET")
    offsets = bucket // width
    out = dict(
        slots={},
        volumes={},
        history=len(history),
        parameters=dict(RULE, quantiles=list(RULE["quantiles"])),
    )
    window, winsor = RULE["sessions"], RULE["winsor_sessions"]
    if len(history) < window:
        return out
    slots = sorted(set().union(*(x.keys() for x in history[-window:])))
    for slot in slots:
        observations = [x.get(slot, {}).get("volume") for x in history[-window:]]
        if None not in observations:
            out["volumes"][str(slot)] = observations
    for name in names:
        for offset in range(offsets):
            means, data = {}, {}
            for group in range(count):
                slot = group * offsets + offset
                if slot < first_slot(name, width):
                    continue
                sample = [value(day.get(slot, {}), name) for day in history[-window:]]
                if None in sample:
                    continue
                if all(type(x) is bool for x in sample):
                    center = seasonality._average(sample, WEIGHTS)
                    out["slots"].setdefault(str(slot), {})[name] = [center, 1, None, None]
                    continue
                if len(history) < winsor:
                    continue
                past = [value(day.get(slot, {}), name) for day in history[-winsor:]]
                if not all(number(x) for x in past):
                    continue
                ordered = sorted(past)
                lo, hi = (intraday._quantile(ordered, p, "linear") for p in (1, 99))
                clipped = [min(hi, max(lo, x)) for x in sample]
                data[group] = lo, hi, clipped
                means[group] = seasonality._average(clipped, WEIGHTS)
            if len(data) < 3:
                continue
            for group, (lo, hi, clipped) in data.items():
                center = seasonality._fourier(means, count, group)
                scale = hypot(*((x - center) * sqrt(w) for x, w in zip(clipped, WEIGHTS)))
                if scale > 0 and max(clipped) != min(clipped):
                    slot = group * offsets + offset
                    out["slots"].setdefault(str(slot), {})[name] = [center, scale, lo, hi]
    return out


def normalize(profile, slot, raw, names):
    stats = profile.get("slots", {}).get(str(slot), {})
    out = {}
    for name in names:
        x = value(raw, name)
        if x is None or name not in stats:
            continue
        center, scale, lo, hi = stats[name]
        if lo is None:
            check(type(x) is bool, "BINARY_FACTOR_TYPE")
        else:
            check(number(x), "CONTINUOUS_FACTOR_TYPE")
            x = min(hi, max(lo, x))
        out[name] = (x - center) / scale
    return out
