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


def _applies(book, issue, at):
    # A research-only bar archive has no continuously operating upstream
    # producer to recover. Expiry is explicit on *new* such records only.
    if book.mode == "replay" and issue.get("archive_session") and issue["part"] == "PART2":
        from .clock import date_at

        return date_at(at) == issue["archive_session"]
    return True


def _coverage_session(book, at, part, reasons):
    if book.mode != "replay" or part != "PART2":
        return None
    transient = {"T18_DAILY_MISSING"}
    transient.update(
        leg + "_" + code
        for leg in ("SYMBOL", "MARKET", "SECTOR")
        for code in ("MISSING_OR_DUPLICATE_MINUTE", "NO_MINUTES")
    )
    if not reasons or not set(reasons) <= transient:
        return None
    plan = book.read("plan", "plan") or {}
    archive = plan.get("initialization", {}).get("bar_study")
    if not archive or plan.get("scope") != "isolated" or plan.get("production") is not False:
        return None
    from .bar_replay import VERSION
    from .clock import date_at

    if (
        archive.get("version") == VERSION
        and archive.get("coverage_scope") == "session"
        and archive.get("actual_latency") is False
        and archive.get("shadow_credit") == 0
        and archive == plan.get("sources", {}).get("bar_study")
    ):
        return date_at(at)
    return None


def outstanding(book, at, symbol, part):
    return [
        (key, r)
        for key, r, _ in book.rows("incident", at, labeled=False)
        if r["scope"] in ("ALL", symbol)
        and instant(r["at"]) <= instant(at)
        and r["part"] == part
        and _applies(book, r, at)
        and r["initialization"] == getattr(book, "initializing", False)
    ]


def withdrawn_since(book, symbol, start, at, *, source=None):
    """An interruption after publication retires that value, even on a clock tie."""
    issued, through = instant(start), instant(at)
    for key, issue, _ in book.rows("incident", at):
        when = instant(issue["at"])
        if (
            issue["scope"] not in ("ALL", symbol)
            or issue["initialization"]
            or not issued <= when <= through
        ):
            continue
        if when == issued and source:
            order = book.conn.execute(
                "SELECT i.seq > f.seq FROM messages i, messages f "
                "WHERE i.topic='incident' AND i.id=? AND f.topic=? AND f.id=?",
                (key, *source),
            ).fetchone()
            if order and not order[0]:
                continue
        return True
    return False


def _hard(reasons):
    research_alerts = {
        "T18_DAILY_MISSING",
        "T17_zero_return",
        "T17_zero_prediction",
        "T17_market_beta",
        "T17_previous_volatility",
        "T17_ofi_only",
    }
    return not reasons or not set(reasons) <= research_alerts


def _issues(book, at, symbol):
    active, closed, used = {}, {}, set()
    for key, issue, _ in book.rows("incident", at, labeled=False, descending=True):
        if (
            not issue["initialization"]
            and issue["scope"] in ("ALL", symbol)
            and instant(issue["at"]) <= instant(at)
        ):
            if _applies(book, issue, at):
                active[key] = dict(issue, ref=key, requires_mu=_hard(issue["reasons"]))
    for key, issue, result in book.rows("incident", at, labeled=True, descending=True):
        used.update(result[k] for k in ("review_ref", "health_ref", "mu_approval_ref") if result.get(k))
        if (
            not issue["initialization"]
            and issue["scope"] in ("ALL", symbol)
            and instant(issue["at"]) <= instant(at)
        ):
            closed[key] = dict(issue, ref=key, clearance=result)
    if active:
        for _, item, _ in book.rows("recovery_change", at):
            used.update(item.get("reused", []))
    return active, closed, used


def status(book, feed, at, symbol):
    from .review_io import pending_responses

    active, closed, used = _issues(book, at, symbol)
    responses = pending_responses(book, feed, at, active, used, symbol)
    opened = [
        dict(v, progress=responses.get(k, ({"stage": "HEALTH"}, None))[0]) for k, v in active.items()
    ]
    return opened, sorted(closed.values(), key=lambda x: instant(x["clearance"]["at"]), reverse=True)[:8]


def recover(book, feed, at, symbol):
    """Consume new independent reviews at first sight. Never re-issue or unlock an old slot."""
    from .review_io import pending_responses

    if book.mode not in ("local", "fixture") or getattr(book, "initializing", False):
        return []
    active, _, used = _issues(book, at, symbol)
    changes = {}
    responses = pending_responses(book, feed, at, active, used, symbol, changes=changes)
    pending = [
        (key, state, pin)
        for key, (state, pin) in responses.items()
        if pin
        and (state["stage"] == "READY" or not book.read("attestation", pin["receipt"]))
        and not book.conn.execute(
            "SELECT 1 FROM labels WHERE topic='incident' AND id=?", (key,)
        ).fetchone()
    ]
    if not pending and not changes:
        return []
    closed = []

    def consume():
        for key, notice in changes.items():
            book.send("recovery_change", key, notice)
        for key, state, pin in pending:
            if not book.read("attestation", pin["receipt"]):
                book.send("attestation", pin["receipt"], pin)
            if state["stage"] == "READY":
                book.label("incident", key, dict(state, at=at, production=False))
                closed.append(key)

    if book.job:
        consume()
    else:
        identity = digest(
            canonical(
                [
                    sorted(changes),
                    [[key, pin["receipt"], state.get("approval")] for key, state, pin in pending],
                ]
            )
        )
        job = "recovery/" + identity
        if not book.has(job):
            book.once(job, at, consume)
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
        if session := _coverage_session(book, at, part, new):
            data["archive_session"] = session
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
