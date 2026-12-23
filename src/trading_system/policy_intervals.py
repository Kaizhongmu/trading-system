"""Event-conditional ACI research, isolated from the parent likelihood and all live counts."""
from statistics import fmean

from . import depth_pair, late_factor, late_state, policy_replay as parent, policy_windows as window
from . import replay_candidate, replay_session, replay_terminal, risk_bands, risk_reports, scheduled_risk, slots, training
from .core import canonical, check, decode, digest, instant
from .shadow_exchange import private_dir, private_read, timestamp


METHOD = dict(
    schema="HIST-23",
    parent="HIST-22",
    start="2017-01-03",
    end="2026-08-27",
    days=2426,
    months=116,
    events=76,
    scope="Reused development only. Preannounced 14:00 ET window, scheduled only. No new point forecast or density. Retain parent adaptive unconditional ACI and both original means.",
    grids=["13:56","13:58","14:00"],
    arms=["control","adaptive"],
    reference="adaptive",
    window=40,
    lag=2,
    iv_off=1.1,
    gamma=0.005,
    calibration="Only previous full and fully labelled scheduled events, at most T-2. Per arm per aligned step absolute standardized error, chronological ACI feedback after maturity. Only issue if full 40 earlier usable events. Non-scheduled, absent, partial never train. Observed labels on partial days count in scoring.",
    score="Interval score width + 2/(1-target) times distance outside. Lower is better. Same grids with valid labels and all three bands, equal weight per day for paired comparison. Report misses above/below, interval width and empirical coverage. No pooling with warm-up.",
    primary="control_90",
    tests=["control_90","adaptive_90","control_80","adaptive_80"],
    inference="One-sided baseline minus conditional interval score by day, BY over four. S34 minimum 60 active paired days, exploratory use only; no publication credit or selection. No update of g, h, direction, beta, unchanged log score and MAE.",
    orders=False,
    eligible=False,
    production=False,
    independent=False,
    day_credit=0,
    holdout_access=False,
)

LIMITS = dict(parent.LIMITS, independent=False)
TRACK = ("reference","control","adaptive")
LEVELS = ("80","90")


def prepare(source,summary_pin):
    """Offline verification pass. Only the immutable index of commitments reaches the clock."""
    doc,rows = parent.read_results(source,summary_pin)
    pins = [[r["day"],parent._read(source/(r["day"]+".issue.json"),r["issue"])["night"],
             r["issue"],r["receipt"]] for r in rows]
    return dict(plan=doc["pin"],summary=summary_pin,head=doc["head"],days=pins,**LIMITS)


def _context(plan,pin,prior,review,index,index_pin,calendar,source,output):
    root = private_dir(source)
    check(output!=root and output not in root.parents and root not in output.parents
          and all(output not in file.parents for file in (plan,prior,review,index,calendar)),"EVENT_DIRECTORY")
    doc = replay_candidate.read_locked(plan,risk_reports._pin(pin))
    origin = {k:risk_reports._pin(doc["origin"][k]) for k in ("plan","proof","clock","summary","state","head")}
    parent._same(doc,dict(schema="HIST-23",registered_at=doc["registered_at"],method=METHOD,origin=origin,**LIMITS))
    old = replay_candidate.read_locked(prior,origin["plan"])
    proof = parent._read(review,origin["proof"])
    parent._same({k:proof[k] for k in LIMITS},LIMITS)
    parent._same({k:old[k] for k in parent.LIMITS},parent.LIMITS)
    parent._same(old["method"],window.METHOD)
    check(proof["schema"]==old["schema"]==METHOD["parent"] and proof["verified"] is True
          and proof["days"]==proof["checks"]["preseal"]==METHOD["days"] and proof["files"]==7397
          and proof["checks"]["denied"]==proof["checks"]["postprefix_reads"]==proof["checks"]["raw_tape_reads"]==0
          and proof["checks"]["checks"]==8*METHOD["days"]
          and instant(old["registered_at"])<=instant(proof["checked"])<=instant(doc["registered_at"])<=instant(timestamp())
          and all(proof[k]==v for k,v in origin.items() if k!="proof"),"EVENT_ORIGIN")
    settings = dict(old["settings"],S22=dict(old["settings"]["S22"],window_sessions=METHOD["window"]))
    check(settings["T09"]["iv_off_width"]==METHOD["iv_off"] and settings["T14"]["aci_gamma"]==METHOD["gamma"],
          "EVENT_SETTINGS")
    days,short = risk_reports._calendar()
    grid = parent._read(calendar,origin["clock"])["dates"]
    rows = parent._read(index,index_pin)
    entries = rows["days"]
    parent._same(rows,dict(plan=origin["plan"],summary=origin["summary"],head=origin["head"],days=entries,**LIMITS))
    check(days==[r["session_date"] for r in grid]==[r[0] for r in entries] and
          all(len(r)==4 and all(risk_reports._pin(v) for v in r[1:]) for r in entries)
          and entries[-1][-1]==origin["head"] and len(days)==METHOD["days"]
          and (days[0],days[-1],days[-3])==(METHOD["start"],proof["last"],proof["through"])
          and all((s["session_date"] in short)==(s["session_type"]=="early_close") for s in grid),
          "EVENT_INDEX")
    return origin,grid,entries,settings


