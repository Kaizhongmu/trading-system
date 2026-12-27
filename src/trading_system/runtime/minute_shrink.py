"""SV138-S6. Fit one bounded W6 weight before open in an isolated run.

Each earlier day has equal mass, including on short sessions. Only the
activation reader needs labels. Issuance and readback use frozen messages.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from math import erfc, fsum, sqrt

from ..core import canonical, check, decode, instant
from ..slots import HORIZON, MINUTE, latency_status, step
from . import minute_window
from .clock import et
from .inputs import utc
from .signal_factors import number, pin, scope
from .signal_kernel import verified

VERSION = "SV138-S6"
RIDGE = 0.01
MIN_DAYS = 2
_MODES = ("fixture", "replay")
_ERRORS = (ValueError, KeyError, IndexError, TypeError, ArithmeticError, AttributeError)


def _mean(values):
    return fsum(values) / len(values)


def fit_points(points):
    """Validated, mature prefix only. Absent W6 never censors a direction label.

    Input per issue: day, actual bps, original mean bps, sigma bps, W6 mean or None.
    Minimize mean_day(mean_slot((y - coefficient*x)**2)) + RIDGE*coefficient**2.
    """
    votes, pairs = defaultdict(list), defaultdict(list)
    last = ""
    for day, actual, mu, sigma, window in points:
        check(
            date.fromisoformat(day).isoformat() == day >= last
            and all(number(v) for v in (actual, mu, sigma))
            and sigma > 0
            and (window is None or number(window)),
            "SHRINK_POINT",
        )
        last = day
        if actual != 0:
            votes[day].append(actual > 0)
        if window is not None:
            x, y = (window - mu) / sigma, (actual - mu) / sigma
            check(number(x * x) and number(x * y), "SHRINK_SCALE")
            pairs[day].append((x * x, x * y))
    coefficient = prior = None
    if len(pairs) >= MIN_DAYS:
        xx, xy = (
            _mean([_mean([pair[i] for pair in values]) for values in pairs.values()]) for i in (0, 1)
        )
        coefficient = min(1.0, max(0.0, xy / (xx + RIDGE)))
    if len(votes) >= MIN_DAYS:
        prior = _mean([_mean(v) for v in votes.values()])
    return dict(
        dates=list(pairs),
        days=len(pairs),
        samples=sum(map(len, pairs.values())),
        prior_dates=list(votes),
        prior_days=len(votes),
        prior_samples=sum(map(len, votes.values())),
        coefficient=coefficient,
        prior_up=prior,
        gap="SHORT_SHRINK_HISTORY" if coefficient is None else None,
        prior_gap="SHORT_PRIOR_HISTORY" if prior is None else None,
    )


def apply(mu_original, sigma, mu_window_or_None, fit):
    """Score a single research issue, retaining the original if either input is absent."""
    weight, window = fit["coefficient"], mu_window_or_None
    check(
        number(mu_original)
        and number(sigma)
        and sigma > 0
        and (window is None or number(window))
        and (weight is None or (number(weight) and 0 <= weight <= 1)),
        "SHRINK_INPUT",
    )
    gap = "NO_WINDOW" if window is None else fit["gap"]
    mu = mu_original if gap else mu_original + weight * (window - mu_original)
    check(number(mu), "SHRINK_MEAN")
    return dict(
        status="fallback" if gap else "research",
        gap=gap,
        mean_bps=mu,
        sigma_bps=sigma,
        p_up=0.5 * erfc(-mu / sigma / sqrt(2)),
        coefficient=weight,
        prior_up=fit["prior_up"],
    )


def _identity(mode, daily):
    card, settings, cp = daily["card"], daily["settings"], daily["checkpoint"]
    day, at = daily["day"], daily["at"]
    selection = pin(settings)
    check(
        mode in _MODES
        and daily["issued"] is True
        and daily["minute_scheduled"] is True
        and not daily.get("initialization")
        and cp["eligible"] is True
        and not cp["holds"]
        and cp["target"] == card["target"] == day
        and cp["card"] == pin(card)
        and cp["at"] == card["at"]
        and cp["settings"] == settings
        and selection == card["selection_ref"]
        and daily["symbol"] == settings["symbol"] == card["symbol"]
        and instant(card["at"]) <= instant(at) == et(day, "09:00"),
        "SHRINK_ACTIVATION",
    )
    return dict(
        version=VERSION,
        mode=mode,
        day=day,
        at=at,
        selection=selection,
        card=cp["card"],
        model=cp["model"],
        window_version=minute_window.VERSION,
        parameters=pin(daily.get("minute_residual_parameters")),
        ridge=RIDGE,
        min_days=MIN_DAYS,
    )


def _primary(row, daily, identity):
    """Verify the primary independently of R1, W6 and the availability of a label."""
    p, f, day = row["prediction"], row["features"], daily["day"]
    width, slot = step(daily["settings"]["minutes"]), row["slot"]
    end = instant(row["end"])
    check(
        verified(p)
        and verified(f)
        and not p["gaps"]
        and not f["gaps"]
        and not row.get("initialization")
        and p["model_used"] != "WARMUP_DRIFT"
        and all(p.get(k) is False for k in ("production", "published", "orders"))
        and number(p["mean_bps"])
        and number(p["sigma_bps"])
        and p["sigma_bps"] > 0
        and row["selection"] == identity["selection"]
        and row["symbol"] == daily["symbol"]
        and row["day"] == day == p["day"] == f["day"]
        and p["features_digest"] == f["digest"]
        and f["card_digest"] == identity["card"]
        and p["card_version"] == f["card_version"] == daily["card"]["version"]
        and f["scope"] == scope(daily["settings"])
        and f["transform_at"] == p["transform_at"]
        and type(slot) is int
        and slot >= 0
        and slot == p["slot"] == f["slot"]
        and instant(p["slot_end"]) == end == instant(f["slot_end"])
        and end == et(day, "09:30") + (slot + 1) * width
        and end + HORIZON == instant(p["horizon_end"])
        and type(f["duration"]) is int
        and (slot + 1) * width + HORIZON <= f["duration"] * MINUTE <= 390 * MINUTE
        and row["at"] == p["issued_at"]
        and row["input_cutoff"] == p["input_cutoff"] == f["available_at"]
        and end <= instant(row["input_cutoff"]) <= instant(row["at"])
        and latency_status(instant(row["at"]) - end) == "READY",
        "SHRINK_PRIMARY",
    )
    return p


def fit(mode, daily, history, *, eligibility=None):
    """Freeze from (previous activation, issued slot, label or None) tuples.

    Unlabeled features may verify an already-issued window but never train.
    The key is unique in Book. Ambiguous duplicates fail closed here too.
    """
    if mode not in _MODES:
        return None
    try:
        identity = _identity(mode, daily)
        cutoff = instant(daily["at"])
    except _ERRORS:
        return None
    rows, points, evidence = {}, [], []
    cache = {}
    for old, row, label in history:
        try:
            day, slot = row["day"], row["slot"]
            if not (day < daily["day"] and instant(row["at"]) < cutoff):
                continue
            cached, old_id = cache.get(day, (None, None))
            if cached is not old:
                old_id = _identity(mode, old)
                if old_id["selection"] != identity["selection"] or old_id["day"] != day:
                    continue
                if cached is not None and old_id != cache[day][1]:
                    return None
                cache[day] = old, old_id
            p = _primary(row, old, old_id)
            key = day, slot
            if key in rows:
                return None
            rows[key] = (old, row, p, label)
        except _ERRORS:
            continue
    n = HORIZON // step(daily["settings"]["minutes"])
    for day, slot in sorted(rows):
        old, row, p, label = rows[day, slot]
        if not label:
            continue
        try:
            available = instant(label["available_at"])
            check(
                instant(p["horizon_end"])
                == instant(label["end"])
                <= instant(label.get("input_cutoff", label["available_at"]))
                <= available
                < cutoff
                and number(label["actual_bps"])
                and isinstance(label["source"], str)
                and len(label["source"]) == 64,
                "SHRINK_LABEL",
            )
            allow_label, allow_window = eligibility(row) if eligibility else (True, True)
            if not allow_label:
                continue
            previous = [rows[day, i][1] if (day, i) in rows else None for i in range(slot - n + 1, slot)]
            window = minute_window.recorded(mode, row, old, previous) if allow_window else None
            used = window if window and window["status"] == "research" else None
            actual = label["actual_bps"]
            if actual == 0 and not used:
                continue
            ref = pin([day, slot, p["digest"], label, used])
            evidence.append(ref)
            points.append((day, actual, p["mean_bps"], p["sigma_bps"], used and used["mean_bps"]))
        except _ERRORS:
            continue
    try:
        state = dict(identity, **fit_points(points), inputs_digest=pin(evidence))
    except _ERRORS:
        # A malformed numeric scale must not cancel the incumbent activation.
        return None
    return dict(state, digest=pin(state))


def _eligible(book, daily):
    """Use only objections actually received before this activation, never revise past scores."""
    from .inputs import Feed
    from .minute_resume import disputed_prefixes
    from .restrictions import trade_spans

    feed = Feed(book)
    settings = daily["settings"]
    before = (instant(daily["at"]) - timedelta(microseconds=1)).isoformat()
    veto = disputed_prefixes(book, before)
    known = {}

    def usable(row):
        day, end = row["day"], instant(row["end"])
        if day in veto and veto[day] <= end + HORIZON:
            return False, False
        if day not in known:
            stock, market, sector = (
                trade_spans(feed, settings[k], day, before, settings["peers"])
                for k in ("symbol", "market", "sector")
            )
            known[day] = stock, (*stock, *market, *sector)
        stock, anchors = known[day]
        if any(a < end + HORIZON and (b is None or b > end) for a, b in stock):
            return False, False
        # Preserve a valid direction label even when an earlier constituent
        # of its overlapping six-minute window has since been withdrawn.
        label_ok = not any(a < end and (b is None or b > end - MINUTE) for a, b in anchors)
        window_ok = not any(a < end and (b is None or b > end - HORIZON) for a, b in anchors)
        return label_ok, window_ok

    return usable


def freeze(book, daily):
    """One as-of scan at activation. No labels or DB reads in comparison()."""
    if book.mode not in _MODES or getattr(book, "initializing", False):
        return None
    at = daily["at"]
    plan = book.latest("plan", at) or {}
    floor = plan.get("first") or (plan.get("initialization") or {}).get("through_exclusive")
    cutoff = utc(at)
    # Limit reads to this symbol, earlier activations and the same configuration.
    # A task-level warm-up marker can exist even on a book without a plan.
    days = """
        SELECT d.id, d.body, d.at FROM messages d
        JOIN messages t ON t.topic='task' AND t.id=d.job AND t.at=d.at
        WHERE d.topic='daily' AND d.at<? AND d.id>=? AND d.id<?
        AND json_extract(CAST(d.body AS TEXT),'$.symbol')=?
        AND coalesce(json_extract(CAST(t.body AS TEXT),'$.initialization'),0)=0
        ORDER BY d.id
    """
    slots = """
        SELECT s.id, s.body, s.at, l.rowid, l.at, l.body FROM messages s
        LEFT JOIN labels l ON l.topic=s.topic AND l.id=s.id AND l.at<?
        WHERE s.topic='slot' AND s.at>=? AND s.at<? AND s.id LIKE ?
        AND json_extract(CAST(s.body AS TEXT),'$.symbol')=?
        ORDER BY s.at
    """

    def history():
        args = (cutoff, floor or "", daily["day"], daily["symbol"])
        for day, raw, sent in book.conn.execute(days, args):
            old = decode(raw)
            if not (
                old["issued"]
                and day == old["day"]
                and instant(old["at"]) == instant(sent)
                and old["settings"] == daily["settings"]
            ):
                continue
            close = utc(et(day, "16:00").isoformat())
            for key, raw, emitted, rowid, received, data in book.conn.execute(
                slots, (cutoff, sent, close, day + "/%", daily["symbol"])
            ):
                row = decode(raw)
                if key == f"{day}/{row['slot']}" and instant(emitted) == instant(row["at"]):
                    label = book.outcome("slot", rowid, received, data) if rowid else None
                    yield old, row, label

    return fit(book.mode, daily, history(), eligibility=_eligible(book, daily))


def comparison(mode, row, daily, history):
    """Only use this activation and the exact previously issued W6 receipt."""
    try:
        frozen = daily.get("minute_shrink_fit")
        if not frozen or not verified(frozen):
            return None
        identity = _identity(mode, daily)
        if any(frozen[k] != v for k, v in identity.items()):
            return None
        p = _primary(row, daily, identity)
        trial = minute_window.recorded(mode, row, daily, history)
        if "window_comparison" in row and not trial:
            return None
        window = trial["mean_bps"] if trial and trial["status"] == "research" else None
        value = apply(p["mean_bps"], p["sigma_bps"], window, frozen)
        return dict(
            value,
            version=VERSION,
            mode=mode,
            primary=p["digest"],
            card=p["card_version"],
            issued_at=row["at"],
            horizon_end=p["horizon_end"],
            fit_digest=frozen["digest"],
            window_digest=pin(trial) if trial else None,
            prior_gap=frozen["prior_gap"],
        )
    except _ERRORS:
        return None


def recorded(mode, row, daily, history):
    try:
        issued = row.get("shrink_comparison")
        if issued and canonical(issued) == canonical(comparison(mode, row, daily, history)):
            return issued
    except _ERRORS:
        pass
    return None
