"""Replay registered point alternatives on the established, sealed pricing clock."""
from . import center_study as model, depth_pair, late_state, policy_replay as prior
from . import replay_candidate, replay_session, replay_terminal, risk_reports, run_policy
from .core import canonical, check, decode, digest
from .shadow_exchange import private_dir


LIMITS = dict(prior.LIMITS,independent=False)


def _context(protocol,pin,parent,calendar,clock_pin,output):
    for key in ("source","prices"):
        src = private_dir(parent[key])
        check(output!=src and output not in src.parents and src not in output.parents,"CENTER_PRIVATE")
    for path in (protocol,calendar,parent["protocol"],parent["review"]):
        check(output not in path.parents,"CENTER_PLAN")
    doc = replay_candidate.read_locked(protocol,risk_reports._pin(pin))
    origin = {k:risk_reports._pin(doc["origin"][k]) for k in ("plan","summary","head","price","review")}
    settings = run_policy.overlay()
    fixed = {k:settings[k] for k in ("S22","T09","T14")}
    prior._same(doc,dict(schema=model.METHOD["schema"],registered_at=doc["registered_at"],method=model.METHOD,
                 origin=origin,clock=risk_reports._pin(clock_pin),settings=fixed,**LIMITS))
    market,days,_,_,index,head,price = prior.bound_index(parent,origin,doc["registered_at"],calendar,clock_pin)
    check([days[0],days[-1]]==model.METHOD["dates"] and len(days)==model.METHOD["days"]
          and fixed["S22"]["window_sessions"]==model.METHOD["interval_window"],"CENTER_CALENDAR")
    return market,index["days"],head,price,origin,fixed,index["head"]


def _result(pin,first,head,state,months,rows):
    check(len(rows)==model.METHOD["days"] and len(months)==model.METHOD["months"],"CENTER_END")
    return dict(schema=model.METHOD["schema"],pin=pin,origin=first,head=head,state=state,months=months,
                primary=model.METHOD["primary"],promotions=0,eliminations=0,results=model.summary(rows),
                tests=model.review(rows),**LIMITS)


def _bank():
    return {k:[] for k in ("center_zero","center_old","clock_center")}


def run(*,protocol,pin,parent,calendar,clock_pin,output,verify=False,on_month=None):
    folder = private_dir(output)
    market,index,previous,price_head,origin,settings,price_end = _context(protocol,pin,parent,calendar,clock_pin,folder)
    save,finish = replay_session._pinned(folder,verify)
    first = head = save("origin.json",dict(pin=pin,clock=clock_pin,parent=origin,rule=model.identity(),**LIMITS))
    history,queue,rows,months,part,alerts = [],{},[],{},[],_bank()
    streams = {k:{} for k in model.BANDS}
    for i,(day,ip,cp) in enumerate(index):
        cap = index[i-2][0] if i>=2 else None
        ready = model.roll(i,market,queue,history,streams,settings)
        fit = model.fit(history)
        due = save(day+".model.json",dict(previous=head,day=day,model=fit,cap=cap,**LIMITS))
        prices,issued = prior._open(parent,day,cap,previous,price_head,ip)
        base = issued["forecasts"]
        points = model.freeze(market[i],cap,base,fit,streams,settings)
        seal = digest(canonical(points))
        ticket = save(day+".issue.json",dict(day=day,fit=due,parent=prices["bound_issue"],price=ip,
                      seal=seal,forecasts=points,**LIMITS))
        previous,labels,full,reason = prior._close(parent,day,ip,cp,prices,issued)
        price_head = cp
        scored,queue[day] = model.settle(day,base,points,seal,fit,labels,full)
        alarms = model.diagnose(day,alerts,scored["grids"]["all"])
        changed = bool(rows and rows[-1]["active"] and fit["active"] and rows[-1]["version"]!=fit["version"])
        row = dict(day=day,cap=cap,issue=ticket,price=cp,parent=previous,feedback=digest(canonical(queue[day])),
                   n=fit["n"],active=fit["active"],params=fit["params"],version=fit["version"],changed=changed,
                   matured=ready,issued=len(points),full=full,alarms=alarms,reason=reason,**scored,**LIMITS)
        head = save(day+".close.json",row)
        row = dict(row,receipt=head)
        rows.append(row)
        part.append(row)
        key = day[:7]
        if i+1==len(index) or index[i+1][0][:7]!=key:
            stats = model.summary(part)
            months[key] = save(key+".month.json",dict(month=key,head=head,rows=part,results=stats))
            part = []
            if on_month:
                on_month(key,months[key],stats)
    check(not part and previous==origin["head"] and price_head==price_end and
          sorted(queue)==[x["day"] for x in rows[-2:]],"CENTER_SOURCE")
    state = save("state.json",dict(pin=pin,head=head,parent=previous,price=price_head,as_of=rows[-1]["day"],
                 cap=rows[-1]["cap"],history=history,queue=queue,streams=depth_pair.serial(streams),active=fit,
                 alarms=alerts,requires_verified_history=True,**LIMITS))
    result = _result(pin,first,head,state,months,rows)
    save("summary.json",result)
    finish()
    return decode(canonical(result))


def _mature(rows,index):
    """Fit for session index. Accept either the full ledger or its sealed pre-open prefix."""
    check(type(index) is int and 0<=index<=len(rows),"CENTER_PREFIX")
    end = max(0,index+1-model.METHOD["lag"])
    return rows[max(0,end-model.METHOD["window"]):end]