def _version(history,streams):
    n = len(history)
    active = n>=METHOD["window"]
    model = dict(n=n,active=active,through=history[-1] if n else None,
                 dates=digest(canonical(history)),aci=digest(canonical(depth_pair.serial(streams))))
    return dict(model,version=digest(canonical(model)))


def release(i,market,pending,history,streams,settings):
    lag = METHOD["lag"]
    check(sorted(pending)==[s["session_date"] for s in market[max(0,i-lag):i]],"EVENT_QUEUE")
    if i<lag:
        return False
    old = market[i-lag]
    training._check_fit(instant(old["close_at"]),instant(market[i]["open_at"]))
    day = old["session_date"]
    row = pending.pop(day)
    if row is None:
        return False
    check(row["day"]==day and old["session_type"]=="regular" and row["scheduled"] is row["full"] is True
          and (not history or day>history[-1]) and set(row["steps"])==set(map(str,window.statement(old))),
          "EVENT_FEEDBACK")
    for step,arms in row["steps"].items():
        check(set(arms)==set(METHOD["arms"]),"EVENT_ARMS")
        for name,label in arms.items():
            state = depth_pair._stream(streams,name,step)
            check(len(state["errors"])==min(len(history),METHOD["window"])
                  and (label["hits"] is None)==(row["active"] is False)
                  and late_factor.finite(label["error_bps"]),"EVENT_BANK")
            replay_session._feedback(state,label["hits"],label,settings)
    history.append(day)
    return True


def freeze(session,cap,forecast,history,streams,settings):
    """No outcome argument. No access to any close file here."""
    status = forecast["status"]
    check(status in ("ordinary","scheduled","quarantine") and session["session_date"]==forecast["day"]
          and (not history or cap is not None and history[-1]<=cap<session["previous_session"]),
          "EVENT_CAP")
    model = _version(history,streams)
    points = []
    if status=="scheduled":
        grid = window.statement(session)
        check(len(grid)==3 and [p["step"] for p in forecast["points"]]==list(grid)[:len(forecast["points"])],
              "EVENT_STEPS")
        for p in forecast["points"]:
            step = p["step"]
            parent._same({k:p[k] for k in grid[step]},grid[step])
            mu,sigma = p["sides"]["control"]
            check(instant(p["end"])==instant(p["slot_end"])+slots.HORIZON and late_factor.finite(mu)
                  and p["sides"]["adaptive"]==[mu,sigma*forecast["model"]["scale"]],"EVENT_CLOCK")
            risk = {k:p["sides"][k][1] for k in METHOD["arms"]}
            check(all(late_factor.finite(v) and v>0 for v in risk.values()),"EVENT_RISK")
            bands = {"reference":p["bands"]["adaptive"]}
            for name,s in risk.items():
                bands[name] = (scheduled_risk._interval(streams,name,step,mu,s,settings)
                               if model["active"] else None)
            check(not model["active"] or all(bands.values()),"EVENT_ACTIVE")
            points.append(dict(step=step,lead=p["lead"],mu=mu,scales=risk,bands=bands))
    return dict(model,day=forecast["day"],status=status,points=points)


