"""Chronological policy-window training on external, signed HIST-20 forecast pairs."""
from . import depth_pair, early_archive, late_state, learning, policy_calendar
from . import policy_windows as w, replay_candidate, replay_session, risk_bands, risk_reports
from . import replay_terminal, run_policy, scheduled_risk, training
from .core import canonical, check, decode, digest, instant
from .shadow_exchange import private_dir, private_read, timestamp

LIMITS = dict(orders=False,eligible=False,day_credit=0,production=False,holdout_access=False)


def _read(path,pin):
    return decode(private_read(path,risk_reports._pin(pin)))


def _same(a,b):
    check(canonical(a)==canonical(b),"POLICY_EVIDENCE")


def _context(protocol,pin,parent,calendar,clock_pin,source,documents,output):
    for folder in (parent["source"],parent["prices"],documents):
        root = private_dir(folder)
        check(output!=root and output not in root.parents and root not in output.parents,"POLICY_FOLDER")
    for path in (protocol,calendar,source,parent["protocol"],parent["review"]):
        check(output not in path.parents,"POLICY_FILE")
    doc = replay_candidate.read_locked(protocol,risk_reports._pin(pin))
    settings = run_policy.overlay()
    origin = {k:risk_reports._pin(doc["origin"][k]) for k in ("plan","summary","price","head","review")}
    expected = dict(schema="HIST-22",registered_at=doc["registered_at"],method=w.METHOD,origin=origin,
               rule=learning._rule_key(dict(formula=scheduled_risk.FORMULA,thresholds=scheduled_risk.LEVELS)),
               source=risk_reports._pin(doc["source"]),settings={k:settings[k] for k in ("S22","T09","T14")},
               advance_only=False,**LIMITS)
    _same(doc,expected)
    market,days,short,timeline,order,initial,first_price = bound_index(
        parent,origin,doc["registered_at"],calendar,clock_pin)
    calendar_map = policy_calendar.load(source=source,source_pin=doc["source"],documents=documents,
                    registered_at=doc["registered_at"],market=market)
    check(sorted(k for k,v in calendar_map.items() if v["status"]=="quarantine")==[w.METHOD["exception"]]
          and sum(v["status"]=="scheduled" for v in calendar_map.values())==w.METHOD["events"]
          and set(calendar_map)<=set(days)-short,"POLICY_ANNOUNCEMENTS")
    return doc,market,timeline,order["days"],calendar_map,initial,first_price

def bound_index(parent,origin,registered_at,calendar,clock_pin):
    """Read price commitments and acquisition clock only. Never read a subsequent label."""
    witness = _read(parent["review"],origin["review"])
    check(witness["audit"]=="HIST-20_FULL_REPLAY" and witness["passed"] is witness["verified_prices"] is True
          and witness["orders"] is witness["production"] is witness["eligible"] is False
          and late_state.no_credit(witness)
          and instant(witness["checked"])<=instant(registered_at)<=instant(timestamp())
          and all(witness[k]==origin[k] for k in ("summary","head","price","plan")),"POLICY_PARENT")
    plan = replay_candidate.read_locked(parent["protocol"],origin["plan"])
    check(plan["schema"]=="HIST-20" and canonical(plan["method"])==canonical(risk_bands.METHOD)
          and instant(plan["registered_at"])<=instant(witness["checked"]),"POLICY_PARENT_METHOD")
    days,short = risk_reports._calendar()
    grid = _read(calendar,clock_pin)
    market = grid["dates"]
    timeline = list(early_archive._timeline(market,days))
    _same(grid,dict(clock=digest(canonical(timeline)),dates=market,source=origin["plan"],day_credit=0))
    check([s["session_date"] for s in market]==days and digest(canonical(days))==plan["dates"]
          and all(s["session_type"]==("early_close" if s["session_date"] in short else "regular")
                  for s in market),"POLICY_DAYS")
    # Only source dates, parent anchors and the price hash index. No monthly scores or end-state forecasts.
    first = dict(pin=origin["plan"],clock=grid["clock"],inputs=[v for _,v in sorted(plan["dependencies"].items())],
                 learning=risk_bands.idea(),empty=True,day_credit=0)
    initial = digest(canonical(first))
    _same(_read(parent["source"]/"origin.json",initial),first)
    base = dict(pin=origin["plan"],mode="history",eligible=False,day_credit=0)
    first_price = digest(canonical(base))
    _same(_read(parent["prices"]/"origin.json",first_price),base)
    order = _read(parent["prices"]/"summary.json",origin["price"])
    check(order["pin"]==origin["plan"] and order["history"]==origin["summary"]
          and order["replay_only"] is True and order["orders"] is False and late_state.no_credit(order)
          and [row[0] for row in order["days"]]==days and order["days"][-1][2]==order["head"],"POLICY_INDEX")
    return market,days,short,timeline,order,initial,first_price


