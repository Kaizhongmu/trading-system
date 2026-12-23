"""Fixed-parameter transfer to a separate older exchange calendar. Research only."""
from collections import deque
from datetime import date, timedelta
from fractions import Fraction
import re

from . import depth_archive, depth_pair as pair, depth_replay, early_archive, early_replay
from . import intraday_tuning as tune, live_policy, replay_candidate, replay_clock, replay_news
from . import replay_session, run_policy, scale_replay, sessions, slot_scale as scale, system_replay
from .core import ET, canonical, check, decode, digest, instant
from .shadow_exchange import private_dir, private_read, timestamp

REFERENCE = ("https://ir.theice.com/press/news-details/2019/NYSE-Group-Announces-2020-2021-"
             "and-2022-Holiday-and-Early-Closings-Calendar/default.aspx")
CLOSED = """2020-01-01 2020-01-20 2020-02-17 2020-04-10 2020-05-25 2020-07-03 2020-09-07 2020-11-26
2020-12-25 2021-01-01 2021-01-18 2021-02-15 2021-04-02 2021-05-31 2021-07-05 2021-09-06
2021-11-25 2021-12-24""".split()
SHORT = ["2020-11-27","2020-12-24","2021-11-26"]


def dates():
    start = date(2020,1,1)
    return [d.isoformat() for i in range(731) if (d:=start+timedelta(days=i)).weekday()<5
            and d.isoformat() not in CLOSED]


def calendar(plan):
    days = dates()
    check(plan["reference"]==REFERENCE and plan["calendar"]==dict(all=days,closed=CLOSED,short=SHORT)
          and len(days)==505 and days[253]=="2021-01-04","TRANSFER_DATES")
    links = ["2019-12-31",*days,"2022-01-03"]
    rows = []
    for i,d in enumerate(days):
        rows.append(dict(session_date=d,previous_session=links[i],next_session=links[i+2],
                         session_type="early_close" if d in SHORT else "regular",
                         open_at=replay_clock.et(d,"09:30"),close_at=replay_clock.et(d,"13:00" if d in SHORT else "16:00"),
                         exchange="NYSE",time_zone=ET.key,calendar_version="nyse-2020-21.1",
                         calendar_source_ref="milestones/M6/transfer.md#nyse",available_at=plan["registered_at"]))
    check(sessions.trading_days(rows,plan["registered_at"])==tuple(days)
          and instant(rows[-1]["close_at"])<instant(plan["registered_at"])<=instant(timestamp()),"TRANSFER_CLOCK")
    return rows


def scope(plan, predecessors):
    params = run_policy.overlay()
    check(plan["schema"]=="HIST-16" and plan["start_empty"] is True
          and canonical(plan["policy"])==canonical(tune.TUNE_POLICY)==canonical(predecessors["policy"])
          and instant(predecessors["registered_at"])<=instant(plan["registered_at"])
          and plan["settings"]==predecessors["settings"]=={k:params[k] for k in ("S22","T09","T14")}
          and plan["base"]==depth_archive.POLICY and plan["rule"]==live_policy.live_settings()["R02"]
          and plan["sources"]==early_archive.SOURCE and re.fullmatch("[a-f0-9]{40}",plan["commit"])
          and [plan["warmup_year"],plan["stress_year"],plan["session_lag"]]==[2020,2021,2]
          and plan["approved_articles"]==plan["day_credit"]==0
          and all(plan[k] is False for k in ("independent_test","point_in_time","orders","eligible","production")),
          "TRANSFER_SCOPE")


def prepare(*,protocol,pin,predecessor,predecessor_pin,original,original_index,earlier,index,index_pin):
    plan = replay_candidate.read_locked(protocol,pin)
    check(plan["predecessor_plan"]==predecessor_pin,"TRANSFER_REGISTRY")
    previous = replay_candidate.read_locked(predecessor,predecessor_pin)
    scope(plan,previous)
    clocks = calendar(plan)
    return early_archive._readers(plan,clocks,original,original_index,earlier,index,index_pin,SHORT,501)


