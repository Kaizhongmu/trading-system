"""One prospective research comparison. No fitting, storage or production routing.

Replace only the weak five-session intraday reversal. Use the last closed
close-to-close residual instead. A fresh, aligned, direct earnings/guidance
assessment can damp the reversal, especially in elevated volatility. This is
a hypothesis, not an estimated event return. Do not add an event amplitude.
"""
from __future__ import annotations

from math import exp, fsum

from ..core import check, instant
from ..observations import log_bps
from . import daily, day_slot
from .daily_curves import exposure
from .daily_data import history, pin, sessions, versioned

VERSION = "day-residual/1"


def _event(card, research, residual, rule):
    # Match only actual impacts selected by Agent 3 and the prior. Reprints
    # and extra child IDs cannot amplify a document by adding more votes.
    impacts = card["events"]["impacts"]
    if not impacts:
        complete = "selection_ref" in research and research["review"]["status"] == "ready"
        return ("no_directional_event" if complete else "missing_or_partial"), None
    check("selection_ref" in research, "UNBOUND_EVENT_REVIEW")
    reviewed = instant(research["review"]["reviewed_at"])
    events = {pin(e): e for e in research["events"] if instant(e["available_at"]) <= reviewed}
    candidates = []
    for row in impacts:
        event = events.get(row["version"])
        check(
            event
            and event["version"] == pin({k: v for k, v in event.items() if k != "version"})
            and instant(event["first_published_at"])
            <= instant(event["first_known_at"])
            <= instant(event["available_at"])
            <= reviewed,
            "EVENT_CLOCK_OR_VERSION",
        )
        # First assessed edition is a novelty proxy, not a semantic news score.
        # Revisions remain in the original card, never restarting this gate.
        strength = exposure(event)
        if (
            event["type"] in ("earnings", "guidance")
            and event["relation"] == "direct"
            and event["revision"] == 1
            and not event["prior_revision_ref"]
            and strength * residual > 0
            and row["k"] < rule["fallback_sessions"]
        ):
            candidates.append(
                dict(
                    version=row["version"],
                    kind=event["type"],
                    age=row["k"],
                    first_edition=True,
                    weight=abs(strength) * 2 ** (-row["k"] / rule["half_life"]),
                )
            )
    if not candidates:
        return "no_matching_event", None
    return "matched", max(candidates, key=lambda v: (v["weight"], v["version"]))


def _compare(settings, panel, calendar, baseline, research, card):
    names = [settings[k] for k in ("symbol", "market", "sector")]
    cal = sessions(calendar, card["target"], card["at"])
    data, lag = history(panel, names, cal, card["at"], card["day_slot"]["days"])
    check(not lag and pin(data) == card["panel_version"], "DAILY_PANEL_MISMATCH")
    previous, last = list(data.values())[-2:]
    stock, market, sector = [log_bps(previous[s]["close"], last[s]["close"]) for s in names]
    bm, bs = card["beta_market"], card["beta_sector"]
    residual = stock - bm * market - bs * sector
    status, event = _event(card, research, residual, baseline["config"]["R01"])
    # Compare HAR with the frozen intraday scale before volume overlays.
    ratio = card["har"]["sigma_bps"] / baseline["parameters"]["sigma_id_bps"]["estimate"]
    damping = 1 / (1 + event["weight"] * ratio) if event else 1.0
    weak = card["weak"]
    cap = weak["cap_bps"]
    raw = max(-cap, min(cap, -weak["gain"] * residual))
    components = dict(weak["components"], reversal=raw * damping)
    bounded = max(-cap, min(cap, fsum(components.values())))
    terms = dict(id=bounded + weak.get("candle_bps", 0.0))
    result = daily.estimate(
        baseline,
        card["market_forecast"],
        card["sector_forecast"],
        card["events"],
        terms,
    )
    mu = result["mu_on_bps"] + result["mu_id_bps"]
    detail = day_slot.complete(card["day_slot"], mu, card["sigma_on"], card["sigma_day"])
    return dict(
        status="research",
        panel_version=card["panel_version"],
        through=card["window_end"],
        baseline_version=baseline["version"],
        beta_method=baseline["cohort"]["method"],
        beta_market=bm,
        beta_sector=bs,
        residual_bps=residual,
        event_status=status,
        event=event,
        volatility_ratio=ratio,
        damping=damping,
        raw_reversal_bps=raw,
        prior_reversal_bps=weak["components"]["reversal"],
        reversal_bps=components["reversal"],
        candle_contribution_bps=detail["contribution_bps"],
        delta_bps=mu - card["mu_close"],
        mu_close=mu,
        p_up=detail["p_up"],
        sigma_close=detail["sigma_close"],
        implied_close=card["previous_close"] * exp(mu / 10000),
    )