def _open(parent,day,cutoff,prior,price_prior,start_pin):
    price = _read(parent["prices"]/(day+".issue.json"),start_pin)
    issue = _read(parent["source"]/(day+".issue.json"),price["bound_issue"])
    check(price["day"]==issue["day"]==day and price["previous"]==price_prior and issue["previous"]==prior
          and issue["cutoff"]==cutoff and issue["version"]==price["version"]
          and issue["orders"] is issue["eligible"] is False and late_state.no_credit(issue),"POLICY_OPEN")
    risk_bands._frozen(issue["model"])
    entries,values = issue["forecasts"],price["rows"]
    check(len(entries)==(len(values) if issue["model"]["active"] else 0)
          and [x[0] for x in values]==list(risk_bands.SLOTS[:len(values)]),"POLICY_FORECAST_GRID")
    for entry,raw in zip(entries,values):
        step,start,end,joint,current,zero,_ = raw
        j = risk_bands.bucket(dict(sides=dict(joint=joint,current=current)))
        sig = joint[1]*issue["model"]["multipliers"][j]
        check(entry["step"]==step and instant(entry["start"])==instant(start)
              and instant(entry["end"])==instant(end) and type(entry["group"]) is int
              and j==entry["group"],"POLICY_POINT")
        _same(entry["sides"],{"with":[joint[0],sig],"without":joint,"matched":[0.,sig],"zero":zero})
    return price,issue


def _close(parent,day,start_pin,end_pin,price,issue):
    price_close = _read(parent["prices"]/(day+".close.json"),end_pin)
    proof = price_close["bound_close"]
    close = _read(parent["source"]/(day+".close.json"),proof)
    outcome = _read(parent["source"]/(day+".outcome.json"),close["outcome"])
    check(outcome["day"]==close["day"]==price_close["day"]==day
          and close["issue"]==outcome["issue"]==price["bound_issue"] and price_close["issue"]==start_pin
          and close["eligible"] is False and late_state.no_credit(close),"POLICY_CLOSE")
    actual = price_close["actual_bps"]
    points = issue["forecasts"]
    check(len(actual)==len(price["rows"]) and len(points)==close["issued"],"POLICY_TARGETS")
    expected = {p["step"]:y for p,y in zip(points,actual) if y is not None}
    labels = {r["step"]:r for r in outcome["actual"]}
    check(len(labels)==len(outcome["actual"])==len(expected),"POLICY_TARGET_GRID")
    _same({str(k):v for k,v in expected.items()},{str(k):r["y"] for k,r in labels.items()})
    _same([p["step"] for p,y in zip(points,actual) if y is None],outcome["missing"])
    full = close["market_gap"] is None and close["regular"] is True and bool(points)
    check(not full or len(expected)==len(risk_bands.SLOTS),"POLICY_FULL")
    return proof,labels,full,close["reason"]


def _result(origin,pin,head,months,state,rows):
    return dict(schema="HIST-22",origin=origin,pin=pin,head=head,state=state,months=months,
                primary=w.METHOD["primary"],independent=False,promotions=0,eliminations=0,
                results=w.summary(rows),tests=w.inference(rows),**LIMITS)