def metrics(y,band):
    check(set(band)==set(LEVELS) and band["90"][0]<=band["80"][0]<=band["80"][1]<=band["90"][1],
          "EVENT_NESTING")
    scores = {}
    for k,(lower,upper) in band.items():
        distance = max(0.,lower-y,y-upper)
        score = upper-lower + (200/(100-int(k)))*distance
        check(all(late_factor.finite(x) for x in (y,lower,upper,score)),"EVENT_SCORE")
        scores[k] = dict(width=upper-lower,hit=lower<=y<=upper,score=score,
                         tail="below" if y<lower else "above" if y>upper else "inside")
    return scores


def close(issued,seal,label):
    check(digest(canonical(issued))==seal and label["status"]==issued["status"]
          and label["day"]==issued["day"] and type(label["complete"]) is bool,"EVENT_SEAL")
    if issued["status"]!="scheduled":
        return [],None
    labels = {p["step"]:p for p in label["grades"]}
    order = [p["step"] for p in issued["points"]]
    check(label["issued"]==len(order) and len(labels)==len(label["grades"]) and
          sorted(list(labels)+label["missing"])==order,"EVENT_OUTCOMES")
    grades,update = [],{}
    for p in issued["points"]:
        step = p["step"]
        if step not in labels:
            continue
        r = labels[step]
        y = r["y"]
        check(late_factor.finite(y) and r["lead"]==p["lead"] and r["err"]==abs(y-p["mu"]),"EVENT_MATCH")
        detail = None
        if issued["active"]:
            detail = {name:metrics(y,p["bands"][name]) for name in TRACK}
            original = r["sides"]["adaptive"]
            check(all(detail["reference"][k]["hit"] is original["hits"][k] and
                      detail["reference"][k]["width"]==original["span"][k] for k in LEVELS),
                  "EVENT_BASELINE")
            grades.append(dict(step=step,lead=p["lead"],metrics=detail))
        if label["complete"]:
            update[str(step)] = {name:dict(error_bps=(y-p["mu"])/scale,
                hits={k:detail[name][k]["hit"] for k in LEVELS} if detail else None)
                for name,scale in p["scales"].items()}
    check(not update or len(update)==3,"EVENT_FULL")
    feedback = dict(day=issued["day"],scheduled=True,full=True,active=issued["active"],steps=update) if update else None
    return grades,feedback

def differences(grades,name,level):
    return [r["metrics"]["reference"][level]["score"]-r["metrics"][name][level]["score"] for r in grades]


def aggregate(grades):
    if not grades:
        return None
    def measure(name,k):
        rows = [g["metrics"][name][k] for g in grades]
        return dict(hit=sum(v["hit"] for v in rows),coverage=fmean(v["hit"] for v in rows),
                    below=sum(v["tail"]=="below" for v in rows),above=sum(v["tail"]=="above" for v in rows),
                    width=fmean(v["width"] for v in rows),score=fmean(v["score"] for v in rows))
    return {name:{k:measure(name,k) for k in LEVELS} for name in TRACK}


def summary(rows):
    scheduled = [r for r in rows if r["status"]=="scheduled"]
    paired = [r for r in scheduled if r["grades"]]
    grades = [g for r in paired for g in r["grades"]]
    check([r["day"] for r in rows]==sorted(set(r["day"] for r in rows)) and
          all(r["active"] and len(r["grades"])==r["scored"] for r in paired),"EVENT_COUNTS")
    return dict(days=len(rows),scheduled=len(scheduled),quarantine=sum(r["status"]=="quarantine" for r in rows),
                available=sum(bool(r["scored"]) for r in scheduled),updates=sum(r["matured"] for r in rows),
                changes=sum(r["changed"] for r in rows),warmup=sum(not r["active"] for r in scheduled),
                paired=len(paired),n=len(grades),metrics=aggregate(grades),
                gain=fmean(fmean(differences(r["grades"],"control","90")) for r in paired) if paired else None)


def inference(rows):
    reports = {}
    for name in METHOD["tests"]:
        arm,k = name.split("_")
        pairs = {r["day"]:differences(r["grades"],arm,k) for r in rows if r["status"]=="scheduled"}
        reports[name] = training.day_test(pairs,aggregation="mean",alternative="greater")
    family = training.family_tests(METHOD["tests"],reports)
    return dict(reports=reports,family=family,statistical_screen={
        key:training.factor_screen(reports[key]["paired_sessions"],reports[key]["t"],q)
        for key,q in family["q_adjusted"].items()})


