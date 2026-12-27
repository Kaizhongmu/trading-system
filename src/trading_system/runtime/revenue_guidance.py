"""Offline daily research only. Compare reported revenue with management's last knowable range."""
from __future__ import annotations

from decimal import Decimal, localcontext
import re

from ..core import ET, check, instant
from .book import ticker
from .sec_facts import _cik, _date, _span

VERSION = "revenue-guidance/1"
_SCOPE = ("period_start", "period_end", "metric", "basis", "currency", "unit")
_SOURCE = ("release_ref", "source_ref", "source_kind", "published_at", "received_at", "available_at")


def _number(raw):
    check(type(raw) is str and re.fullmatch(r"[0-9]{1,24}(?:\.[0-9]{1,12})?", raw), "INVALID_AMOUNT")
    return Decimal(raw)


def _bounds(row):
    # Both endpoints (or the midpoint and tolerance) must come from ONE edition.
    if "bounds" in row:
        values = row["bounds"]
        check(
            type(values) is list and len(values) == 2 and not {"midpoint", "plus_minus_pct"} & row.keys(),
            "INCOMPLETE_RANGE",
        )
        lo, hi = map(_number, values)
    else:
        center, pct = _number(row["midpoint"]), _number(row["plus_minus_pct"])
        width = center * pct / 100
        lo, hi = center - width, center + width
    check(0 <= lo < hi, "INVALID_RANGE")
    return lo, hi


def _decimal(x):
    return format(x.normalize(), "f")


def distance(value, guidance):
    """R9-02 arithmetic alone makes no claim about historical availability."""
    with localcontext() as ctx:
        ctx.prec = 80
        actual = _number(value)
        lo, hi = _bounds(guidance)
        return dict(
            actual=value,
            bounds=[_decimal(lo), _decimal(hi)],
            position="below" if actual < lo else "above" if actual > hi else "within",
            distance=_decimal(min(abs(actual - lo), abs(actual - hi))),
        )


def _edition(rows, *, actual):
    """Select by original publication, never by the receipt time of a reprint."""
    check(rows, "ACTUAL_UNAVAILABLE" if actual else "NO_PRIOR_GUIDANCE")
    groups, origins = {}, {}
    for row in rows:
        check(
            row["source_kind"] in ("issuer", "exhibit")
            and all(re.fullmatch("[a-f0-9]{64}", row[k]) for k in ("source_ref", "release_ref")),
            "UNVERIFIED_ORIGIN",
        )
        # Check immutable source metadata before even choosing the latest edition.
        origin = tuple(row[k] for k in _SOURCE)
        check(origins.setdefault(row["source_ref"], origin) == origin, "CONFLICTING_ORIGIN")
        groups.setdefault(row["release_ref"], []).append(row)
    # SEC copies and the corresponding issuer bulletin share a release_ref.
    times = {k: min(instant(r["published_at"]) for r in copies) for k, copies in groups.items()}
    target = min(times.values()) if actual else max(times.values())
    # A different reported actual visible as of the query requires adjudication.
    chosen = [r for k, copies in groups.items() if actual or times[k] == target for r in copies]
    chosen.sort(key=lambda r: (instant(r["available_at"]), r["source_ref"]))
    first = chosen[0]
    for r in chosen:
        check(all(r[k] == first[k] for k in _SCOPE), "CONFLICTING_SCOPE")
        if actual:
            check(_number(r["value"]) == _number(first["value"]), "CONFLICTING_ACTUAL")
        else:
            check(_bounds(r) == _bounds(first), "CONFLICTING_GUIDANCE")
    sources = {}
    for r in chosen:
        sources.setdefault(r["source_ref"], {k: r[k] for k in _SOURCE})
    return first, target, list(sources.values())


def _pair(packet):
    cutoff = instant(packet["as_of"])
    symbol, cik, quarter = ticker(packet["symbol"]), _cik(packet["cik"]), packet["quarter"]
    check(re.fullmatch(r"[0-9]{4}Q[1-4]", quarter), "QUARTER")
    actuals, forecasts = [], []
    for row in packet["rows"]:
        if row["symbol"] != symbol or row["quarter"] != quarter or _cik(row["cik"]) != cik:
            continue
        if row["metric"] != "revenue" or row["kind"] not in ("actual", "management_guidance"):
            continue
        if instant(row["available_at"]) > cutoff:
            continue
        check(
            instant(row["published_at"]) <= instant(row["received_at"]) <= instant(row["available_at"]),
            "EVIDENCE_CLOCK",
        )
        (actuals if row["kind"] == "actual" else forecasts).append(row)
    actual, first_public, actual_sources = _edition(actuals, actual=True)
    before = [r for r in forecasts if instant(r["available_at"]) < first_public]
    prior, _, guidance_sources = _edition(before, actual=False)
    check(all(actual[k] == prior[k] for k in _SCOPE), "NONCOMPARABLE")
    for key in ("release_ref", "source_ref"):
        check(not {r[key] for r in actual_sources} & {r[key] for r in guidance_sources}, "SAME_RELEASE")
    # Use the existing single-quarter check after matching exact fiscal dates.
    check(
        _span(dict(start=actual["period_start"], end=actual["period_end"]))
        and _date(actual["period_end"]) <= first_public.astimezone(ET).date()
        and type(actual["basis"]) is str
        and actual["basis"].strip().casefold() not in ("", "unknown", "n/a")
        and re.fullmatch("[A-Z]{3}", actual["currency"])
        and actual["currency"] not in ("XXX", "UNK")
        and actual["unit"] in ("units", "thousand", "million", "billion"),
        "INCOMPLETE_SCOPE",
    )
    return dict(
        status="research",
        symbol=symbol,
        cik=cik,
        quarter=quarter,
        as_of=packet["as_of"],
        first_actual_available_at=actual["available_at"],
        # A later copy can establish an earlier public cutoff. This comparison
        # cannot predate the evidence needed for that choice.
        available_at=max((r["available_at"] for r in actual_sources + guidance_sources), key=instant),
        actual_sources=actual_sources,
        guidance_sources=guidance_sources,
        **{k: actual[k] for k in _SCOPE},
        **distance(actual["value"], prior),
    )


def compare(packet):
    """One quarter, one result. No consensus, event write, training label or trading signal."""
    try:
        with localcontext() as ctx:
            ctx.prec = 80
            return dict(feature=VERSION, **_pair(packet))
    except (ValueError, TypeError, KeyError, OverflowError, ArithmeticError) as exc:
        reason = (
            str(exc)
            if isinstance(exc, ValueError) and re.fullmatch("[A-Z_]+", str(exc))
            else "INCOMPLETE"
        )
        return dict(feature=VERSION, status="unknown", reason=reason)
