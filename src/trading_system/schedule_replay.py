"""Offline run on externally verified HIST-10 and HIST-07 development roots.

Only the pre-announcement enters the price path. Current copies of old statements
are reviewed in a disjoint pass, without an input route to this calculation.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date, timedelta

from . import depth_pair, learning, replay_candidate, replay_session, scale_replay
from . import scheduled_risk as risk
from .core import ET, _validator, canonical, check, decode, digest, instant
from .shadow_exchange import private_dir, private_read, timestamp


def _plan(path, pin):
    p = replay_candidate.read_locked(path, pin)
    check(p["schema"] == "HIST-11" and canonical(p["policy"]) == canonical(risk.POLICY)
          and p["post_view"] is True and p["learning_envelope"] is p["eligibility"] is False
          and p["day_credit"] == 0 and instant(p["created_at"])<=instant(timestamp()), "SCHEDULE_PLAN")
    card = p["proposal"]
    schema = _validator("predictions.candidates")
    check(schema.evolve(schema=schema.schema["$defs"]["candidate"]).is_valid(card)
          and card["formula"]==risk.FORMULA and card["thresholds"]==risk.LEVELS
          and card["candidate_id"]=="scheduled_release_risk"
          and learning._rule_key(card)==p["rule"], "SCHEDULE_RULE")
    learning._thresholds("combination_changes",card["thresholds"],True)
    return p


def _scope(doc, items, created):
    check(set(doc)=={"basis","published_at","url","raw","observed_at","last_update","dates",
                     "times","public_at_label_precision","recorded_live"}
          and doc["basis"] == "TENTATIVE_SCHEDULE_ONLY" and doc["recorded_live"] is False
          and doc["times"]==risk.POLICY["event_clock"] and doc["public_at_label_precision"]=="minute",
          "SCHEDULE_SOURCE")
    public = instant(doc["published_at"])
    first = instant(items[0]["checkpoints"][0]["cutoff_at"])
    check(public.second == public.microsecond == 0 and public+timedelta(minutes=1) <= first
          and public < instant(doc["observed_at"]) <= instant(created), "SCHEDULE_ANNOUNCED")
    regular = {x["session"]["session_date"] for x in items if x["session"]["session_type"]=="regular"}
    dates = doc["dates"]
    check(dates and dates==sorted(set(dates)) and set(dates)<=regular, "SCHEDULE_DATES")
    days = set(dates)
    for x in items:
        check(x["mode"]=="simulated" and x["day_credit"]==0
              and instant(x["session"]["close_at"])<instant(created), "SCHEDULE_SIMULATION")
        d = x["session"]["session_date"]
        if d in days:
            night = [c for c in x["checkpoints"] if c["version"]=="v1"]
            check(len(night)==1 and night[0]["target_session"]==d, "SCHEDULE_EVE")
            eve = instant(night[0]["cutoff_at"]).astimezone(ET)
            check(eve.date()+timedelta(days=1)==date.fromisoformat(d)
                  and (eve.hour,eve.minute,eve.second,eve.microsecond)==(23,59,0,0)
                  and public<eve<instant(x["session"]["open_at"]), "SCHEDULE_NIGHT")
    return days


def _read(path, pin):
    return decode(private_read(path,pin))


def _inputs(plan, items, schedule, source, prior, protocols):
    sessions = [item["session"] for item in items]
    check(digest(canonical(items))==plan["calendar"], "SCHEDULE_TIMELINE")
    meetings = _scope(_read(schedule,plan["schedule"]),items,plan["created_at"])
    p, earlier = scale_replay._inputs(protocols[0],plan["previous"],prior,protocols[1],sessions)
    top = _read(source/"summary.json",plan["source"])
    check(p["source_review"]==plan["earlier"]==top["source"]
          and top["schema"]=="HIST-10" and top["eligible"] is top["independent_test"] is False
          and top["protocol"]==plan["previous"] and top["day_credit"]==0
          and instant(p["created_at"])<=instant(plan["created_at"])
          and set(top["months"])==set(earlier["months"]), "SCHEDULE_PARENT")
    return meetings,sessions,p,earlier,top


def _months(top, earlier, source, prior, calendar):
    for m,pin in sorted(top["months"].items()):
        v = _read(source/(m+".month.json"),pin)
        u = _read(prior/(m+".month.json"),earlier["months"][m])
        expected = [d for d in calendar if d[:7]==m]
        check(v["month"]==m==u["month"] and [r["day"] for r in v["rows"]]==expected
              and [r["day"] for r in u["rows"]]==expected,"SCHEDULE_ALIGNMENT")
        yield m,u,v


def _forecast(source, row, original, before, through):
    day = row["day"]
    saved = _read(source/(day+".forecast.json"),row["forecast"])
    check(saved["previous"]==before and saved["source"]==original["forecast"]
          and saved["day"]==day and saved["through"]==through==row["through"]
          and saved["model"]==row["model"]==original["version"]
          and saved["scale_version"]==row["scale_version"] and row["eligible"] is False
          and (not saved["model"] or row["model_through"]==original["through"]<=through),
          "SCHEDULE_FORECAST_CHAIN")
    return saved["issued"]


def _outcome(source,prior,day,row,original,full):
    check(row["source"]==original["receipt"] and row["clean"] is original["complete"]
          and len(full)==row["issued"],"SCHEDULE_HANDOFF")
    scores,feedback = scale_replay._after(prior,original,day,full)
    review = _read(source/(day+".review.json"),row["receipt"])
    check(digest(canonical(scores))==review["scores"] and len(full)-len(scores)==row["missing"]
          and canonical(review["feedback"])==canonical(feedback)
          and canonical(review["summary"])==canonical({k:v for k,v in row.items() if k!="receipt"}),
          "SCHEDULE_LABEL_CHAIN")
    return scores


def metrics(rows):
    return dict(days=len(rows),meetings=sum(r["meeting"] for r in rows),
                days_graded=sum(bool(r["grades"]) for r in rows),
                issued=sum(r["issued"] for r in rows), missing=sum(r["missing"] for r in rows),
                grouped={k:risk.aggregate(rows,k) for k in risk.GROUPS})


def run(*, items, schedule, protocol, pin, source, prior, protocols, output, verify=False, on_month=None):
    """Append using the existing session writer. Never change an older or mixed-period run."""
    for root in (source,prior,protocol.parent,schedule.parent,*[p.parent for p in protocols]):
        private_dir(root)
        check(output != root and output not in root.parents, "SCHEDULE_DESTINATION")
    check(source not in output.parents and prior not in output.parents, "SCHEDULE_SUBTREE")
    plan = _plan(protocol,pin)
    meetings,sessions,p,earlier,top = _inputs(plan,items,schedule,source,prior,protocols)
    dates, settings = p["dates"],p["settings"]
    save,finish = replay_session._pinned(output,verify)
    head = save("bindings.json",dict(schema="HIST-11",protocol=pin,schedule=plan["schedule"]))
    before = digest(private_read(source/"bindings.json"))
    check(_read(source/"bindings.json",before)==dict(schema="HIST-10",pin=plan["previous"],
                                                     source=plan["earlier"]), "SCHEDULE_ORIGIN")
    streams = {k:{} for k in risk.SIDES}
    rows,months,pending = [],{},{}
    for m,u,v in _months(top,earlier,source,prior,dates):
        period = []
        for orig,row in zip(u["rows"],v["rows"]):
            i = len(rows)
            day,session = dates[i],sessions[i]
            check(row["day"]==day, "SCHEDULE_DAY")
            meeting = day in meetings
            applied = risk.roll(i,sessions,pending,streams,settings)
            through = dates[i-2] if i>=2 else None
            full = _forecast(source,row,orig,before,through)
            frozen = risk.freeze(session,full,meeting,streams,settings)
            ticket = dict(day=day,previous=head,source=row["forecast"],meeting=meeting,
                          through=through,issued=frozen,calibration=digest(canonical(depth_pair.serial(streams))))
            receipt = save(day+".forecast.json",ticket)
            labels = _outcome(source,prior,day,row,orig,full)
            grades,update = risk.close(frozen,labels,meeting,row["clean"])
            pending[day] = update
            before = row["receipt"]
            asked = 6 if session["session_type"]=="regular" else 0
            check(len(grades)<=len(frozen)<=asked, "SCHEDULE_DENOMINATORS")
            summary = dict(day=day,meeting=meeting,forecast=receipt,source=before,model=row["model"],
                           scale_version=row["scale_version"],through=through,clean=row["clean"],
                           source_gap=row["source_gap"],source_reason=row["reason"],expected=asked,
                           issued=len(frozen),missing=len(frozen)-len(grades),grades=grades,
                           generated=len(update),applied=applied,eligible=False,day_credit=0)
            head = save(day+".review.json",dict(summary=summary,feedback=update))
            entry = dict(summary,receipt=head)
            rows.append(entry)
            period.append(entry)
        check(before==v["head"] and u["head"]==v["rows"][-1]["source"],"SCHEDULE_MONTH_HEAD")
        totals = metrics(period)
        months[m] = save(m+".month.json",dict(month=m,rows=period,metrics=totals,head=head))
        if on_month:
            on_month(m,deepcopy(totals))
    check(before==top["head"] and len(rows)==len(dates) and sorted(pending)==dates[-2:],
          "SCHEDULE_END")
    state = save("final.json",dict(as_of=dates[-1],through=dates[-3],head=head,pending=pending,
                                  streams=depth_pair.serial(streams),source=plan["source"],eligible=False))
    totals = metrics(rows)
    result = dict(schema="HIST-11",protocol=pin,source=plan["source"],head=head,months=months,
                  totals=totals,inference=risk.inference(rows),state=state,eligible=False,orders=False,
                  live_days=0,day_credit=0,promotions=0,released=False,point_in_time=False,independent_test=False)
    save("summary.json",result)
    finish()
    return decode(canonical(result))


def restore(*, result_pin, **kwargs):
    output = kwargs["output"]
    check(type(result_pin) is str and len(result_pin)==64,"SCHEDULE_RECEIPT")
    _read(output/"summary.json",result_pin)
    result = run(**kwargs,verify=True)
    check(digest(canonical(result))==result_pin, "SCHEDULE_RESTORE")
    return _read(output/"final.json",result["state"])
