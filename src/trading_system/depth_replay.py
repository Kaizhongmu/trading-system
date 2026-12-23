"""HIST-07. Sequential research replay. Daily errors and fits are both delayed to T+2."""
from __future__ import annotations

from collections import Counter, deque

from . import depth_archive, depth_pair as pair, midquote_fit, replay_candidate
from . import replay_controls, replay_session, replay_prefix
from .core import canonical, check, decode, digest
from .live_policy import live_settings
from .shadow_exchange import private_read
from .slots import slot_schedule


def _news(index, history, day, n):
    key = index["days"][n]
    check(key["day"] == day, "QUEUE_NEWS_DAY")
    row = decode(private_read(history/(day+".close.json"), key["pin"]))
    check(row["day"] == day and row["approved_events"] == row["day_credit"] == row["issued"] == 0
          and row["controls"]["h"] == "NO_REVIEWED_LABELS", "QUEUE_SCOPE_CHANGED")
    return dict(pin=key["pin"], checks=row["checkpoints"], cycles=row["cycles"],
                observed=row["observed"], prior=row["prior"], approved=0, input_to_model=False)


def _summary(rows, paired, clean, review):
    return dict(days=len(rows), scored_days=sum(d["scored"] > 0 for d in rows),
                issued=sum(d["paired"] for d in rows), scored=sum(d["scored"] for d in rows),
                unscored=sum(d["unscored"] for d in rows), refits=sum(d["refit"] for d in rows),
                base_only=sum(d["base_only"]["n"] for d in rows),
                alerts=sum(d["alert"] for d in rows), news_checks=sum(d["news"]["checks"] for d in rows),
                reasons=dict(Counter(d["reason"] for d in rows if d["reason"])),
                scores=pair.metrics(paired), complete_only=pair.metrics(clean),
                last_review=review, releases=0, eliminations=0, day_credit=0, orders=False)


def _state(fit, errors, prior, delayed):
    return dict(models=fit, calibration=pair.serial(errors),
                flags=[{str(t): value for t,value in day.items()} for day in prior],
                pending=delayed, eligible=False, orders=False, day_credit=0,
                requires_verified_history=True)


def _advance(n, dates, sessions, batches, features, previous, selected):
    chosen = pair.training_days(dates, batches, n)
    if len(chosen) < depth_archive.POLICY["complete_min"]:
        return None, chosen, False
    if previous and chosen == selected:
        return previous, chosen, False
    fit = pair.fit_pair(sessions, n, chosen, batches, features,
                        previous["version"] if previous else None)
    return fit, chosen, True


def short_records(session):
    """Retained non-forecast records are part of the exchange clock on short days."""
    check(session["session_type"] == "early_close", "QUEUE_SHORT_DATE")
    grid = slot_schedule(session, slot_minutes=2, as_of=session["available_at"])
    return [dict(step=i*24, slot_end=t, status="SHORT_SESSION_EXCLUDED") for i,t in enumerate(grid, 1)]


def _predict(session, source, past, rule, fitted, errors, settings):
    expected = slot_schedule(session, slot_minutes=2, as_of=session["available_at"])
    if session["session_type"] == "regular":
        grid = midquote_fit._grid(session)
        records = pair.freeze(grid, source["mid"], source["flags"], past, rule, fitted, errors, settings)
    else:
        check(not source["mid"] and not source["flags"], "QUEUE_EARLY")
        records = short_records(session)
    check(tuple(r["slot_end"] for r in records) == expected, "QUEUE_CLOCK")
    return records