def predict(*, settings, at, target, calendar, panel, research, baseline, errors, card=None):
    """Use the same as-of inputs as daily.prior in an eligible isolated checkpoint.

    The caller enforces runtime holds. Optional card must be the exact original.
    There is intentionally no target-label or deployment argument.
    """
    row = dict(
        candidate=VERSION,
        at=at,
        target=target,
        symbol=settings["symbol"],
        gaps=[],
        status="blocked",
        card_version=None,
        event_status="unavailable",
        mu_close=None,
        p_up=None,
        sigma_close=None,
        implied_close=None,
    )
    try:
        original = daily.prior(
            settings=settings,
            at=at,
            target=target,
            calendar=calendar,
            panel=panel,
            research=research,
            baseline=baseline,
            errors=errors,
        )
        check(card is None or pin(card) == pin(original), "PRIOR_MISMATCH")
        row.update(card_version=original["version"], gaps=list(original["gaps"]))
        check(original["status"] == "research", "PRIOR_BLOCKED")
        review = research.get("review", {})
        check(
            review.get("status") in ("ready", "degraded")
            and review.get("allow_prior") is True
            and instant(review.get("reviewed_at", at)) <= instant(at),
            "AGENT3_REVIEW_REQUIRED",
        )
        check(not original["lag"], "LAGGED_DAILY")
        check(not any(g.startswith("T16_") for g in row["gaps"]), "HOLD_PART1")
        streams = errors.values() if isinstance(errors, dict) else (errors,)
        check(all(type(r) is dict for stream in streams for r in stream), "UNDATED_ERROR")
        row.update(_compare(settings, panel, calendar, baseline, research, original))
    except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
        row["gaps"].append(str(exc) if isinstance(exc, ValueError) else "INVALID_RESIDUAL_INPUT")
    return versioned(row)


def comparison(engine, row, panel):
    """Use the activated checkpoint only. Never load a newer review or label."""
    book, cp = engine.b, row.get("checkpoint")
    if (
        book.mode not in ("fixture", "replay")
        or engine.price_study
        or not row["issued"]
        or not cp
        or not cp["eligible"]
        or cp["holds"]
        or not cp["baseline"]
    ):
        return None
    card = row["card"]
    baseline = book.read("baseline", cp["baseline"])
    research = book.read("research", cp["research"])
    if (
        cp["card"] != pin(card)
        or cp["baseline"] != pin(baseline)
        or cp["research"] != pin(research)
        or cp["settings"] != row["settings"]
        or cp["target"] != row["day"]
        or cp["at"] != card["at"]
        or instant(cp["at"]) > instant(row["at"])
    ):
        return None
    return predict(
        settings=cp["settings"],
        at=cp["at"],
        target=cp["target"],
        calendar=engine.calendar,
        panel=panel,
        research=research,
        baseline=baseline,
        errors=engine._errors(cp["settings"], cp["at"]),
        card=card,
    )


def recorded(row):
    """Accept only the sealed, same-issue number. Old issues stay unchanged."""
    trial = row.get("residual_comparison")
    if trial and trial.get("status") == "research":
        card = row["card"]
        if (
            row["issued"]
            and trial.get("candidate") == VERSION
            and trial.get("version") == pin({k: v for k, v in trial.items() if k != "version"})
            and trial.get("card_version") == card["version"]
            and trial.get("panel_version") == card["panel_version"]
            and trial.get("at") == card["at"]
            and trial.get("target") == card["target"] == row["day"]
            and trial.get("symbol") == card["symbol"] == row["symbol"]
            and trial.get("published") is False
            and trial.get("sigma_close") == card["day_slot"]["sigma_close"]
        ):
            return trial
    return None