def _news(row, prior, news):
    actions = system_replay._timeline(row,news,None,None,prior)
    for a in actions:
        data = a["data"]
        cycle = a["type"]=="cycle"
        check(cycle or a["type"]=="intake","TRANSFER_SCOPE")
        intake = data["intake" if cycle else "agent3"]
        check(not intake["observations"] and not data.get("formal_scores") and
              not (data.get("prior") or {}).get("issued"),"TRANSFER_EVENT")
    return actions


def _price(session, source, fitted, settings, rule, flags, errors, past, streams):
    models = fitted["models"] if fitted else None
    sigma = models["without"]["sigma_bps"] if models else None
    fit = scale.scale_fit(past,rule,sigma)
    if session["session_type"]!="regular":
        fit.update(active=False,scales=None,reason="EXCLUDED_SHORT_DAY")
    raw = depth_replay._predict(session,source,tuple(flags),rule,fitted,errors,settings)
    issued = scale.freeze(session,raw,models,fit,streams,settings)
    return fit,raw,issued


def _notify(on_month,month,values):
    if on_month:
        on_month(month,None if values is None else decode(canonical(values)))


def run(*,output,verify=False,on_month=None,**args):
    output = private_dir(output)
    for name in ("original","earlier","protocol","index","predecessor","original_index"):
        p = args[name]
        check(output!=p and p not in output.parents and output not in p.parents,"TRANSFER_PATH")
    plan,market,reader = prepare(**args)
    settings,rule,days = plan["settings"],plan["rule"],dates()
    timeline = list(early_archive._timeline(market,days))
    news = replay_news.Index((),(),())
    save,finish = replay_session._pinned(output,verify)
    head = origin = save("origin.json",dict(plan=args["pin"],index=args["index_pin"],
        clock=digest(canonical(timeline)),initial=None,eligible=False,day_credit=0))
    flags = deque(maxlen=rule["sessions"])
    past = deque(maxlen=20)
    errors = pair.new_errors()
    streams = {k:{} for k in scale.BANDS}
    tuning = {k:{} for k in tune.BANDS}
    queue,delayed,waiting = {},{},{}
    training,extra,comparisons = {},{},{}
    history,part,months = [],[],{}
    model,selected,model_pin = None,(),None
    idea = early_replay._idea()
    previous = replay_clock.et(market[0]["previous_session"],"16:00")

    for i,session in enumerate(market):
        day = session["session_date"]
        activities = _news(timeline[i],previous,news)
        previous = session["close_at"]
        intake = save(day+".intake.json",dict(day=day,previous=head,actions=activities,day_credit=0,
                      company="NO_CONTEMPORANEOUS_UNIVERSE",events="NO_REVIEWED_NEWS",forecast=False))
        if i>=2:
            check(sorted(delayed)==days[i-2:i],"TRANSFER_DELAY")
            pair.settle(errors,delayed.pop(days[i-2]),settings)
        scale_replay._roll(market,i,waiting,past,streams,settings)
        used = tune.advance(i,market,queue,tuning,settings)
        model,selected,changed = depth_replay._advance(i,days,market,training,extra,model,selected)
        if changed:
            model_pin = save(day+".fit.json",model)
        elif not model:
            model_pin = None
        cap = days[i-2] if i>=2 else None
        version = model["version"] if model else None
        check(not model or cap and model["through"]<=cap and model["fit_days"]>=60,"TRANSFER_FIT")
        tape = reader(day)
        fit,records,issued = _price(session,tape,model,settings,rule,flags,errors,past,streams)
        points = tune.freeze(session,issued,
            [r for r in records if r["status"] in ("PAIRED","WITHOUT_ONLY")],tuning,settings)
        issue = save(day+".issue.json",dict(day=day,intake=intake,previous=head,fit=fit,base=version,
                     model=model_pin,cutoff=cap,records=records,issued=issued,points=points,
                     eligible=False,day_credit=0))
        # The grade, eligibility, error queues and next training rows are constructed after issue.
        batch,x,paired,other,missing = pair.close(day,tape["mid"],records,clean=tape["complete"])
        results = dict(day=day,scores=paired,base=other,missing=missing,clean=tape["complete"])
        marks,base_feedback = scale.close(issued,results)
        graded,updates = tune.settle(points,results)
        tune.audit_base(dict(issued=len(issued),missing=len(missing),daily=scale.daily(marks),
                             eligible=False,day_credit=0),graded)
        check(tape["complete"] or not (batch or base_feedback["feedback"] or updates),"TRANSFER_PARTIAL")
        training[day],extra[day] = batch,x
        delayed[day] = paired if tape["complete"] else {}
        queue[day],waiting[day] = updates,base_feedback
        if session["session_type"]=="regular":
            flags.append(tape["flags"])
        if paired:
            comparisons[day] = pair.comparison(pair.metrics([paired]))
        nightly = replay_candidate.nightly(comparisons,depth_archive.NAME,idea,head)
        proof = save(day+".result.json",dict(day=day,issue=issue,market_receipt=tape["source_pin"],
                     outcomes=results,training=digest(canonical(batch)),base=digest(canonical(base_feedback)),
                     review=nightly,calibration=digest(canonical(updates)),day_credit=0))
        closed = dict(graded,day=day,issue=issue,source=proof,clean=tape["complete"],issued=len(points),
                      applied=used,pending=len(updates),version=version,refit=changed,cutoff=cap,
                      role="development" if i<253 else "stress",reason=tape["reason"],
                      cycles=len(timeline[i]["agent12"]),intakes=len(timeline[i]["checkpoints"]),
                      paired=len(paired),alert=nightly["diagnostic"]["shadow_alert"],eligible=False,day_credit=0)
        head = save(day+".close.json",closed)
        record = dict(closed,receipt=head)
        history.append(record)
        part.append(record)
        if i+1==len(days) or days[i+1][:7]!=day[:7]:
            m = day[:7]
            values = tune.comparison(part,test=False)
            months[m] = save(m+".month.json",dict(month=m,head=head,rows=part,summary=values))
            _notify(on_month,m,values)
            part = []

    check(len(history)==505 and len(months)==24 and model and
          sorted(queue)==sorted(waiting)==sorted(delayed)==days[-2:]
          and sum(r["pending"]-r["applied"] for r in history)==sum(map(len,queue.values())),"TRANSFER_FINAL")
    state = save("state.json",dict(plan=args["pin"],as_of=days[-1],through=days[-3],head=head,
                 depth=depth_replay._state(model,errors,flags,delayed),past=list(past),base_queue=waiting,
                 base=pair.serial(streams),streams=pair.serial(tuning),queue=queue,
                 requires_verified_history=True,day_credit=0,orders=False,eligible=False))
    result = dict(schema="HIST-16",plan=args["pin"],origin=origin,head=head,state=state,
                 months=months,sequence=len(history),refits=sum(r["refit"] for r in history),
                 issued=sum(r["issued"] for r in history),missed=sum(r["missing"] for r in history),
                 applied=sum(r["applied"] for r in history),queued=sum(map(len,queue.values())),
                 development=tune.comparison(history[:253]),stress=tune.comparison(history[253:]),
                 intake=sum(r["intakes"] for r in history),cycles=sum(r["cycles"] for r in history),
                 nightly=len(history),pairing=nightly,labels=system_replay.cold_status([]),
                 independent=False,production_changed=False,promotions=0,day_credit=0,eligible=False,orders=False)
    save("summary.json",result)
    finish()
    return decode(canonical(result))


def restore(*,summary_pin,**inputs):
    raw = private_read(inputs["output"]/"summary.json",summary_pin)
    report = run(verify=True,**inputs)
    check(canonical(report)==raw,"TRANSFER_RESTORE")
    state = decode(private_read(inputs["output"]/"state.json",report["state"]))
    for bank in (state["depth"]["calibration"],state["base"],state["streams"]):
        for book in bank.values():
            for item in book.values():
                item["rates"] = {int(k):Fraction(v) for k,v in item["rates"].items()}
                item["clipped"] = {int(k):v for k,v in item["clipped"].items()}
    return state