def _result(pin,first,head,state,months,rows):
    total = summary(rows)
    check(total["scheduled"]==METHOD["events"] and total["quarantine"]==1
          and total["days"]==METHOD["days"] and len(months)==METHOD["months"],"EVENT_END")
    return dict(schema=METHOD["schema"],pin=pin,origin=first,head=head,state=state,months=months,
                primary=METHOD["primary"],promotions=0,eliminations=0,results=total,tests=inference(rows),**LIMITS)


def run(*,plan,pin,prior,review,index,index_pin,calendar,source,output,verify=False,on_month=None):
    folder = private_dir(output)
    origin,market,entries,settings = _context(plan,pin,prior,review,index,index_pin,calendar,source,folder)
    save,finish = replay_session._pinned(folder,verify)
    clock = origin["clock"]
    parent_head = digest(canonical(dict(pin=origin["plan"],clock_pin=clock,**parent.LIMITS)))
    head = first = save("origin.json",dict(pin=pin,clock_pin=clock,index=index_pin,**LIMITS))
    history,pending,streams,rows,part,months = [],{},{k:{} for k in METHOD["arms"]},[],[],{}
    for i,(day,np,ip,cp) in enumerate(entries):
        cap = entries[i-METHOD["lag"]][0] if i>=METHOD["lag"] else None
        notice = parent._read(source/(day+".night.json"),np)
        parent._same({k:notice[k] for k in parent.LIMITS},parent.LIMITS)
        status = notice["status"]
        check(notice["previous"]==parent_head and notice["day"]==day and
              (status=="quarantine")==(day==window.METHOD["exception"]),"EVENT_NIGHT")
        ticket = save(day+".night.json",dict(day=day,previous=head,parent=np,status=status,**LIMITS))
        matured = release(i,market,pending,history,streams,settings)
        original = parent._read(source/(day+".issue.json"),ip)
        parent._same({k:original[k] for k in parent.LIMITS},parent.LIMITS)
        old = original["forecast"]
        check(original["night"]==np and old["day"]==original["day"]==day and original["cap"]==cap
              and old["status"]==status and digest(canonical(old))==original["seal"],"EVENT_ISSUE")
        issued = freeze(market[i],cap,old,history,streams,settings)
        seal = digest(canonical(issued))
        receipt = save(day+".issue.json",dict(day=day,cap=cap,night=ticket,parent=ip,seal=seal,forecast=issued,**LIMITS))
        # Only now can the outcome reach this session.
        result = parent._read(source/(day+".close.json"),cp)
        parent._same({k:result[k] for k in parent.LIMITS},parent.LIMITS)
        check(result["issue"]==ip and result["cap"]==cap,"EVENT_CLOSE")
        parent_head = cp
        grades,feedback = close(issued,seal,result)
        pending[day] = feedback
        fields = {k:issued[k] for k in ("version","n","active","through")}
        changed = bool(rows and rows[-1]["version"]!=issued["version"])
        check(changed==matured,"EVENT_CHANGE")
        row = dict(day=day,cap=cap,status=status,issue=receipt,parent=cp,scored=len(result["grades"]),
                   full=bool(feedback),feedback=digest(canonical(feedback)),matured=matured,changed=changed,
                   grades=grades,**fields,**LIMITS)
        head = save(day+".close.json",row)
        row = dict(row,receipt=head)
        rows.append(row)
        part.append(row)
        month = day[:7]
        if i+1==len(entries) or entries[i+1][0][:7]!=month:
            totals = summary(part)
            months[month] = save(month+".month.json",dict(month=month,head=head,rows=part,results=totals))
            part = []
            if on_month:
                on_month(month,months[month],totals)
    check(not part and parent_head==origin["head"] and sorted(pending)==[r[0] for r in entries[-2:]],
          "EVENT_CONTINUITY")
    state = save("state.json",dict(pin=pin,head=head,as_of=rows[-1]["day"],cap=rows[-1]["cap"],
                 history=history,queue=pending,streams=depth_pair.serial(streams),active=_version(history,streams),
                 requires_verified_history=True,**LIMITS))
    final = _result(pin,first,head,state,months,rows)
    save("summary.json",final)
    finish()
    return decode(canonical(final))


