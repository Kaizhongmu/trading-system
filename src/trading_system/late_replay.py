"""Walk forward through actual trading days. No network, holds, writes to earlier studies or orders."""
from __future__ import annotations

from collections import Counter, deque

from . import depth_pair as pair, depth_replay, early_archive, intraday_tuning as tune
from . import late_archive, late_factor as factor, late_state, replay_candidate, replay_news, replay_session
from . import scale_replay, slot_scale as scale, system_replay, transfer_study as transfer
from .core import canonical, check, decode, digest, instant
from .shadow_exchange import private_dir, private_read


def _roll(n,market,queue,fit_rows,bands,settings,study=factor):
    rows = study.advance(n,market,fit_rows,queue,bands,settings)
    model = study.fit(fit_rows)
    if n>=2:
        check(fit_rows[-1]["day"]==market[n-2]["session_date"] and
              len(fit_rows)==min(n-1,study.METHOD["lookback"]),"LATE_MATURITY")
    return rows,model


def _aggregate(rows,slots=factor.SLOTS):
    return dict(sessions=len(rows),base_refits=sum(r["base_refit"] for r in rows),
                base_issued=sum(r["base_issued"] for r in rows),base_n=sum(r["base_n"] for r in rows),
                cycles=sum(r["cycles"] for r in rows),checkpoints=sum(r["checkpoints"] for r in rows),
                nightly=len(rows),alerts=sum(r["alert"] for r in rows),
                opportunities=sum(len(slots) for r in rows if r["regular"]),
                issued=sum(r["issued"] for r in rows),missing=sum(r["missing"] for r in rows),
                refits=sum(r["refit"] for r in rows),parameter_changes=sum(r["change"] for r in rows),
                zero_slope_days=sum(r["slope"]==0 for r in rows),
                trained_pairs=sum(r["matured_pair"] for r in rows),feedback=sum(r["applied"] for r in rows),
                reasons=dict(Counter(r["reason"] for r in rows if r["reason"])),
                feed=dict(Counter(r["market_gap"] for r in rows if r["market_gap"])),
                all=factor.summary(rows),six=factor.summary(rows,"six"),
                promotions=0,eliminations=0,eligible=False,day_credit=0)


def _reason(session,tape,prior,baseline,candidate):
    if session["session_type"]!="regular":
        return "SHORT_SESSION_EXCLUDED"
    if not prior:
        return "PREVIOUS_CLOSE_GAP"
    if len(tape["mid"])<360:
        return "OPENING_GAP"
    if not baseline:
        return "BASE_WARMUP"
    if not candidate["active"]:
        return "FACTOR_WARMUP"
    if len(tape["mid"])<4680:
        return "INTERRUPTED"
    return None


def _close_input(day,tape,regular):
    if not (regular and tape["complete"]):
        return None
    check(len(tape["mid"])==4680,"LATE_END")
    return dict(day=day,mid=tape["mid"][-1],end=4680,regular=True,complete=True)


def _outputs(output,price_logs,sources):
    output = private_dir(output)
    targets = [output]
    if price_logs is not None:
        price_logs = private_dir(price_logs)
        check(price_logs!=output and output not in price_logs.parents and price_logs not in output.parents,
              "LATE_LOG_PATH")
        targets.append(price_logs)
    for p in sources:
        check(all(t!=p and t not in p.parents and p not in t.parents for t in targets),"LATE_ISOLATION")
    return output


def run(*,output,verify=False,on_month=None,price_logs=None,**inputs):
    sources = (inputs["bridge"],inputs["protocol"],inputs["index"],
              *(a[k] for a in (inputs["first"],inputs["last"]) for k in
                ("earlier","index","protocol","original","original_index")))
    output = _outputs(output,price_logs,sources)
    plan,market,read = late_archive.prepare(method=factor.METHOD,**inputs)
    indices = [inputs[k]["index_pin"] for k in ("first","last")]+[inputs["index_pin"]]
    return _walk(output,verify,on_month,price_logs,plan,market,read,inputs["pin"],indices,factor)


