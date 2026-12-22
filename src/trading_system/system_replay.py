"""HIST-05. Replay the retained evidence via HIST-03's pre-outcome and close hooks.

This adapter is for a specifically audited gap case. It must stop on
subsequent approved feeds, events or membership, never pretend they are absent.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, timedelta

from . import (closed_training, hierarchical, kernel, observations, replay_clock,
               replay_controls, replay_news, replay_session, segment_research)
from .core import ET, canonical, check, decode, digest, instant
from .shadow_exchange import private_read


def weekly(days, bars, groups, market, sectors, times, calendar_clock):
    """Bounded price-only computations. Segment fit pools before individual shrinkage."""
    if len(days) < 22:
        return None
    frame = {s: {d: data[d] for d in days} for s, data in bars.items()}
    closes = {s: {d: v["close"] for d, v in data.items()} for s, data in frame.items()}
    segments = segment_research.fit_window(frame, groups, market, sectors, days,
                                           calendar_available_at=calendar_clock)
    model = closed_training._model(closes, groups, market, sectors, days, times, times[days[-1]])
    return dict(through=days[-1], raw_daily=model, raw_segments=segments, formal=False)


def observed(days, bars, groups, scales):
    """Descriptive raw OHLCV, as dated. Separate from the model and unavailable in live mode."""
    if not days:
        return None
    result = {}
    for s in groups:
        vals = [bars[s][d] for d in days]
        last = vals[-1]
        sigma = scales[s]["sigma_bps"]/10000 if scales else None
        result[s] = dict(
            range_position=observations.range_position(last["close"], last["low"], last["high"]),
            volume_ratio=observations.volume_ratio(last["volume"], [v["volume"] for v in vals[:-1]]),
            ma_distance=observations.ma_distance([v["close"] for v in vals[-20:]], sigma),
            intraday_bps=observations.log_bps(last["open"], last["close"]))
    return dict(through=days[-1], data=result, input_to_model=False, basis="RETROSPECTIVE_RAW")


def cold_status(approved):
    check(not approved, "LABEL_REPLAY_REQUIRED")
    try:
        kernel.lookup({}, None, validated=False, beats_unit=False)
    except ValueError as exc:
        if str(exc) != "UNVERIFIED_GATE":
            raise
        g = str(exc)
    else:
        raise ValueError("UNVERIFIED_GATE_ACCEPTED")
    return dict(h="NO_REVIEWED_LABELS", daily_labels=0, mature_sessions=0, fitted_groups=0,
                multiplier=hierarchical.response_scale(0), g=g, factor_pairs=0, promotions=[],
                eliminations=[], learning="NO_PART1_RECEIPT", minute_training="NO_ALIGNED_MINUTES")


def month_report(rows, scores):
    check(rows and len({r["day"][:7] for r in rows}) == 1 and
          [r["day"] for r in rows] == sorted({r["day"] for r in rows}), "MONTH_ORDER")
    phases = {phase: replay_controls.aggregate([scores[r["day"]] for r in rows
              if r["phase"] == phase and r["day"] in scores]) for phase in ("development", "frozen")}
    reasons = Counter(k for r in rows for k in r["gaps"])
    return dict(month=rows[0]["day"][:7], start=rows[0]["day"], end=rows[-1]["day"],
                days=len(rows), phases=dict(Counter(r["phase"] for r in rows)),
                checks=sum(r["checkpoints"] for r in rows),
                direction_cycles=sum(r["cycles"] for r in rows), scheduled_weeks=sum(r["week"] for r in rows),
                refits=sum(r["refit"] for r in rows), weekly_fits=sum(r["weekly_fit"] for r in rows),
                calibrated=sum(r["calibrated"] for r in rows), alerts=sum(r["alert"] for r in rows),
                scores=phases, slots=sum(r["expected"] for r in rows), issued=sum(r["issued"] for r in rows),
                gaps=dict(reasons), details=rows, point_in_time=False, formal=False, day_credit=0)


def _window(item, point, news):
    now = point["cutoff_at"]
    first = item["prior_days"][0] if item["prior_days"] else now[:10]
    batch = news.window(replay_clock.et(first, "07:00"), now)
    check(not batch["approved_events"], "REQUIRES_EVENT_REPLAY")
    prior = None
    if point["version"] in ("v1", "v2"):
        prior = dict(status="BLOCKED", reasons=["NO_REVIEWED_DELIVERY", "NO_FORMAL_UNIVERSE",
                     "NO_TARGET_PREMARKET", "NO_SIGNED_SEGMENT_BENCHMARKS"],
                     mu_on=None, mu_id=None, events=None, issued=False)
    return dict(version=point["version"], cutoff=now, complete_window=item["complete_window"],
                agent3=batch, prior=prior)


def _timeline(item, news, read, selection, previous):
    actions = []
    for stamp in item["agent12"]:
        actions.append(dict(type="cycle", at=stamp, data=news.cycle(stamp)))
    end = item["checkpoints"][-1]["cutoff_at"]
    changes = news.actual_research(previous, end, read=read, selection=selection)
    for change in changes:
        actions.append(dict(type="research", at=change["at"], data=change))
    for point in item["checkpoints"]:
        actions.append(dict(type="intake", at=point["cutoff_at"], data=_window(item, point, news)))
    actions.sort(key=lambda r: instant(r["at"]))
    check(all(instant(previous) < instant(x["at"]) < instant(item["session"]["open_at"])
              for x in actions), "BEFORE_OPEN")
    return actions


def _gaps(phase, cut, measured, summary):
    issues = ["NO_TIME_VALID_UNIVERSE", "NO_REVIEWED_EVENTS", "NO_PREMARKET_PANEL",
              "NO_TARGET_MINUTES", "NO_ALIGNED_MARKET_SECTOR", "NO_COSTS_OR_OFI",
              "NO_REVIEWED_PRIOR", "NO_ELIGIBLE_LEARNING_PACKET"]
    if not cut["unique"]:
        issues.append("NO_OBSERVATIONS")
    if not cut["evidence"]:
        issues.append("NO_QUALIFIED_BODY_IN_WINDOW")
    if not measured:
        issues.append("NO_SIGMA_RANK")
    if phase == "missing":
        issues.append("STALE_CLOSE")
    if not summary or not summary["sides"]["model"]["interval_count"]:
        issues.append("NO_CALIBRATED_BAND")
    return issues


def run(*, plan, items, calendar, daily, daily_root, evidence, read, selection, score_args,
        sessions, bars, groups, market, sectors, settings, context, output, weeks,
        controls, monthly, verify=False, on_month=None):
    """The receipts and source arguments have independent pins. No feedback to the source runs."""
    origin = digest(canonical(plan))
    check(plan["version"] == "HIST-05" and plan["no_backdating"] is True
          and plan["select"] is plan["orders"] is plan["eligibility"] is False
          and plan["day_credit"] == 0 and plan["shadow_minimum"] == 10
          and plan["stopping"] == "NO_PROMOTION"
          and plan["news_clock"] == "23:59" and plan["morning"] == "08:30"
          and plan["news_open"] == "07:00" and plan["news_sessions"] == 3
          and plan["slot_minutes"] == 2 and plan["horizon_minutes"] == 6
          and plan["direction_cycle_days"] == 21, "SYSTEM_PROTOCOL")
    check(digest(canonical(daily)) == plan["daily_pin"]
          and daily["state_sha256"] == plan["state_pin"]
          and daily["day_credit"] == 0 and not daily["released"]
          and settings == {k: plan["settings"][k] for k in settings}, "SYSTEM_PIN")
    ds = [r["session_date"] for r in sessions]
    full = ds + [plan["end"]]
    check(full == [d["day"] for d in daily["days"]]
          == [r["session"]["session_date"] for r in items]
          and len(full) == len(set(full)) and full == sorted(full)
          and items == replay_clock.schedule(plan["start"], plan["end"],
              as_of=plan["locked_at"], calendar_available_at=sessions[0]["available_at"],
              cycle_anchor=plan["direction_anchor"])
          and calendar["calendar"] == digest(canonical(dict(plan_sha256=origin, sessions=items)))
          and all(item["session"] == s for item, s in zip(items, sessions))
          and set(calendar["days"]) == set(full), "REPLAY_DATES")
    by_day = {r["day"]: r for r in daily["days"]}
    check(plan["embargo"] == daily["embargo_days"][0] == ds[-61] and
          plan["first_frozen"] == ds[-60] and plan["final_fit"] == ds[-62]
          and plan["last_frozen"] == ds[-1] and by_day[full[-1]]["phase"] == "missing",
          "SYSTEM_LOCK")
    check(len({p.resolve() for p in (daily_root, output, weeks, controls, monthly)}) == 5,
          "REPLAY_OVERLAP")
    save, finish = replay_session._pinned(output, verify)
    save_week, finish_week = replay_session._pinned(weeks, verify)
    save_month, finish_month = replay_session._pinned(monthly, verify)
    seal_control, finish_control = replay_session._pinned(controls, True)
    compare = replay_controls.Controls(groups, plan["settings"])
    times = {r["session_date"]: r["close_at"] for r in sessions}
    rows, redacted, months, scores = [], [], {}, {}
    head, week, locked = origin, None, None
    last = replay_clock.et(plan["direction_anchor"], "00:00")
    pending = None

    def open_day(forecast, pin):
        nonlocal pending, week
        n = len(rows)
        day, phase = forecast["day"], forecast["phase"]
        check(pending is None and day == full[n] and phase == by_day[day]["phase"], "OPEN_ORDER")
        item = items[n]
        actions = _timeline(item, evidence, read, selection, last)
        intakes = [x["data"] for x in actions if x["type"] == "intake"]
        base = next((x for x in intakes if x["version"] == "v1"), intakes[0])
        history = ds[max(n-22, 0):n]
        changed = False
        if item["week_end"]:
            before_lock = phase in ("warmup", "development")
            estimate = weekly(history, bars, groups, market, sectors, times, sessions[0]["available_at"]
                              ) if before_lock else None
            changed = estimate is not None
            status = "ESTIMATED" if changed else "WARMUP" if before_lock else "LOCKED"
            if changed:
                week = digest(canonical(estimate))
            save_week(day+".week.json", dict(day=day, after=intakes[0]["cutoff"], at=base["cutoff"],
                      status=status, reference=week, model=estimate, used_for_selection=False))
        model = forecast["model"]
        market_window = {}
        if model:
            start, through = model["daily"]["start"], forecast["through"]
            check(through <= ds[n-2] and through <= plan["final_fit"], "SYSTEM_FUTURE")
            market_window = {d: bars[market][d]["close"] for d in ds[:n-1] if start <= d <= through}
        issued = compare.seal(forecast, market_window)
        beta_ref = None
        if issued:
            beta_ref = seal_control(day+".forecast.json",
                                    dict(day=day, plan_pin=origin, control=issued, forecast_pin=pin))
        description = observed(history[-21:], bars, groups, model["daily"]["estimates"] if model else None)
        # Keep the research-only descriptor apart from any learnable features.
        before = dict(day=day, phase=phase, parent=head, scheduled=actions,
                      weekly=week, base=pin, control=beta_ref, price_only=description,
                      point_in_time=False, formal=False, version=forecast["version"], day_credit=0)
        fp = save(day+".open.json", before)
        trace = replay_clock.slot_checks(item["session"], as_of=plan["locked_at"],
                                         health_by_end={}, instrument="unbound_research_universe")
        receipt = calendar["days"][day]
        check(digest(canonical(trace)) == receipt["pin"] and trace["expected"] == receipt["count"]
              and trace["issued"] == trace["scored"] == 0, "SLOT_RECEIPT")
        slot_ref = save(day+".intraday.json", dict(day=day, parent=fp, slots=receipt,
                         withheld=trace["withheld"], genuine=False, day_credit=0))
        pending = (day, forecast, issued, beta_ref, fp, slot_ref, actions, base, changed)

    def close_day(review, pin):
        nonlocal pending, locked, last, head
        day, forecast, issued, beta_ref, fp, slot_ref, actions, base, changed = pending
        check(day == review["day"] and day == full[len(rows)], "CLOSE_ORDER")
        item, phase = items[len(rows)], review["phase"]
        last = item["session"]["close_at"]
        control_review = None
        if phase != "missing":
            result = compare.close(forecast, review, issued)
            if result["scores"]:
                control_review = seal_control(day+".review.json", dict(day=day, plan_pin=origin,
                                              matched=result, control_pin=beta_ref, review_pin=pin))
                scores[day] = result["scores"]
            if phase in ("embargo", "frozen"):
                current = (result["state_sha256"], week)
                if locked is None:
                    locked = current
                check(current == locked and not review["updated"] and not result["updated"],
                      "MODEL_CHANGED_DURING_LOCK")
            summary = result["summary"]
        else:
            check(not review["scored"] and not review["updated"] and not issued, "MISSING_CLOSE")
            summary = None
        sources = base["agent3"]
        state = cold_status(sources["approved_events"])
        preview = replay_news.preview(**score_args, cutoff=last)
        receipt = calendar["days"][day]
        metrics = summary["sides"]["model"] if summary else None
        diag = review.get("diagnostic") or {}
        row = dict(day=day, phase=phase, version=forecast["version"], updated=review["updated"],
                   refit=bool(review["updated"]), weekly_fit=changed,
                   calibrated=bool(metrics and metrics["interval_count"] and phase == "development"),
                   alert=bool(diag.get("alert")), close=pin, prior=fp, intraday=slot_ref,
                   week=item["week_end"], cycles=len(item["agent12"]), checkpoints=len(item["checkpoints"]),
                   changes=sum(x["type"] == "research" for x in actions), preview=preview,
                   titles=sources["titles"], core_titles=sources["core_titles"],
                   observed=sources["observations"], unique=sources["unique"],
                   duplicates=sources["duplicates"], source_evidence=len(sources["evidence"]),
                   usable_research=len(sources["skill2"]), uncertain=sources["no_publication_clock"],
                   incomplete_window=not item["complete_window"], approved_events=0,
                   session_type=item["session"]["session_type"], expected=receipt["count"],
                   issued=0, minute_scores=None, high=review["high"], daily=summary,
                   gaps=_gaps(phase, sources, review["high"] is not None, summary),
                   score_pin=control_review, controls=state, release=False, day_credit=0)
        head = save(day+".close.json", row)
        rows.append(row)
        redacted.append(dict(day=day, pin=head))
        pending = None
        if len(rows) == len(full) or full[len(rows)][:7] != day[:7]:
            selected = [r for r in rows if r["day"][:7] == day[:7]]
            report = month_report(selected, scores)
            report["last_close"] = head
            months[day[:7]] = save_month(day[:7]+".json", report)
            if on_month:
                on_month(report, months[day[:7]])

    def hook(name, obj):
        raw = canonical(obj)
        pin = digest(raw)
        private_read(daily_root/name, pin)
        if name == "training-state.json":
            check(pin == plan["state_pin"] and obj["through"] == plan["final_fit"], "REFIT_PIN")
        elif name.endswith(".forecast.json"):
            check(by_day[obj["day"]]["forecast_sha256"] == pin, "HISTORICAL_FORECAST")
            open_day(obj, pin)
        else:
            check(name.endswith(".review.json") and by_day[obj["day"]]["review_sha256"] == pin,
                  "HISTORICAL_CLOSE")
            close_day(obj, pin)
        return pin

    source = digest(private_read(daily_root/"protocol.json"))
    walk = replay_session._roll(sessions, bars, groups, market, sectors, settings, context, hook, source)
    check(walk["days"] == daily["days"][:-1] and walk["state_sha256"] == daily["state_sha256"],
          "TRAINING_RECONSTRUCTION")
    gap = by_day[plan["end"]]
    open_day(dict(day=gap["day"], phase="missing", model=None, version=None), None)
    missing = decode(private_read(daily_root/(gap["day"]+".review.json"), gap["review_sha256"]))
    check(missing["parent"] == walk["head"], "GAP_LINK")
    close_day(missing, gap["review_sha256"])
    check(not pending and len(rows) == len(full) and sum(r["expected"] for r in rows)
          == calendar["expected"], "DAYS_NOT_EXHAUSTED")
    summary = dict(
        protocol=origin, clock=digest(canonical(calendar)), days=redacted, months=months, head=head,
        development=replay_controls.aggregate([scores[d] for d in scores if d < plan["embargo"]]),
        frozen=replay_controls.aggregate([scores[d] for d in scores if d >= plan["first_frozen"]]),
        scheduled=len(rows), refits=walk["updates"], slots=calendar["expected"],
        weekly_fits=sum(r["weekly_fit"] for r in rows), cycles=sum(r["cycles"] for r in rows),
        news_days=sum(r["unique"] > 0 for r in rows), evidence_days=sum(r["source_evidence"] > 0 for r in rows),
        checkpoint_count=sum(r["checkpoints"] for r in rows), alerts=sum(r["alert"] for r in rows),
        issued=0, paired_minute_days=0, eligible=False, day_credit=0, orders=False)
    save("summary.json", summary)
    for end in (finish, finish_week, finish_month, finish_control):
        end()
    return summary
