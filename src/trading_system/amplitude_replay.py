"""Warm start, chronological fitting, and exact restore for a frozen HIST-27 parent."""
from . import amplitude, depth_pair, phase_reports, phase_replay, phase_scale
from . import replay_candidate, replay_session, replay_terminal, risk_reports
from .core import canonical, check, decode, digest, instant
from .shadow_exchange import private_dir, private_read, timestamp

LIMITS = phase_replay.LIMITS
_pin = phase_reports._pin


def _catalog(refs, output, protocol, pin):
    """Integrity gate before simulation. Keep only market clocks, hashes and settings."""
    args,summary,state,witness,proof = refs
    parent = args["parent"]
    for folder in (args["output"],parent["source"],parent["prices"]):
        d = private_dir(folder)
        check(d!=output and d not in output.parents and output not in d.parents,"AMP_PRIVATE")
    for source in (protocol,witness,args["plan"],args["calendar"],parent["protocol"],parent["review"]):
        check(output not in source.parents,"AMP_LAYOUT")
    plan = replay_candidate.read_locked(protocol,risk_reports._pin(pin))
    sched,idx,_,_,_,settings,_ = phase_replay._context(**args)
    # Do not pass any reports, parent scores, or labels from this check to fit or freeze.
    _,rows,receipt = phase_reports.read(refs)
    expected = dict(method=amplitude.METHOD,registered_at=plan["registered_at"],summary=summary,
                    state=state,proof=proof,modules=receipt["modules"],settings=settings)
    check(canonical(plan)==canonical(expected) and
          instant(receipt["checked"])<=instant(plan["registered_at"])<=instant(timestamp()),"AMP_PLAN")
    check(len(rows)==len(idx)==len(sched)==phase_scale.METHOD["days"] and
          all(d==r["day"]==s["session_date"] and cp==r["price"]
              for (d,_,cp),r,s in zip(idx,rows,sched)), "AMP_INDEX")
    return sched, [(r["issue"], r["receipt"]) for r in rows], settings


def _terminal(state,rows):
    banks = replay_terminal.terminal(state,LIMITS,rows,amplitude.METHOD["lag"],
                                     {"primary":set(map(str,amplitude.STEPS))},120)
    last = rows[-1]
    check(canonical(amplitude.fit(state["history"]))==canonical(state["fit"]) and
          state["fit"]["version"]==last["version"] and state["head"]==last["receipt"] and
          state["fit"]["through"]==state["cap"] and
          [r["day"] for r in state["history"]]==[r["day"] for r in rows[-254:-2]],"AMP_TAIL")
    return banks


def _open(source, day, expected):
    packet = decode(private_read(source/(day+".issue.json"),expected))
    check(packet["day"]==day and _pin(packet["points"])==packet["seal"], "AMP_ORIGIN")
    return packet


def _close(source, prices, day, expected, issue, packet):
    row = decode(private_read(source/(day+".close.json"),expected))
    check(row["day"]==day and row["issue"]==issue, "AMP_CLOSE")
    actual = []
    if packet["points"]:
        values = decode(private_read(prices/(day+".close.json"),row["price"]))
        check(values["day"]==day and values["issue"]==packet["price"],"AMP_PRICE")
        actual = values["actual_bps"]
    return row, actual


def _walk(*,refs,protocol,pin,output,verify,on_month):
    output = private_dir(output)
    check(verify or not any(output.iterdir()),"AMP_OCCUPIED")
    sessions,pins,settings = _catalog(refs,output,protocol,pin)
    source,prices = refs[0]["output"],refs[0]["parent"]["prices"]
    save,finish = replay_session._pinned(output,verify)
    head = save("origin.json",dict(plan=pin,rule=amplitude.rule(),inputs=_pin(pins),**LIMITS))
    queue,streams,alerts = {},{"primary":{}},{"old":[],"zero":[]}
    history,rows,part,months = [],[],[],{}
    for i,(ip,cp) in enumerate(pins):
        day = sessions[i]["session_date"]
        mature = amplitude.advance(i,sessions,history,queue,streams,settings)
        model = amplitude.fit(history)
        check(model["through"]==(sessions[i-2]["session_date"] if i>=2 else None), "AMP_LAG")
        # Model and issued vectors both have immutable commitments before outcome access.
        fixed = save(day+".fit.json",dict(day=day,previous=head,model=model,**LIMITS))
        packet = _open(source,day,ip)
        points = packet["points"]
        held = amplitude.freeze(points,model,streams,settings)
        seal = _pin(held)
        issued = save(day+".issue.json",dict(day=day,fit=fixed,parent=ip,seal=seal,
                                             forecasts=held,**LIMITS))
        parent,actual = _close(source,prices,day,cp,ip,packet)
        full = bool(points) and parent["full"]
        grids,queue[day] = amplitude.settle(points,held,seal,model,actual,full,parent["grids"])
        change = bool(model["active"] and rows and rows[-1]["active"]
                      and rows[-1]["version"]!=model["version"])
        row = dict(day=day,issue=issued,parent=cp,mature=mature,full=full,
                   changed=change,feedback=_pin(queue[day]),grids=grids,reason=parent["reason"],
                   alarm=phase_scale.monitor(day,alerts,grids["all"]),**model,**LIMITS)
        head = save(day+".close.json",row)
        rows.append(dict(row,receipt=head))
        part.append(rows[-1])
        month = day[:7]
        if i+1==len(pins) or sessions[i+1]["session_date"][:7]!=month:
            results = amplitude.stats(part)
            months[month] = save(month+".month.json",dict(month=month,head=head,**LIMITS,
                receipts=[[r["day"],r["receipt"]] for r in part],results=results))
            if on_month:
                on_month(month,months[month],decode(canonical(results)))
            part = []
    check(not part and len(months)==phase_scale.METHOD["months"] and model["active"],"AMP_END")
    state = dict(as_of=day,cap=model["through"],head=head,fit=model,history=history,queue=queue,
                 streams=depth_pair.serial(streams),alerts=alerts,requires_verified_history=True,
                 plan=pin,**LIMITS)
    _terminal(state,rows)
    result = dict(schema=amplitude.METHOD["schema"],plan=pin,head=head,months=months,
                  state=save("state.json",state),results=amplitude.summary(rows),
                  promotions=0,eliminations=0,**LIMITS)
    check(len(result["results"]["tests"])==24,"AMP_FAMILY")
    save("summary.json",result)
    finish()
    return result,rows


def run(*,refs,protocol,pin,output,on_month=None):
    result,_ = _walk(refs=refs,protocol=protocol,pin=pin,output=output,verify=False,on_month=on_month)
    return result


def restore(*,summary_pin,state_pin,**args):
    output = private_dir(args["output"])
    summary = decode(private_read(output/"summary.json",risk_reports._pin(summary_pin)))
    check(summary["state"]==risk_reports._pin(state_pin),"AMP_STATE_PIN")
    rebuilt,rows = _walk(verify=True,on_month=None,**args)
    check(canonical(summary)==canonical(rebuilt),"AMP_SUMMARY")
    state = decode(private_read(output/"state.json",state_pin))
    state["streams"] = _terminal(state,rows)
    return state,rows,rebuilt