def restore(*,summary_pin,**args):
    expected = parent._read(args["output"]/"summary.json",summary_pin)
    report = run(**args,verify=True)
    parent._same(expected,report)
    state = parent._read(args["output"]/"state.json",report["state"])
    state["streams"] = late_state._decode(state["streams"])
    parent._same(state["active"],_version(state["history"],state["streams"]))
    return state

def read_results(source,summary_pin):
    """Reporting only, after the caller has checked the independent reload receipt."""
    root = private_dir(source)
    remaining = {p.name for p in root.iterdir()}
    def read(name,pin):
        check(name in remaining,"EVENT_FILE_SET")
        remaining.remove(name)
        return parent._read(root/name,pin)
    doc = read("summary.json",summary_pin)
    head = doc["origin"]
    origin = read("origin.json",head)
    parent._same(origin,dict(pin=doc["pin"],clock_pin=risk_reports._pin(origin["clock_pin"]),
                             index=risk_reports._pin(origin["index"]),**LIMITS))
    days,short = risk_reports._calendar()
    rows,history = [],[]
    for month in sorted({d[:7] for d in days}):
        packet = read(month+".month.json",doc["months"][month])
        part = packet["rows"]
        check([r["day"] for r in part]==[d for d in days if d[:7]==month],"EVENT_MONTH")
        for row in part:
            day = row["day"]
            close_row = read(day+".close.json",row["receipt"])
            parent._same(row,dict(close_row,receipt=row["receipt"]))
            issue = read(day+".issue.json",row["issue"])
            notice = read(day+".night.json",issue["night"])
            for record in (notice,issue,row):
                parent._same({k:record[k] for k in LIMITS},LIMITS)
            held = issue["forecast"]
            parent._same({k:held[k] for k in ("day","status","version","n","active","through")},
                         {k:row[k] for k in ("day","status","version","n","active","through")})
            prior = rows[-METHOD["lag"]] if len(rows)>=METHOD["lag"] else None
            if prior and prior["full"]:
                history.append(prior["day"])
            check(notice["day"]==issue["day"]==day and notice["previous"]==head and
                  notice["status"]==row["status"] and row["status"] in ("scheduled","ordinary","quarantine")
                  and (row["status"]=="quarantine")== (day==window.METHOD["exception"])
                  and row["cap"]==issue["cap"]==(prior and prior["day"]) and digest(canonical(held))==issue["seal"]
                  and row["n"]==len(history) and row["through"]==(history[-1] if history else None)
                  and held["dates"]==digest(canonical(history)) and row["active"] is (len(history)>=METHOD["window"])
                  and row["matured"] is row["changed"] is bool(prior and prior["full"])
                  and row["changed"] is bool(rows and rows[-1]["version"]!=row["version"])
                  and (not row["full"] or (row["status"]=="scheduled" and row["scored"]==3))
                  and (day not in short or row["status"]=="ordinary"),"EVENT_LINEAGE")
            expected = row["scored"] if row["status"]=="scheduled" and row["active"] else 0
            steps = [p["step"] for p in row["grades"]]
            check(steps==sorted(set(steps)) and set(steps)<={p["step"] for p in held["points"]}
                  and len(steps)==expected,"EVENT_SAMPLE")
            head = row["receipt"]
            rows.append(row)
        parent._same(packet,dict(month=month,head=head,rows=part,results=summary(part)))
    state = read("state.json",doc["state"])
    parent._same({k:state[k] for k in LIMITS},LIMITS)
    check(not remaining and state["pin"]==doc["pin"] and state["history"]==history and
          state["as_of"]==days[-1] and state["cap"]==days[-3] and sorted(state["queue"])==days[-2:] and
          state["head"]==head and state["active"]["version"]==rows[-1]["version"],"EVENT_FINAL")
    keys = set(map(str,risk_bands.SLOTS[117:120]))
    bank = replay_terminal.terminal(state,LIMITS,rows,METHOD["lag"],{n:keys for n in METHOD["arms"]},METHOD["window"])
    parent._same(state["active"],_version(history,bank))
    parent._same(doc,_result(doc["pin"],doc["origin"],head,doc["state"],doc["months"],rows))
    return doc,rows
