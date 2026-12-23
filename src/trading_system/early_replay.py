"""Chronological stress replay of the existing depth, price and schedule research paths."""
from __future__ import annotations

from collections import Counter, deque
from copy import deepcopy
from fractions import Fraction

from . import depth_archive, depth_pair as pair, depth_replay, early_archive, learning
from . import replay_candidate, replay_controls, replay_news, replay_session, scale_replay
from . import scheduled_risk as risk, slot_scale as scale, system_replay
from .core import canonical, check, decode, digest
from .shadow_exchange import private_read


def _idea():
    """Use the pre-existing contrast. Do not issue a Learning message on a missing prior."""
    levels = dict(status="DEFINED", loose="买量 > 0.9 × 卖量",
                  central="买量 > 1.0 × 卖量", strict="买量 > 1.1 × 卖量")
    learning._thresholds("new_factors", levels, False)
    return learning._rule_key(dict(formula=depth_archive.FORMULA, thresholds=levels))


def _windows(items, i, news):
    previous = items[i-1]["session"]["close_at"] if i else "2022-12-30T16:00:00-05:00"
    actions = system_replay._timeline(items[i], news, None, None, previous)
    for event in actions:
        data = event["data"]
        if event["type"] == "intake":
            check(not data["agent3"]["observations"] and not (data["prior"] or {}).get("issued"),
                  "EARLY_NEW_EVENT")
        else:
            check(event["type"] == "cycle" and not data["formal_scores"]
                  and not data["intake"]["skill2"], "EARLY_NEW_MEMBERS")
    return actions


def _freeze(row, source, fitted, settings, rule, flags, errors, past, streams, active, meeting):
    model = fitted["models"] if fitted else None
    sigma = model["without"]["sigma_bps"] if fitted else None
    fit = scale.scale_fit(past, rule, sigma)
    if row["session_type"] != "regular":
        fit.update(active=False, scales=None, reason="EXCLUDED_SHORT_DAY")
    records = depth_replay._predict(row, source, tuple(flags), rule, fitted, errors, settings)
    issued = scale.freeze(row, records, model, fit, streams, settings)
    planned = risk.freeze(row, issued, meeting, active, settings)
    return fit, records, issued, planned


def _settle(day, source, records, issued, planned, meeting):
    batch, extra, paired, base, missing = pair.close(day, source["mid"], records, clean=source["complete"])
    results = dict(day=day, scores=paired, base=base, missing=missing, clean=source["complete"])
    marks, feedback = scale.close(issued, results)
    grades, special = risk.close(planned, marks, meeting, source["complete"])
    check(len(issued)==len(marks)+len(missing) and len(grades)<=len(planned)
          and len(planned)-len(grades)<=len(missing) and len(marks)==len(paired)+len(base),
          "EARLY_RESULTS")
    check(source["complete"] or not (special or feedback["feedback"] or batch), "EARLY_FEEDBACK")
    return batch, extra, results, marks, feedback, grades, special


def _total(rows):
    scale_replay._validate_totals(rows)
    return dict(scale=scale.summary(rows), risk={k:risk.aggregate(rows,k) for k in risk.GROUPS},
                tests=risk.inference(rows), refits=sum(d["refit"] for d in rows),
                versions=len({d["model"] for d in rows if d["model"]}),
                news_checks=sum(d["news_checks"] for d in rows), cycles=sum(d["cycles"] for d in rows),
                paired=sum(d["paired"] for d in rows), alerts=sum(d["alert"] for d in rows),
                risk_feedback=sum(d["risk_feedback"] for d in rows), risk_applied=sum(d["risk_applied"] for d in rows),
                missing=dict(Counter(d["source_gap"] for d in rows if d["source_gap"])),
                approved_events=0, releases=0, eliminations=0, day_credit=0)


