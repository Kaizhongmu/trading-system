"""S29 trial only. Directional events use reviewed, centered boolean indicators."""
from __future__ import annotations

from functools import lru_cache
from typing import NamedTuple

from . import candles, intraday, slot_candles, slot_opening
from .core import check, canonical, digest, instant
from .slots import MINUTE

METHOD = "reviewed-reversals/1"
WEAK = 0.25
DIRECTIONS = {
    "hammer": (1, 1),
    "inverted_hammer": (1, 1),
    "dragonfly_doji": (1, 1),
    "shooting_star": (-1, 1),
    "hanging_man": (-1, 1),
    "gravestone_doji": (-1, 1),
    "bullish_engulfing": (1, 2),
    "bearish_engulfing": (-1, 2),
    "morning_star": (1, 3),
}


def pin(x):
    return digest(canonical(x))


class Definition(NamedTuple):
    period: int
    pattern: str
    confirmed: bool
    direction: int
    span: int

    @property
    def multiplier(self):
        return self.direction * (1 if self.confirmed else WEAK)

    @property
    def minimum(self):
        # One-bar reversals need 14 earlier observations. Engulfings need a
        # trend before both bodies. The first star candle uses its own ATR.
        return (15 if self.span == 1 else 16) + int(self.confirmed)

    def first(self, width, restart):
        start = (restart + self.period - 1) // self.period * self.period
        elapsed = start + self.period * self.minimum
        return (elapsed // width) if self.confirmed else ((elapsed - 1) // width)


@lru_cache(maxsize=256)
def definition(key):
    # Distinct from research keys such as c2_confirmed_hammer, which used
    # continuous standardized amplitudes. Evening star still needs a decision.
    if type(key) is not str:
        return None
    for n in slot_candles.PERIODS:
        for confirmed, tag in ((True, "confirmed"), (False, "weak")):
            prefix = f"c{n}_{tag}_flag_"
            if key.startswith(prefix):
                pattern = key[len(prefix) :]
                if pattern in DIRECTIONS:
                    return Definition(n, pattern, confirmed, *DIRECTIONS[pattern])
    return None


def profile(keys):
    return dict(
        method=METHOD,
        decision="S29",
        weak_scale=WEAK,
        periods=sorted({definition(k).period for k in keys}),
        factors=sorted(keys),
    )


def validate(review, required, session):
    names = {k for k in required if definition(k)}
    declared = "reversal_profile" in review
    check(bool(names) == declared, "R02_REVERSAL_PROFILE")
    if declared:
        check(canonical(review["reversal_profile"]) == canonical(profile(names)), "R02_REVERSAL_PROFILE")
        length = (instant(session["close_at"]) - instant(session["open_at"])) // MINUTE
        check(max(definition(k).first(2, 0) for k in names) < (length - 6) // 2, "R02_REVERSAL_SESSION")
    return declared


def scaled(key, score):
    term = definition(key)
    return term.multiplier * score if term else score


def _clock(spec, opening, end, reset):
    count, tail = divmod(end - opening, MINUTE)
    check(
        type(reset) is int and 0 <= reset <= count and not tail and count > 0 and count % 2 == 0,
        "R02_REVERSAL_CLOCK",
    )
    # At t the confirming close at t is still unusable. Never gate the
    # previous close on the body of a new, unrelated candle.
    end_minute = count - (2 if spec.confirmed else 0)
    blocks = intraday._blocks(end_minute, reset, spec.period)
    check(len(blocks) >= spec.minimum, "R02_REVERSAL_WARMUP")
    closed = opening + (blocks[-1] + spec.period) * MINUTE
    return blocks, closed


def _detect(spec, shapes, source, end):
    confirm = spec.confirmed
    if confirm and source + 2 * MINUTE != end:
        return False
    group = shapes[:-1] if confirm else shapes
    levels = slot_candles._levels(group)
    check(all(c.body and c.width for c in group[-spec.span :]), "R02_REVERSAL_GEOMETRY")
    if spec.span < 3:
        trend = candles._trend(group[: -spec.span], levels[-1 - spec.span])
        check(trend is not None, "R02_REVERSAL_BACKGROUND")
    else:
        check(levels[-3] is not None and levels[-3] > 0, "R02_REVERSAL_BACKGROUND")
    _, pending = candles._patterns(group, levels, None)
    match = pending.get(spec.pattern)
    if not match:
        return False
    check(match == (spec.direction, spec.span), "R02_REVERSAL_PROFILE")
    return not confirm or candles._breakout(group[-spec.span :], shapes[-1], spec.direction)


def _shape(row):
    return slot_candles._shape(*row[:4])


def _bars(rows, hashes, period, blocks):
    result = []
    for i in blocks:
        part = rows[i : i + period]
        result.append(
            [
                part[0]["open"],
                max(r["high"] for r in part),
                min(r["low"] for r in part),
                part[-1]["close"],
                hashes[i + period - 1],
            ]
        )
    return result


def reading(spec, key, bars, closed, end, *, day, symbol, prior_id, reset, panel):
    shapes = [_shape(r) for r in bars]
    hit = _detect(spec, shapes, closed, end)
    due = not spec.confirmed or closed + 2 * MINUTE == end
    shape_end = closed - (spec.period * MINUTE if spec.confirmed else 0 * MINUTE)
    formation = shapes[-1 - spec.span : -1] if spec.confirmed else shapes[-spec.span :]
    item = dict(
        method=METHOD,
        key=key,
        day=day,
        symbol=symbol,
        prior_card_id=prior_id,
        period=spec.period,
        pattern=spec.pattern,
        phase="confirmation" if spec.confirmed else "weak",
        direction=spec.direction,
        multiplier=spec.multiplier,
        reset=reset,
        formed_at=shape_end.isoformat(),
        source_bar_end=closed.isoformat(),
        effective_from=end.isoformat(),
        due=due,
        active=hit,
        boundary=float(
            max(c.high for c in formation) if spec.direction == 1 else min(c.low for c in formation)
        ),
        confirmation_close=float(shapes[-1].close) if spec.confirmed else None,
        history=panel,
        original=bars[-1][4],
        prefix=pin(bars),
    )
    return dict(item, reference=pin(item))


def readings(names, panels, prior, rows, hashes, reset, end):
    opening = instant(prior["variance_shares"][0]["bucket_start"])
    count = (end - opening) // MINUTE
    check(count == len(rows) == len(hashes), "R02_REVERSAL_CLOCK")
    offset = str((count - 2) % 30)
    result = {}
    prefixes = {}
    for key in sorted(names):
        spec = definition(key)
        blocks, closed = _clock(spec, opening, end, reset)
        pair = spec.period, closed
        if pair not in prefixes:
            prefixes[pair] = _bars(rows, hashes, spec.period, blocks)
        result[key] = reading(
            spec,
            key,
            prefixes[pair],
            closed,
            end,
            day=prior["target_session"],
            symbol=prior["instrument_id"],
            prior_id=prior["prior_card_id"],
            reset=reset,
            panel=panels[key][offset],
        )
    return result


def _valid_pin(value):
    return type(value) is str and len(value) == 64 and all(x in "0123456789abcdef" for x in value)


def _agree(traces, opening, start, period, bar):
    """Different timeframes of the same share must describe the same trade range."""
    stop = start + period
    stamp = opening + stop * MINUTE
    key = ("reversal", period, stamp)
    if key in traces:
        check(traces[key] == bar, "R02_REVERSAL_HISTORY")
        return
    traces[key] = bar
    for leg, when, price in (("open", opening + start * MINUTE, bar[0]), ("close", stamp, bar[3])):
        check(traces.setdefault(("ohlc", leg, when), price) == price, "R02_REVERSAL_HISTORY")
    for other in slot_candles.PERIODS:
        if period == other:
            continue
        large, small = max(other, period), min(other, period)
        right = opening + (start // large + 1) * large * MINUTE
        parent = traces.get(("reversal", large, right))
        if parent is None:
            continue
        parts = [traces.get(("reversal", small, right - i * MINUTE)) for i in range(0, large, small)]
        present = [p for p in parts if p is not None]
        check(all(p[1] <= parent[1] and p[2] >= parent[2] for p in present), "R02_REVERSAL_HISTORY")
        if len(present) == len(parts):
            check(
                parent[1] == max(p[1] for p in parts) and parent[2] == min(p[2] for p in parts),
                "R02_REVERSAL_HISTORY",
            )


def historical(point, key, opening, traces):
    """A reviewed historical flag must be reproducible without a later bar."""
    value = point["value"]
    segment = point["reversal"]
    if value is None:
        check(segment is None, "R02_REVERSAL_HISTORY")
        return
    check(
        type(value) is bool and type(segment) is dict and set(segment) == {"bars", "reset"},
        "R02_REVERSAL_HISTORY",
    )
    end = instant(point["slot_end"])
    spec = definition(key)
    blocks, closed = _clock(spec, opening, end, segment["reset"])
    slot_opening.historical_restart(traces, opening, end, segment["reset"])
    bars = segment["bars"]
    check(type(bars) is list and len(bars) == len(blocks), "R02_REVERSAL_HISTORY")
    shapes = []
    for start, bar in zip(blocks, bars):
        check(type(bar) is list and len(bar) == 5 and _valid_pin(bar[4]), "R02_REVERSAL_HISTORY")
        shape = _shape(bar)
        shapes.append(shape)
        stamp = opening + (start + spec.period) * MINUTE
        origin = ("equity", stamp)
        check(
            traces.setdefault(bar[4], origin) == origin
            and traces.setdefault(("bar", origin), bar[4]) == bar[4],
            "R02_REVERSAL_HISTORY",
        )
        _agree(traces, opening, start, spec.period, bar)
    check(value is _detect(spec, shapes, closed, end), "R02_REVERSAL_HISTORY")


def required(day, index):
    keys = day.get("reversal_profile", {}).get("factors", ())
    starts = day.get("opening_plan", {}).get("starts", {})
    return sorted(k for k in keys if starts.get(k, 0) <= index)


def checked(day, record):
    entries = {x["factor_id"]: x for x in record["features"]["factors"] if definition(x["factor_id"])}
    if "reversal_profile" not in day:
        check(not entries and "reversals" not in record, "R02_REVERSAL_PROFILE")
        return
    check(
        entries and canonical(profile(entries)) == canonical(day["reversal_profile"]),
        "R02_REVERSAL_PROFILE",
    )
    active = required(day, record["slot"])
    check(
        sorted(record.get("reversals", {})) == active and bool(active) == ("reversals" in record),
        "R02_REVERSAL_REFERENCE",
    )
    end = instant(record["end"])
    opening = instant(day["prior"]["variance_shares"][0]["bucket_start"])
    for key in active:
        term = definition(key)
        obs = record["reversals"][key]
        item = entries[key]
        value = item["value"]
        _, closed = _clock(term, opening, end, obs["reset"])
        check(
            obs["method"] == METHOD
            and obs["key"] == key
            and obs["symbol"] == day["symbol"]
            and obs["day"] == day["day"]
            and obs["prior_card_id"] == day["prior"]["prior_card_id"]
            and obs["history"] == day["reversal_panels"][key][str(2 * record["slot"] % 30)]
            and obs["reference"] == pin({k: v for k, v in obs.items() if k != "reference"})
            and obs["reference"] in record["proof"]["approved_refs"]
            and obs["multiplier"] == term.multiplier
            and obs["direction"] == term.direction
            and instant(obs["formed_at"]) == closed - int(term.confirmed) * term.period * MINUTE
            and instant(item["source_bar_end"]) == instant(obs["source_bar_end"]) == closed
            and instant(item["effective_from"]) == instant(obs["effective_from"]) == end
            and value["transform"] == "CENTER_BINARY"
            and type(value["raw"]) is bool
            and value["raw"] is obs["active"]
            and type(value["centered"]) in (int, float)
            and -1 <= value["centered"] <= 1,
            "R02_REVERSAL_REFERENCE",
        )
