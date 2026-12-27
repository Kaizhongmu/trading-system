"""D292 past-return scale from the issued daily profile, per closed slot."""
from __future__ import annotations

from math import fsum, isfinite, sqrt
from types import MappingProxyType

from .core import canonical, check, digest, instant
from .slots import MINUTE, _minutes


PROFILE = "closed-bars/2"
PERIODS = MappingProxyType({f"momentum_{n}m": n for n in (5, 15, 30)})


def scales(prior, slot_end, keys, calendar):
    """The independent reviewer must witness each selected clock-specific reference.

    A 5-minute interval can cross a bucket. Only the observed past receives mass,
    including the first partial two-minute slot. Zero mass is not a zero return.
    """
    names = PERIODS.keys() & set(keys)
    if not names:
        return {}
    end = instant(slot_end)
    buckets = prior["variance_shares"]
    opening, close = buckets[0]["bucket_start"], buckets[-1]["bucket_end"]
    minutes = _minutes(opening, close, buckets)
    stop, tail = divmod(end - instant(opening), MINUTE)
    check(
        isinstance(calendar, str)
        and calendar.strip()
        and not tail
        and 0 < stop <= len(minutes)
        and stop % 2 == 0
        and instant(prior["cutoff_at"]) <= instant(opening),
        "R02_MOMENTUM_CLOCK",
    )
    sigma = prior["sigma_day_bps"]
    check(type(sigma) in (int, float) and isfinite(sigma) and sigma > 0, "R02_MOMENTUM_SCALE")
    # Intraday scales only become effective at the regular open, after preflight.
    effective = instant(opening).isoformat()
    pin = digest(canonical(prior))
    total = fsum(minutes)
    result = {}
    for name in sorted(names):
        n = PERIODS[name]
        if n > stop:
            continue
        mass = fsum(minutes[stop - n : stop]) / total
        scale = sigma * sqrt(mass)
        check(isfinite(scale) and scale > 0, "R02_MOMENTUM_SCALE")
        result[n] = dict(
            instrument_id=prior["instrument_id"],
            minutes=n,
            slot_end=end.isoformat(),
            available_at=effective,
            sigma_bps=scale,
            reference_ref=digest(
                canonical([PROFILE, name, pin, calendar, effective, end.isoformat(), scale])
            ),
        )
    return result


def reviewed(day, features, proof):
    """Rebuild signed scale provenance for maturity, historical and current views."""
    from . import slot_opening

    rows = {}
    for f in features["factors"]:
        k = f["factor_id"]
        if k not in PERIODS:
            continue
        if f["value"]["transform"] == "MISSING":
            check("opening_plan" in day, "R02_MOMENTUM_CLOCK")
            end = features["slot_end"]
            state = slot_opening.application(day["opening_plan"], day["prior"], instant(end))
            check(
                k in state["waiting"]
                and state["reference"] in proof["approved_refs"]
                and f == slot_opening.marker(k, end),
                "R02_MOMENTUM_CLOCK",
            )
        else:
            rows[k] = f
    if not rows:
        return []
    prior, approved_refs = day["prior"], proof["approved_refs"]
    end = instant(features["slot_end"])
    check(
        features["prior_card_id"] == prior["prior_card_id"]
        and features["instrument_id"] == prior["instrument_id"]
        and features["target_session"] == prior["target_session"]
        and features["slot_minutes"] == 2,
        "R02_MOMENTUM_SCOPE",
    )
    source = scales(prior, features["slot_end"], rows, day["calendar_version"])
    result = []
    for key in sorted(rows, key=PERIODS.get):
        row = rows[key]
        n = PERIODS[key]
        check(n in source and source[n]["reference_ref"] in approved_refs, "R02_MOMENTUM_REFERENCE")
        check(
            instant(row["source_bar_end"]) == instant(row["effective_from"]) == end
            and row["value"]["transform"] == "WINSOR_Z",
            "R02_MOMENTUM_CLOCK",
        )
        result.append(dict(factor_id=key, start=(end - n * MINUTE).isoformat(), **source[n]))
    return result