def _terminal(state,rows):
    steps = set(map(str,model.STEPS))
    lag = model.METHOD["lag"]
    banks = replay_terminal.terminal(state,LIMITS,rows,lag,{name:steps for name in model.BANDS},
                                     model.METHOD["interval_window"])
    dates = _mature(rows,len(rows)-1)
    prior._same([[d["day"],d["full"]] for d in dates],
                [[v["day"],v["moments"] is not None] for v in state["history"]])
    prior._same(state["active"],model.fit(state["history"]))
    check(state["active"]["version"]==rows[-1]["version"] and state["price"]==rows[-1]["price"] and
          state["parent"]==rows[-1]["parent"],"CENTER_TAIL")
    return banks


def restore(*,summary_pin,**args):
    original = prior._read(args["output"]/"summary.json",summary_pin)
    report = run(**args,verify=True)
    prior._same(original,report)
    state = prior._read(args["output"]/"state.json",report["state"])
    state["streams"] = late_state._decode(state["streams"])
    prior._same(state["active"],model.fit(state["history"]))
    return state

def read_results(source,summary_pin,*,state_pin):
    """Read sealed local outcomes after the external caller has checked its restore witness."""
    root = private_dir(source)
    remaining = {p.name for p in root.iterdir()}
    def read(name,pin):
        check(name in remaining,"CENTER_FILES")
        remaining.remove(name)
        return prior._read(root/name,pin)
    doc = read("summary.json",summary_pin)
    # This study stores aggregate outcomes, not per-tick realizations. The terminal
    # value is authenticated independently by the earlier full restore receipt.
    check(doc["state"]==risk_reports._pin(state_pin),"CENTER_STATE_WITNESS")
    first = head = doc["origin"]
    origin = read("origin.json",first)
    ancestry = {k:risk_reports._pin(origin["parent"][k]) for k in ("plan","summary","head","price","review")}
    prior._same(origin,dict(pin=risk_reports._pin(doc["pin"]),clock=risk_reports._pin(origin["clock"]),
                           parent=ancestry,rule=model.identity(),**LIMITS))
    days,short = risk_reports._calendar()
    rows,alarms = [],_bank()
    for key in sorted({d[:7] for d in days}):
        packet = read(key+".month.json",doc["months"][key])
        part = packet["rows"]
        check([r["day"] for r in part]==[d for d in days if d[:7]==key],"CENTER_MONTH")
        for row in part:
            day = row["day"]
            close = read(day+".close.json",row["receipt"])
            prior._same(row,dict(close,receipt=row["receipt"]))
            ticket = read(day+".issue.json",row["issue"])
            due = read(day+".model.json",ticket["fit"])
            for record in (row,ticket,due):
                replay_terminal.limits(record,LIMITS)
            for record in (row,ticket):
                risk_reports._pin(record["parent"])
                risk_reports._pin(record["price"])
            fit = due["model"]
            history = _mature(rows,len(rows))
            cap = history[-1]["day"] if history else None
            active = sum(r["full"] for r in history)>=model.METHOD["minimum"]
            params = fit["params"]
            changed = bool(rows and rows[-1]["active"] and active and fit["version"]!=rows[-1]["version"])
            expect = dict(n=sum(r["full"] for r in history),active=active,params=params,
                          version=digest(canonical(params)) if active else None)
            prior._same(fit,dict(expect,rule=model.identity(),through=cap,
                                 oldest=history[0]["day"] if history else None))
            prior._same({k:row[k] for k in expect},expect)
            points = ticket["forecasts"]
            check(ticket["day"]==due["day"]==day and due["previous"]==head and due["cap"]==row["cap"]==cap
                  and (params is not None)==active and row["changed"] is changed and type(row["full"]) is bool
                  and row["matured"] is bool(history and history[-1]["full"]) and
                  ticket["seal"]==digest(canonical(points)) and row["issued"]==len(points)
                  and (not points or (active and day not in short)),"CENTER_CHAIN")
            steps = [p[0] for p in points]
            missing = row["missing"]
            check(steps==list(model.STEPS[:len(steps)]) and missing==sorted(set(missing)) and set(missing)<=set(steps)
                  and (not row["full"] or not active or (not missing and len(steps)==len(model.STEPS))),
                  "CENTER_SAMPLE")
            for j,(step,sigma,mu,bands) in enumerate(points):
                prior._same(mu,model.means(mu["old"],sigma,model.TIMES[j],params))
                check(type(step) is int and set(bands)==set(model.BANDS),"CENTER_ISSUED")
            for grid,choices in (("all",steps),("six",steps[::3])):
                stats = row["grids"][grid]
                check(stats["n"]==len(set(choices)-set(missing)) and set(stats["side"])==set(model.NAMES)
                      and set(stats["bands"])==set(model.BANDS),"CENTER_GRID")
            prior._same(row["alarms"],model.diagnose(day,alarms,row["grids"]["all"]))
            head = row["receipt"]
            rows.append(row)
        prior._same(packet,dict(month=key,head=head,rows=part,results=model.summary(part)))
    tail = read("state.json",doc["state"])
    check(not remaining and tail["head"]==head and tail["pin"]==doc["pin"]
          and tail["parent"]==ancestry["head"],"CENTER_STATE")
    prior._same(tail["alarms"],alarms)
    _terminal(tail,rows)
    prior._same(doc,_result(doc["pin"],first,head,doc["state"],doc["months"],rows))
    return doc,rows
