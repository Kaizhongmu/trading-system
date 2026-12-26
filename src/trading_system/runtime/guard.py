"""Persistent research holds and as-of T16–T18 diagnostics."""
from __future__ import annotations

from .. import safety
from ..calibration import log_score
from ..core import canonical, check, digest, instant
from . import daily_coverage

# docs/review/04-首批参数表.md. Research defaults only.
DEFAULTS = dict(
    T16_gap_pp=10, T16_min_days=60, T17_windows=3, T17_t=-2, T18_missing_pct=1, T18_inclusive=True
)


def thresholds(settings):
    overrides = settings.get("safety", {})
    check(type(overrides) is dict and overrides.keys() <= DEFAULTS.keys(), "SAFETY_OPTIONS")
    candidate = dict(DEFAULTS, **overrides)
    candidate["version"] = digest(canonical(["research-1", candidate]))
    safety._trial(candidate)
    return candidate


def outstanding(book, at, symbol, part):
    return [
        (key, r)
        for key, r, _ in book.rows("incident", at, labeled=False)
        if r["scope"] in ("ALL", symbol)
        and r["part"] == part
        and r["initialization"] == getattr(book, "initializing", False)
    ]


def recover(book, receipts, at):
    closed = []
    for r in receipts:
        original = book.read("incident", r["incident"])
        if not original or r.get("part", original["part"]) != original["part"]:
            continue
        for key, issue in outstanding(book, at, r["symbol"], original["part"]):
            if (
                key == r["incident"]
                and issue["scope"] == r["scope"]
                and instant(issue["at"]) < instant(r["available_at"]) <= instant(at)
            ):
                book.label(
                    "incident",
                    key,
                    dict(at=at, review_ref=r["review_ref"], health_ref=r["health_ref"], production=False),
                )
                closed.append(key)
    return closed


def trip(book, at, part, scope, reasons):
    if not reasons:
        return
    older = {
        cause
        for _, r in outstanding(book, at, scope, part)
        if r["scope"] == scope
        for cause in r["reasons"]
    }
    new = sorted(set(reasons) - older)
    if new:
        data = dict(
            scope=scope,
            at=at,
            part=part,
            reasons=new,
            production=False,
            initialization=getattr(book, "initializing", False),
        )
        key = digest(canonical(data))
        if not book.read("incident", key):
            book.send("incident", key, data)


def slot_holds(book, symbol, at, gaps):
    trip(book, at, "PART2", "ALL", [g for g in gaps if g.startswith(("MARKET_", "SECTOR_"))])
    trip(
        book,
        at,
        "PART2",
        symbol,
        [
            g
            for g in gaps
            if g.startswith(("SYMBOL_", "SLOT_", "LATE_"))
            and g not in ("SYMBOL_HALTED_OR_WARMUP", "SYMBOL_OPEN_UNAVAILABLE")
        ],
    )
    active = outstanding(book, at, symbol, "PART2")
    return sorted({"HOLD_" + r["scope"] for _, r in active})


def _daily(day, row, label, hit):
    delta = dict(zero_return=None, previous_volatility=None, market_beta=None)
    coverage = quality = None
    if row:
        if row["issued"] and label:
            c, y = row["card"], label["id"]
            ref = log_score(y, c["mu_id"], c["sigma_day"])
            delta["zero_return"] = ref - log_score(y, 0, c["sigma_day"])
            delta["market_beta"] = ref - log_score(y, c["market_id"], c["sigma_day"])
            if c["sigma_yesterday"]:
                delta["previous_volatility"] = ref - log_score(y, 0, c["sigma_yesterday"])
            if hit is not None:
                coverage = [int(hit), 1]
    return dict(session_date=day, coverage90=coverage, quality=quality, deltas=delta)


def _minute(day, review):
    delta = dict(zero_prediction=None, market_beta=None, ofi_only=None)
    coverage = quality = None
    if review:
        line = review["days"][0]
        quality = [
            line["missing_sources"] + line["planned"] - line["checked"],
            line["planned"] - line["halted_warmup"],
        ]
        m = review["six_minutes"]["model"]
        if m["n"]:
            coverage = [round(m["gaussian90"] * m["n"]), m["n"]]
        for name, k in (("zero", "zero_prediction"), ("market", "market_beta"), ("ofi", "ofi_only")):
            pair = review["six_minutes"]["paired"][name]
            planned = line["planned"]
            warming = line.get("clock_warmup", 0)
            if (
                pair["n"] == planned - warming > 0
                and line.get("labeled", 0) == planned
                and line.get("clock_warmup_labeled", 0) == warming
            ):
                delta[k] = pair["delta_log_score"]
    return dict(
        session_date=day,
        coverage90=coverage,
        quality=quality,
        deltas=delta,
        ofi_mode="TRUE_OFI" if delta["ofi_only"] is not None else "MISSING",
    )


def assess(book, settings, dates, at, day):
    trial = thresholds(settings)
    selection_ref = digest(canonical(settings))
    records, labels, warm = daily_coverage.history(book, "", day, at)
    rows = {
        k: (m, labels.get(k))
        for k, m in records.items()
        if digest(canonical(m["settings"])) == selection_ref
    }
    if not rows:
        return {}
    first = min(rows)
    history = {"PART1": [], "PART2": []}
    closed = [
        d
        for d, session in dates.items()
        if first <= d <= day and session["close_at"] and instant(session["close_at"]) <= instant(at)
    ]
    window = closed[-120:] if not getattr(book, "initializing", False) else []
    scope = daily_coverage.latest([d for d in window if d not in warm], records, selection_ref)
    eligible = set(window) - warm
    for d in closed:
        row, label = rows.get(d, (None, None))
        review = book.read("review", d) if row else None
        if review and instant(review["as_of"]) > instant(at):
            review = None
        hit = None
        if d in eligible:
            hit = daily_coverage.matched(dates[d], row, label, selection_ref, scope)["hits"]["id"]
        history["PART1"].append(_daily(d, row, label, hit))
        # Exclude only an explicitly unplanned pre-initialization prefix.
        # Once the plan starts, a missing daily or minute row is still a gap.
        if not row or row.get("minute_scheduled", True):
            history["PART2"].append(_minute(d, review))
    output = {}
    for part, items in history.items():
        if not items:
            continue
        pin = digest(canonical([part, items, trial]))
        monitor = safety.diagnose(part=part, daily=items, candidate=trial, verified_digest=pin)
        alerts = []
        if monitor["T16"]["would_alert"]:
            alerts.append("T16_COVERAGE")
        for name, record in monitor["T17"].items():
            if record["windows"] and record["windows"][-1]["would_alert"]:
                alerts.append("T17_" + name)
        quality = monitor["T18"][-1]
        if quality["would_alert"] and quality["session_date"] == day:
            alerts.append("T18_DAILY_MISSING")
        trip(book, at, part, settings["symbol"], alerts)
        output[part] = dict(
            trial=trial,
            evidence=pin,
            T16=monitor["T16"],
            T17=monitor["T17"],
            T18=quality,
            alerts=alerts,
            production=False,
            confirmed=False,
        )
        if part == "PART1":
            output[part]["coverage_scope"] = scope
    return output