def run(*, output, verify=False, on_month=None, **inputs):
    for key in ("earlier", "original", "protocol", "index", "original_index"):
        path = inputs[key]
        check(output != path and output not in path.parents and path not in output.parents, "EARLY_OUTPUT")
    plan, sessions, read = early_archive.prepare(**inputs)
    settings, rule, dates = plan["settings"], plan["rule"], plan["calendar"]["all"]
    items, news = list(early_archive.timeline(sessions)), replay_news.Index((),(),())
    save, finish = replay_session._pinned(output, verify)
    key = _idea()
    origin = head = save("bindings.json", dict(schema="HIST-12", plan=inputs["pin"], index=inputs["index_pin"],
                        idea=key, clock=digest(canonical(items)), orders=False, day_credit=0))
    flags, past = deque(maxlen=rule["sessions"]), deque(maxlen=20)
    errors, streams, active = pair.new_errors(), {k:{} for k in scale.BANDS}, {k:{} for k in risk.SIDES}
    batches, features, delayed, pending, queued = {}, {}, {}, {}, {}
    comparisons, months, rows, current = {}, {}, [], []
    selected, fitted, checkpoint = (), None, None

    for i, session in enumerate(sessions):
        day = dates[i]
        meeting = day in plan["events"]
        actions = _windows(items, i, news)
        intake = save(day+".intake.json", dict(day=day, previous=head, actions=actions,
                      planned=meeting, agent3="NO_TIME_VALID_COMPANY_NEWS", h="NO_REVIEWED_LABELS",
                      g="NO_SIGNED_PRIOR", target_minutes="NO_ALIGNED_STOCK_AND_SECTOR", day_credit=0))
        if i >= 2:
            check(sorted(delayed)==dates[i-2:i], "EARLY_PAIR_DELAY")
            pair.settle(errors, delayed.pop(dates[i-2]), settings)
        scale_replay._roll(sessions, i, pending, past, streams, settings)
        applied = risk.roll(i, sessions, queued, active, settings)
        fitted, selected, changed = depth_replay._advance(i, dates, sessions, batches, features, fitted, selected)
        if changed:
            checkpoint = save(day+".fit.json", fitted)
        elif fitted is None:
            checkpoint = None
        version = fitted["version"] if fitted else None
        cap = dates[i-2] if i>=2 else None
        check(fitted is None or (cap and fitted["through"]<=cap), "EARLY_FUTURE")
        source = read(day)
        fit, records, issued, planned = _freeze(session, source, fitted, settings, rule, flags, errors,
                                                past, streams, active, meeting)
        scale_id = digest(canonical(dict(fit=fit, model=version))) if fit["active"] else None
        previous = head
        # No completion status, end-of-day checks or labels are in the sealed forecasts.
        forecast = save(day+".forecast.json", dict(day=day, previous=head, intake=intake, model=version,
                        model_pin=checkpoint, through=cap, scale_version=scale_id, fit=fit,
                        calibration=[replay_controls.state_pin(x) for x in (errors,streams,active)],
                        records=records, issued=issued, risk=planned, meeting=meeting, research_only=True))
        batch, extra, results, marks, feedback, grades, special = _settle(
            day, source, records, issued, planned, meeting)
        batches[day], features[day] = batch, extra
        paired = results["scores"]
        delayed[day] = paired if source["complete"] else {}
        pending[day], queued[day] = feedback, special
        if session["session_type"] == "regular":
            flags.append(source["flags"])
        if paired:
            comparisons[day] = pair.comparison(pair.metrics([paired]))
        review = replay_candidate.nightly(comparisons, depth_archive.NAME, key, head)
        closed = save(day+".results.json", dict(results, forecast=forecast, source=source["source_pin"],
                      gap=source["reason"], training_rows=len(batch), training_digest=digest(canonical(batch)),
                      marks_digest=digest(canonical(marks)), feedback=feedback, scheduled_feedback=special))
        entry = dict(day=day, previous=previous, intake=intake, results=closed,
                     forecast=forecast, source=source["source_pin"], model=version, version=version,
                     model_pin=checkpoint, through=cap, model_through=fitted["through"] if fitted else None,
                     refit=changed, train_days=len(selected), scale_version=scale_id, active=fit["active"],
                     reason=fit["reason"], source_gap=source["reason"], clean=source["complete"],
                     daily=scale.daily(marks), issued=len(issued), routes=dict(Counter(r["route"] for r in issued)),
                     missing=len(results["missing"]), paired=len(paired), updates=len(feedback["feedback"]),
                     cycles=len(items[i]["agent12"]), news_checks=len(items[i]["checkpoints"]),
                     role="warmup" if day.startswith("2023-") else "stress", meeting=meeting, grades=grades,
                     risk_issued=len(planned), risk_feedback=len(special), risk_applied=applied,
                     alert=bool(paired and review["diagnostic"]["shadow_alert"]), eligible=False, day_credit=0)
        head = save(day+".review.json", dict(summary=entry, nightly=review))
        full = dict(entry, receipt=head)
        rows.append(full)
        current.append(full)
        if i+1 == len(dates) or day[:7] != dates[i+1][:7]:
            m = day[:7]
            total = _total(current)
            months[m] = save(m+".month.json", dict(month=m, rows=current, head=head, **total))
            if on_month:
                on_month(m, deepcopy(total))
            current = []

    check(len(months)==24 and len(rows)==502 and fitted and len(queued)==len(pending)==2
          and sorted(queued)==sorted(pending)==sorted(delayed)==dates[-2:], "EARLY_END")
    state = save("final.json", dict(as_of=dates[-1], cutoff=dates[-3], head=head, previous_plan=inputs["pin"],
                 depth=depth_replay._state(fitted,errors,flags,delayed), scale=pair.serial(streams),
                 risk=pair.serial(active), history=list(past), pending=pending, risk_pending=queued,
                 requires_verified_history=True, orders=False, eligible=False, day_credit=0))
    check(sum(x["risk_feedback"]-x["risk_applied"] for x in rows)==sum(map(len,queued.values())),
          "EARLY_PENDING")
    result = dict(schema="HIST-12", protocol=inputs["pin"], origin=origin, head=head, state=state,
                  months=months, warmup=_total(rows[:250]), stress=_total(rows[250:]),
                  nightly_reviews=len(rows), paired_reviews=len(comparisons), terminal=review,
                  point_in_time=False, independent_test=False, orders=False, day_credit=0,
                  promotions=0, live_days=0, eligible=False, production_changed=False)
    save("summary.json", result)
    finish()
    return decode(canonical(result))


def restore(*, summary_pin, **inputs):
    """Verify all raw inputs and recompute before decoding the isolated state."""
    root = inputs["output"]
    expected = private_read(root/"summary.json", summary_pin)
    result = run(verify=True, **inputs)
    check(canonical(result)==expected, "EARLY_RESTORE")
    state = decode(private_read(root/"final.json", result["state"]))
    for bank in (state["scale"], state["risk"], state["depth"]["calibration"]):
        for streams in bank.values():
            for record in streams.values():
                record["rates"] = {int(k):Fraction(v) for k,v in record["rates"].items()}
                record["clipped"] = {int(k):v for k,v in record["clipped"].items()}
    return state