def run(*,protocol,pin,parent,calendar,clock_pin,source,documents,output,verify=False,on_month=None):
    folder = private_dir(output)
    args = _context(protocol,pin,parent,calendar,clock_pin,source,documents,folder)
    doc,market,timeline,index,dates,prior,price_prior = args
    save,finish = replay_session._pinned(folder,verify)
    settings = doc["settings"]
    head = origin = save("origin.json",dict(pin=pin,clock_pin=clock_pin,**LIMITS))
    streams = {k:{} for k in w.TRACK}
    previous,pending,history,rows,part,months,diagnostics = None,{},[],[],[],{},[]
    for i,(day,ip,cp) in enumerate(index):
        session = market[i]
        cap = index[i-2][0] if i>=2 else None
        entry = dates.get(day)
        status = entry["status"] if entry else "ordinary"
        # This record is made before any forecast or label for that session is opened.
        calendar_ticket = save(day+".night.json",dict(day=day,previous=head,clock=timeline[i]["checkpoints"],
                               cycles=timeline[i]["agent12"],status=status,notice=entry,**LIMITS))
        matured = w.release(i,market,pending,history,streams,settings)
        price,issue = _open(parent,day,cap,prior,price_prior,ip)
        held = w.freeze(session,status,issue["forecasts"],history,streams,settings)
        seal = digest(canonical(held))
        frozen = save(day+".issue.json",dict(day=day,night=calendar_ticket,parent=price["bound_issue"],
                      price=ip,cap=cap,seal=seal,forecast=held,**LIMITS))
        prior,labels,full,reason = _close(parent,day,ip,cp,price,issue)
        price_prior = cp
        marks,feedback = w.close(held,seal,issue["forecasts"],labels,full)
        pending[day] = feedback
        model = held["model"]
        changed = bool(previous and previous["scale"]!=model["scale"])
        if status=="scheduled" and marks["grades"]:
            diagnostics.append((day,w.difference(marks["grades"])))
            diagnostics = diagnostics[-10:]
        alert = bool(status=="scheduled" and marks["grades"] and
                     training.shadow_deterioration(diagnostics)["shadow_alert"])
        row = dict(day=day,cap=cap,issue=frozen,parent=prior,price=cp,feedback=digest(canonical(feedback)),
                   status=status,reason=reason,matured=matured,changed=changed,active=model["active"],
                   version=model["version"],n=model["n"],through=model["through"],scale=model["scale"],
                   issued=len(held["points"]),alarm=alert,complete=full,**marks,**LIMITS)
        head = save(day+".close.json",row)
        previous = model
        row = dict(row,receipt=head)
        rows.append(row)
        part.append(row)
        key = day[:7]
        if i+1==len(index) or index[i+1][0][:7]!=key:
            totals = w.summary(part)
            months[key] = save(key+".month.json",dict(month=key,head=head,rows=part,results=totals))
            part = []
            if on_month:
                on_month(key,months[key],totals)
    check(prior==doc["origin"]["head"] and len(rows)==w.METHOD["days"] and len(months)==116
          and sorted(pending)==[r[0] for r in index[-2:]] and not part,"POLICY_END")
    state = save("state.json",dict(pin=pin,head=head,as_of=rows[-1]["day"],cap=rows[-1]["cap"],active=previous,
                 history=history,queue=pending,streams=depth_pair.serial(streams),alerts=diagnostics,
                 requires_verified_history=True,**LIMITS))
    final = _result(origin,pin,head,months,state,rows)
    save("summary.json",final)
    finish()
    return decode(canonical(final))


def restore(*,summary_pin,**args):
    original = _read(args["output"]/"summary.json",summary_pin)
    report = run(**args,verify=True)
    _same(original,report)
    state = _read(args["output"]/"state.json",report["state"])
    _same(state["active"],w.fit(state["history"]))
    state["streams"] = late_state._decode(state["streams"])
    return state

def _validate_terminal(state,rows):
    keys = set(map(str,risk_bands.SLOTS[117:120]))
    replay_terminal.terminal(state,LIMITS,rows,w.METHOD["lag"],{name:keys for name in w.TRACK},120)
    complete = [r["day"] for r in rows[:-w.METHOD["lag"]] if r["status"]=="scheduled"
                and r["complete"] and r["grades"]]
    check([r["day"] for r in state["history"]]==complete[-w.METHOD["max_events"]:],"POLICY_HISTORY")
    _same(state["active"],w.fit(state["history"]))


