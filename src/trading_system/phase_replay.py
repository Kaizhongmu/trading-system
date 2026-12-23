"""Historical clock and evidence for HIST-27. No connector or execution capability."""
from . import depth_pair, phase_metrics as report, phase_scale as model, policy_replay as prior
from . import replay_candidate, replay_session, replay_terminal, risk_reports, run_policy
from .core import canonical, check, decode, digest
from .shadow_exchange import private_dir

LIMITS = dict(prior.LIMITS,independent=False)


def _context(plan,pin,parent,calendar,clock_pin,output):
    for name in ("source","prices"):
        d = private_dir(parent[name])
        check(d!=output and d not in output.parents and output not in d.parents,"PHASE_PRIVATE")
    for path in (plan,calendar,parent["protocol"],parent["review"]):
        check(output not in path.parents,"PHASE_FILES")
    doc = replay_candidate.read_locked(plan,risk_reports._pin(pin))
    settings = run_policy.overlay()
    fixed = {k:settings[k] for k in ("S22","T09","T14")}
    origin = {k:risk_reports._pin(doc["origin"][k]) for k in ("plan","summary","head","price","review")}
    prior._same(doc,dict(registered_at=doc["registered_at"],method=model.METHOD,origin=origin,
                         clock=risk_reports._pin(clock_pin),settings=fixed))
    market,days,_,_,index,head,price = prior.bound_index(
        parent,origin,doc["registered_at"],calendar,clock_pin)
    check(days[0]==model.METHOD["start"] and days[-1]==model.METHOD["end"]
          and len(days)==model.METHOD["days"] and fixed["S22"]["window_sessions"]==120
          and report.ARM==model.ARMS,"PHASE_SCOPE")
    return market,index["days"],head,price,origin,fixed,index["head"]


def _window(i,market,history):
    end = max(0,i+1-model.METHOD["lag"])
    expected = market[max(0,end-model.METHOD["window"]):end]
    check([r["day"] for r in history]==[r["session_date"] for r in expected],"PHASE_PREFIX")


def _terminal(state,rows):
    lag = model.METHOD["lag"]
    banks = replay_terminal.terminal(state,LIMITS,rows,lag,{"primary":set(map(str,model.STEPS))},120)
    last = rows[-1]
    prior._same(state["active"],model.fit(state["history"]))
    check(state["active"]["version"]==last["version"] and state["price"]==last["price"]
          and state["parent"]==last["parent"] and state["head"]==last["receipt"],"PHASE_TAIL")
    return banks


def _walk(*,plan,pin,parent,calendar,clock_pin,output,verify,on_month):
    output = private_dir(output)
    market,index,prior_head,price_head,origin,settings,end = _context(
        plan,pin,parent,calendar,clock_pin,output)
    check(verify or not any(output.iterdir()),"PHASE_OCCUPIED")
    save,finish = replay_session._pinned(output,verify)
    seed = head = save("origin.json",dict(pin=pin,clock=clock_pin,parent=origin,rule=model.rule(),**LIMITS))
    rows,months,part,history,queue = [],{},[],[],{}
    streams,alerts = {"primary":{}},{"base":[],"zero":[]}
    for i,(day,ip,cp) in enumerate(index):
        cap = index[i-2][0] if i>=2 else None
        ready = model.advance(i,market,queue,history,streams,settings)
        _window(i,market,history)
        state = model.fit(history)
        fit = save(day+".model.json",dict(day=day,cap=cap,previous=head,model=state,**LIMITS))
        price,parent_issue = prior._open(parent,day,cap,prior_head,price_head,ip)
        forecast = parent_issue["forecasts"]
        points = model.freeze(market[i],cap,forecast,state,streams,settings)
        seal = digest(canonical(points))
        ticket = save(day+".issue.json",dict(day=day,fit=fit,parent=price["bound_issue"],price=ip,
                      seal=seal,points=points,**LIMITS))
        prior_head,labels,full,reason = prior._close(parent,day,ip,cp,price,parent_issue)
        price_head = cp
        observed,queue[day] = model.settle(day,forecast,points,seal,state,labels,full)
        grids = report.grade(points,observed)
        before = rows[-1] if rows else None
        changed = bool(state["active"] and before and before["active"] and before["version"]!=state["version"])
        updated = bool(changed and before["scale"]!=digest(canonical(state["table"])))
        exposure = [0]*9
        for p in points:
            exposure[p["cell"]] += 1
        row = dict(day=day,cap=cap,issue=ticket,price=cp,parent=prior_head,feedback=digest(canonical(queue[day])),
                   n=state["n"],active=state["active"],version=state["version"],changed=changed,
                   scale=digest(canonical(state["table"])) if state["active"] else None,table_update=updated,
                   matured=ready,full=full,reason=reason,reference=state["ref"] is not None,
                   exposure=exposure,alarms=model.monitor(day,alerts,grids["all"]),grids=grids,**LIMITS)
        head = save(day+".close.json",row)
        row = dict(row,receipt=head)
        rows.append(row)
        part.append(row)
        key = day[:7]
        if i+1==len(index) or index[i+1][0][:7]!=key:
            totals = report.summary(part)
            months[key] = save(key+".month.json",dict(month=key,head=head,days=[[r["day"],r["receipt"]]
                  for r in part],results=totals,**LIMITS))
            if on_month:
                on_month(key,months[key],decode(canonical(totals)))
            part = []
    check(not part and len(months)==model.METHOD["months"] and prior_head==origin["head"]
          and price_head==end and rows[-1]["active"],"PHASE_END")
    terminal = dict(pin=pin,head=head,parent=prior_head,price=price_head,as_of=day,cap=cap,history=history,
                   queue=queue,streams=depth_pair.serial(streams),active=state,alarms=alerts,
                   requires_verified_history=True,**LIMITS)
    _terminal(terminal,rows)
    result = dict(schema=model.METHOD["schema"],pin=pin,head=head,seed=seed,months=months,
                 state=save("state.json",terminal),results=report.summary(rows),
                 tests=report.inference(rows),promotions=0,eliminations=0,**LIMITS)
    check(len(result["tests"]["tests"])==28 and result["tests"]["primary"]==model.METHOD["primary"],
          "PHASE_FAMILY")
    save("summary.json",result)
    finish()
    return decode(canonical(result)),rows


def run(*,plan,pin,parent,calendar,clock_pin,output,on_month=None):
    """One new private output directory. The optional observer sees aggregate completed months only."""
    report,_ = _walk(plan=plan,pin=pin,parent=parent,calendar=calendar,clock_pin=clock_pin,
                     output=output,verify=False,on_month=on_month)
    return report


def restore(*,summary_pin,state_pin,**args):
    """All consumers reverify the original source prefix, including both terminal pending dates."""
    output = private_dir(args["output"])
    summary = prior._read(output/"summary.json",summary_pin)
    check(summary["state"]==risk_reports._pin(state_pin),"PHASE_STATE_PIN")
    rebuilt,rows = _walk(verify=True,on_month=None,**args)
    prior._same(summary,rebuilt)
    state = prior._read(output/"state.json",state_pin)
    state["streams"] = _terminal(state,rows)
    return state,rows,rebuilt