def run(*, sessions, output, history, prefix, on_month=None, verify=False, **inputs):
    plan, read = depth_archive.prepare(sessions=sessions, **inputs)
    save, finish = replay_session._pinned(output, verify)
    previous_clock = replay_prefix.news(prefix,plan,sessions)
    refs = save("bindings.json", dict(protocol=inputs["pin"], earlier=inputs["new_pin"],
                original=plan["predecessor_raw"], news=plan["news_link"], calendar=plan["calendar"]))
    dates, settings, rule = plan["dates"], plan["settings"], live_settings()["R02"]
    errors, delayed, past = pair.new_errors(), {}, deque(maxlen=rule["sessions"])
    batches, features, comparisons, paired, clean, reports = {}, {}, {}, {}, {}, {}
    head, fitted, selected, current, checkpoint = refs, None, (), [], None
    reviews, review = 0, None
    for n, session in enumerate(sessions):
        day = dates[n]
        if n >= 2:
            pair.settle(errors, delayed.pop(dates[n-2]), settings)
        fitted, selected, changed = _advance(n, dates, sessions, batches, features, fitted, selected)
        if changed:
            checkpoint = save(day+".fit.json", fitted)
        elif fitted is None:
            checkpoint = None
        version = fitted["version"] if fitted else None
        source = read(day)
        records = _predict(session, source, tuple(past), rule, fitted, errors, settings)
        # Keep end-of-day quality and full archive pins out of the predictive inputs.
        forecast = save(day+".forecast.json", dict(day=day, version=version, checkpoint=checkpoint,
                        calibration=replay_controls.state_pin(errors), records=records, research_only=True))
        batch, extra, results, base, missing = pair.close(
            day, source["mid"], records, clean=source["complete"])
        batches[day], features[day] = batch, extra
        delayed[day] = results if source["complete"] else {}
        if session["session_type"] == "regular":
            past.append(source["flags"])
        if results:
            paired[day] = results
            if source["complete"]:
                clean[day] = results
        daily = pair.metrics([results]) if results else None
        if daily:
            comparisons[day] = pair.comparison(daily)
        review = replay_candidate.nightly(comparisons, depth_archive.NAME, plan["learning_key"], head)
        reviews += int(review["test"]["status"] == "MEASURED")
        news = _news(previous_clock, history, day, n)
        statuses = Counter(r["status"] for r in records)
        check(statuses["PAIRED"]+statuses["WITHOUT_ONLY"] == len(results)+len(base)+len(missing),
              "QUEUE_ACCOUNTING")
        close_pin = save(day+".results.json", dict(day=day, forecast=forecast, scores=results, base=base,
                         missing=missing, clean=source["complete"], reason=source["reason"],
                         source=source["source_pin"], training_rows=len(batch),
                         training_digest=digest(canonical(batch)), pending=len(delayed[day])))
        terminal = n+1 == len(sessions)
        row = dict(day=day, previous=head, forecast=forecast, results=close_pin, source=source["source_pin"],
                   reason=source["reason"], complete=source["complete"], status=dict(statuses),
                   prefix=len(source["mid"]), news=news, version=version, model_pin=checkpoint, refit=changed,
                   through=fitted["through"] if fitted else None, train_days=len(selected), daily=daily,
                   scored=len(results), paired=statuses["PAIRED"], unscored=statuses["PAIRED"]-len(results),
                   base_only=pair.base_only(base), measured=reviews, terminal=terminal, day_credit=0,
                   alert=bool(results and review["diagnostic"]["shadow_alert"]))
        head = save(day+".review.json", dict(summary=row, nightly=review))
        current.append(dict(row, receipt=head))
        if terminal or day[:7] != dates[n+1][:7]:
            month = day[:7]
            metrics = _summary(current, [paired[r["day"]] for r in current if r["day"] in paired],
                               [clean[r["day"]] for r in current if r["day"] in clean], review)
            report = dict(month=month, rows=current, metrics=metrics, head=head, terminal=terminal)
            reports[month] = save(month+".month.json", report)
            if on_month:
                on_month(report, reports[month])
            current = []
    state = save("final.json", _state(fitted, errors, past, delayed))
    months = [decode(private_read(output/(k+".month.json"), pin)) for k,pin in reports.items()]
    rows = [r for month in months for r in month["rows"]]
    totals = _summary(rows, list(paired.values()), list(clean.values()), review)
    check(totals["issued"] == totals["scored"] + totals["unscored"], "QUEUE_TOTAL")
    summary = dict(schema="HIST-07", protocol=refs, months=reports, head=head, totals=totals,
                   nightly_checks=len(rows), measured_checks=reviews, unique_paired_updates=len(paired),
                   terminal_family_size=1, adjusted_across_nights=False, through=day, state=state,
                   latest_version=version, eligible=False, point_in_time=False, day_credit=0)
    save("summary.json", summary)
    finish()
    return summary