class _Recovered:
    """S78. Reconstruct the internal calibration path from the two daily records already read."""
    def __init__(self):
        self.history,self.queue = [],{}
        self.streams = {k:{} for k in w.TRACK}
        self.settings = run_policy.overlay()

    def append(self,forecast,row):
        from statistics import fmean
        cap = row["cap"]
        due = self.queue.pop(cap) if cap is not None else None
        if due:
            for step,labels in due["feedback"].items():
                for name,label in labels.items():
                    stream = depth_pair._stream(self.streams,name,step)
                    replay_session._feedback(stream,label["hits"],label,self.settings)
            if due["energy"] is not None:
                self.history.append(dict(day=cap,energy=due["energy"]))
                del self.history[:-w.METHOD["max_events"]]
        check(row["matured"] is bool(due and due["energy"] is not None)
              and type(row["complete"]) is bool,"POLICY_MATURITY")
        _same(forecast["model"],w.fit(self.history))
        labels = {g["step"]:g for g in row["grades"]}
        update,energy = {},[]
        for p in forecast["points"]:
            k = p["step"]
            g = labels.get(k)
            for name in w.TRACK:
                mu,sigma = p["sides"][name]
                band = scheduled_risk._interval(self.streams,name,k,mu,sigma,self.settings)
                _same(p["bands"][name],band)
                if g is None:
                    continue
                actual = g["y"]
                recalculated = scheduled_risk._metrics(actual,mu,sigma,band)
                _same(g["sides"][name],recalculated)
                if row["complete"]:
                    error = (actual-mu)/sigma
                    update.setdefault(str(k),{})[name] = dict(error_bps=error,hits=recalculated["hits"])
                    if name=="control":
                        energy.append(min(w.METHOD["clip"],error**2))
        scheduled = row["status"]=="scheduled"
        check(not update or len(energy)==len(update)==3,"POLICY_FEEDBACK_SIZE")
        feedback = dict(day=row["day"],scheduled=scheduled,feedback=update,
                        energy=fmean(energy) if scheduled and energy else None)
        check(digest(canonical(feedback))==row["feedback"],"POLICY_FEEDBACK_COMMITMENT")
        self.queue[row["day"]] = feedback

    def match(self,state):
        _same(state["streams"],depth_pair.serial(self.streams))
        _same(state["history"],self.history)
        _same(state["queue"],self.queue)


def read_results(source,summary_pin):
    """Only for reporting after restore. Bind to caller's sealed run, not a mutable filename."""
    root = private_dir(source)
    remaining = {p.name for p in root.iterdir()}
    def read(name,pin):
        check(name in remaining,"POLICY_FILE_SET")
        remaining.remove(name)
        return _read(root/name,pin)
    report = read("summary.json",summary_pin)
    head = report["origin"]
    first = read("origin.json",head)
    _same(first,dict(pin=report["pin"],clock_pin=risk_reports._pin(first["clock_pin"]),**LIMITS))
    days,short = risk_reports._calendar()
    rows = []
    recovered = _Recovered()
    for m in sorted({d[:7] for d in days}):
        packet = read(m+".month.json",report["months"][m])
        part = packet["rows"]
        check([r["day"] for r in part]==[d for d in days if d[:7]==m],"POLICY_MONTH")
        for row in part:
            day = row["day"]
            cap = days[len(rows)-2] if len(rows)>=2 else None
            close = read(day+".close.json",row["receipt"])
            _same(row,dict(close,receipt=row["receipt"]))
            issue = read(day+".issue.json",row["issue"])
            night = read(day+".night.json",issue["night"])
            f = issue["forecast"]
            for record in (night,issue,close):
                _same({k:record[k] for k in LIMITS},LIMITS)
            check(night["day"]==issue["day"]==f["day"]==day and night["previous"]==head
                  and night["status"]==f["status"]==row["status"]
                  and row["status"] in ("ordinary","scheduled","quarantine")
                  and (row["status"]=="quarantine")==(day==w.METHOD["exception"])
                  and row["cap"]==issue["cap"]==cap and digest(canonical(f))==issue["seal"]
                  and (not row["through"] or cap and row["through"]<=cap)
                  and (day not in short or not row["issued"]),"POLICY_RECEIPT")
            _same([f["model"][k] for k in ("version","n","active","through","scale")],
                  [row[k] for k in ("version","n","active","through","scale")])
            steps = [p["step"] for p in f["points"]]
            check(len(steps)==row["issued"] and steps==sorted(set(steps))
                  and steps==sorted([p["step"] for p in row["grades"]]+row["missing"]),
                  "POLICY_OBSERVED")
            recovered.append(f,row)
            head = row["receipt"]
            rows.append(row)
        _same(packet,dict(month=m,rows=part,results=w.summary(part),head=head))
    tail = read("state.json",report["state"])
    check(not remaining and sorted(tail["queue"])==days[-2:] and tail["head"]==head
          and tail["as_of"]==days[-1] and tail["cap"]==days[-3] and tail["pin"]==report["pin"]
          and tail["active"]["version"]==rows[-1]["version"],"POLICY_TAIL")
    _validate_terminal(tail,rows)
    recovered.match(tail)
    _same({k:tail[k] for k in LIMITS},LIMITS)
    _same(report,_result(report["origin"],report["pin"],head,report["months"],report["state"],rows))
    return report,rows