def _walk(output,verify,on_month,price_logs,plan,market,read,pin,indices,study,flow=None):
    """One replay engine. Only an input reader validated by the corresponding locked plan enters."""
    days = [s["session_date"] for s in market]
    timeline = list(early_archive._timeline(market,days))
    settings,rule = plan["settings"],plan["rule"]
    news = replay_news.Index((),(),())
    prev_clock = market[0]["previous_session"]+"T16:00:00-05:00"
    save,finish = replay_session._pinned(output,verify)
    head = origin = save("origin.json",dict(pin=pin,clock=digest(canonical(timeline)),
        inputs=indices,
        learning=study.idea(),empty=True,day_credit=0))
    risk_only = plan["schema"]=="HIST-20"
    change_key = "multipliers" if risk_only else "slope"
    # The original study also supports a *new*, separate export while replaying.
    # A paired calibration or flow audit must instead find both of its existing sealed ledgers.
    archive = (late_state.Prices(price_logs,pin,verify=verify and (flow is not None or risk_only))
               if price_logs is not None else None)
    flags,past = deque(maxlen=rule["sessions"]),deque(maxlen=20)
    training,extra,delay,wait = {},{},{},{}
    errors,streams = pair.new_errors(),{s:{} for s in scale.BANDS}
    slope_history = deque(maxlen=study.METHOD["lookback"])
    queue,aci,studies = {},{s:{} for s in study.BANDS},{}
    tune_streams,tune_queue = {s:{} for s in tune.BANDS},{}
    fitted,selected,last,prior,base_pin = None,(),None,None,None
    rows,part,months = [],[],{}
    for i,s in enumerate(market):
        d = days[i]
        regular = s["session_type"]=="regular"
        actions = transfer._news(timeline[i],prev_clock,news)
        prev_clock = s["close_at"]
        intake = save(d+".intake.json",dict(day=d,previous=head,actions=actions,events="NO_REVIEWED_NEWS",
            company="NO_CONTEMPORANEOUS_UNIVERSE",prior=False,day_credit=0))
        if i>=2:
            check(sorted(delay)==days[i-2:i],"LATE_LAG")
            pair.settle(errors,delay.pop(days[i-2]),settings)
        scale_replay._roll(market,i,wait,past,streams,settings)
        tune.advance(i,market,tune_queue,tune_streams,settings)
        applied,model = _roll(i,market,queue,slope_history,aci,settings,study)
        matured_pair = bool(slope_history and slope_history[-1]["pair"] is not None)
        fitted,selected,changed = depth_replay._advance(i,days,market,training,extra,fitted,selected)
        if changed:
            base_pin = save(d+".base.json",fitted)
        if not fitted:
            base_pin = None
        cutoff = days[i-2] if i>=2 else None
        check(not fitted or cutoff and fitted["through"]<=cutoff,"LATE_BASE")
        version = fitted["version"] if fitted else None
        # Fit and the embargo are fixed before the current day's market stream is opened.
        tape = read(i)
        mid = tape["mid"]
        opening = dict(day=d,end=360,mid=mid[359]) if len(mid)>=360 else None
        if flow:
            x = flow.features(s,tape)
        elif risk_only:
            x = None
        else:
            x = study.feature(s,prior,opening)
        scale_fit,raw,original = transfer._price(s,tape,fitted,settings,rule,flags,errors,past,streams)
        points = tune.freeze(s,original,[r for r in raw if "predictions" in r],tune_streams,settings)
        held = study.freeze(s,points,model,x,aci,settings)
        base_issue = digest(canonical([scale_fit,raw,original,points]))
        issue = save(d+".issue.json",dict(previous=head,intake=intake,day=d,cutoff=cutoff,model=model,
            version=version,base=base_pin,base_issue=base_issue,from_close=prior,morning=opening,x=x,
            forecasts=held,orders=False,eligible=False,day_credit=0))
        if archive:
            archive.issue(d,issue,version,original,points)
        # Nothing above consumes the outcome, final data-quality flag or today's file hash.
        batch,z,scores,other,missing = pair.close(d,mid,raw,clean=tape["complete"])
        labels = dict(day=d,scores=scores,base=other,missing=missing,clean=tape["complete"])
        marks,original_updates = scale.close(original,labels)
        graded,updates = tune.settle(points,labels)
        tune.audit_base(dict(issued=len(original),missing=len(missing),daily=scale.daily(marks),
                             eligible=False,day_credit=0),graded)
        extra_review = {"model":model} if risk_only else {}
        values,absent,new = study.settle(d,held,points,x,labels,**extra_review)
        if flow:
            flow.finish(s,tape)
        check(len(held)==len(values)+len(absent) and
              (tape["complete"] or not (new["pair"] or new["labels"] or updates or original_updates["feedback"] or batch)),
              "LATE_PARTIAL")
        training[d],extra[d] = batch,z
        if i>=253:
            training.pop(days[i-253])
            extra.pop(days[i-253])
        delay[d] = scores if tape["complete"] else {}
        wait[d],queue[d],tune_queue[d] = original_updates,new,updates
        if regular:
            flags.append(tape["flags"])
        grids = {k:factor.total([v for v in values if v["step"] in starts]) for k,starts in study.GRIDS.items()}
        if values:
            studies[d] = factor.compare(grids["all"])
        review = replay_candidate.nightly(studies,study.NAME,study.idea(),head)
        if risk_only:
            reason = study.reason(s,tape,fitted,model)
        elif flow:
            reason = study.reason(s,tape,x,fitted,model)
        else:
            reason = _reason(s,tape,prior,fitted,model)
        prior = _close_input(d,tape,regular)
        check(reason is not None or len(held)==len(values)==len(study.SLOTS),"LATE_FULL")
        proof = save(d+".outcome.json",dict(day=d,issue=issue,quote_sha=tape["source_pin"],
            next_close=prior,actual=values,missing=absent,feedback=new,review=review,
            training=digest(canonical(batch)),baseline=digest(canonical([labels,graded,original_updates,updates]))))
        refit = model["active"] and (not last or model["version"]!=last["version"])
        change = bool(refit and last and last["active"] and model[change_key]!=last[change_key])
        close = dict(day=d,issue=issue,outcome=proof,regular=regular,cutoff=cutoff,version=model["version"],
            slope=model.get("slope"),refit=refit,change=change,base_refit=changed,base_issued=len(original),
            base_n=graded["n"],issued=len(held),missing=len(absent),market_gap=tape["reason"],reason=reason,
            applied=applied,matured_pair=matured_pair,train_days=model["n"],pending=len(new["labels"]),
            cycles=len(timeline[i]["agent12"]),checkpoints=len(timeline[i]["checkpoints"]),
            alert=review["diagnostic"]["shadow_alert"],eligible=False,day_credit=0,**grids)
        if flow:
            close.update(flow=tape.get("diagnostics",{}),centered=len(x))
        if risk_only:
            check(grids["all"]["sides"]["with"]["absolute"]==grids["all"]["sides"]["without"]["absolute"]
                  and grids["all"]["sides"]["with"]["hits"]==grids["all"]["sides"]["without"]["hits"],
                  "BAND_FIXED_CENTER")
            close.update(multipliers=model["multipliers"],exposure=model["exposure"],
                         groups=[sum(r["group"]==j for r in held) for j in range(3)])
        head = save(d+".close.json",close)
        if archive:
            archive.close(d,head,labels,graded)
        last = model
        row = dict(close,receipt=head)
        part.append(row)
        rows.append(row)
        if i+1==len(days) or days[i+1][:7]!=d[:7]:
            m = d[:7]
            data = _aggregate(part,study.SLOTS)
            months[m] = save(m+".month.json",dict(month=m,rows=part,summary=data,head=head))
            if on_month:
                on_month(m,decode(canonical(data)))
            part = []
    check(sorted(queue)==sorted(delay)==sorted(wait)==sorted(tune_queue)==days[-2:]
          and sum(r["pending"]-r["applied"] for r in rows)==sum(len(v["labels"]) for v in queue.values())
          and sorted(months)==sorted(set(d[:7] for d in days)) and fitted and model["active"],"LATE_FINAL")
    supplement = dict(flow_history=list(flow.rows)) if flow else {}
    state = save("state.json",dict(pin=pin,head=head,as_of=days[-1],through=days[-3],
        fitted=model,base=depth_replay._state(fitted,errors,flags,delay),history=list(slope_history),
        calibration=pair.serial(aci),queue=queue,prior=prior,risk=list(past),risk_queue=wait,
        risk_calibration=pair.serial(streams),joint=pair.serial(tune_streams),joint_queue=tune_queue,
        requires_verified_history=True,eligible=False,production=False,orders=False,day_credit=0,**supplement))
    years = {str(y):_aggregate([r for r in rows if r["day"][:4]==str(y)],study.SLOTS) for y in study.METHOD["sequence"]}
    result = dict(schema=plan["schema"],pin=pin,origin=origin,head=head,state=state,months=months,
        years=years,all=_aggregate(rows,study.SLOTS),tests=study.tests(rows),nightly=review,labels=system_replay.cold_status([]),
        independent=False,eligible=False,production_changed=False,day_credit=0,orders=False)
    save("summary.json",result)
    finish()
    if archive:
        archive.finish(result)
    return result


def restore(*,summary_pin,**inputs):
    root = inputs["output"]
    raw = private_read(root/"summary.json",summary_pin)
    summary = run(**inputs,verify=True)
    check(raw==canonical(summary),"LATE_REPLAY")
    state = decode(private_read(root/"state.json",summary["state"]))
    plan = replay_candidate.read_locked(inputs["protocol"],inputs["pin"])
    return late_state.validated(state,summary,plan)
