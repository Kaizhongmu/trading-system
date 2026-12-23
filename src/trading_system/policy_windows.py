"""Scheduled statement risk. Only the original issue and dated eligibility reach freeze."""
from math import fsum, sqrt
from statistics import fmean

from . import depth_pair, late_factor, midquote_fit, replay_session, scheduled_risk, slots, training
from .core import canonical, check, digest, instant

UNIVERSE = ("control","fixed","adaptive","low","high","zero","matched","matched_adaptive")
TRACK = ("control","fixed","adaptive")
PAIRS = {"fixed_vs_control":("fixed","control"),"adaptive_vs_control":("adaptive","control"),
         "adaptive_vs_fixed":("adaptive","fixed"),"fixed_vs_zero":("fixed","zero"),
         "fixed_vs_matched":("fixed","matched"),"adaptive_vs_matched":("adaptive","matched_adaptive")}
TESTS = {**{name:("announced",a,b) for name,(a,b) in PAIRS.items()},
         "earlier_fixed":("advance","fixed","control"),"at_boundary":("boundary","fixed","control"),
         "lower_fixed":("announced","low","control"),"higher_fixed":("announced","high","control"),
         "adaptive_active":("active","adaptive","fixed"),"active_vs_control":("active","adaptive","control")}
METHOD = dict(
    schema="HIST-22",parent="HIST-20",prior="HIST-11",clock="America/New_York",
    start="2017-01-03",end="2026-08-27",days=2426,source="Federal Reserve tentative schedules",
    exception="2020-03-18",exclusion="conflicting evidence on original date, isolate from scheduled and ordinary samples",
    events=76,notice="end of stated minute before target eve 23:59 ET; institutional policy schedule only",
    rule="14:00 ET statement only, 2-minute starts with t<=14:00<t+6, no claims of actual release time",
    discovery="printed time precision for 2013 convention, press conferences and cancellations is insufficient. "
              "Keep context off numeric path. Do not score 14:30 as an announcement",
    forecast="apply fixed or learned multiplier to issued HIST-20 with-risk sigma only on announced dates; same mu",
    fixed=1.5,low=1.25,high=2.0,sensitivity="locked multipliers; report leave-one-out and year subsets descriptively",
    prior_events=30,min_events=15,max_events=60,lower=1.,upper=3.,clip=25.,lag=2,
    fit="mean of day-mean min(25,(error/sigma)^2) on previous full event days T-2. "
        "Pool variance toward 1.5 squared with 30 event days. Clip root to [1,3]; before 15 use 1.5.",
    feedback="only complete parent sessions and all three labels. Maintain separate same-step ACI banks. "
             "T-2; ordinary or quarantined day carries unmodified sigma",
    controls="HIST-20 issued control, original scale zero, fixed and adaptive matched zeros",
    grids=["13:56","13:58","14:00"],primary="fixed_vs_control",family=TESTS,
    inference="one-sided paired equal day mean Gaussian log score by meeting with BY over all twelve. "
              "Count prior use separately. S34 >=60 test days; no production eligibility.",
    tracking="all regular sessions, n and missing labels explicit. Include partial days for observed scores only",
    historical=True, independent=False, production=False, orders=False, day_credit=0, eligible=False,
    authority="previously examined development only. No raw tape or post-prefix access; current archive copies.",
    missing="no issuer, contemporaneous receipt, full prior, trading costs, true OFI, independent beta, h or g adjustment")


def fit(history):
    rows = history[-METHOD["max_events"]:]
    dates = [x["day"] for x in rows]
    check(dates==sorted(set(dates)) and all(late_factor.finite(r["energy"]) and
          0<=r["energy"]<=METHOD["clip"] for r in rows),"WINDOW_HISTORY")
    n,p = len(rows),METHOD["prior_events"]
    active = n>=METHOD["min_events"]
    variance = (fsum(x["energy"] for x in rows)+p*METHOD["fixed"]**2)/(n+p)
    multiplier = min(METHOD["upper"],max(METHOD["lower"],sqrt(variance))) if active else METHOD["fixed"]
    m = dict(n=n,active=active,through=dates[-1] if n else None,variance=variance,
             scale=multiplier,observations=digest(canonical(rows)))
    return dict(m,version=digest(canonical(m)))


def release(i,market,pending,history,streams,settings):
    lag = METHOD["lag"]
    check(sorted(pending)==[s["session_date"] for s in market[max(0,i-lag):i]],"WINDOW_QUEUE")
    if i<lag:
        return False
    old = market[i-lag]
    training._check_fit(instant(old["close_at"]),instant(market[i]["open_at"]))
    day = old["session_date"]
    record = pending.pop(day)
    check(record["day"]==day,"WINDOW_DAY")
    observations = record["feedback"]
    if observations:
        check(old["session_type"]=="regular" and set(observations)==set(map(str,statement(old))),
              "WINDOW_FEEDBACK")
        for k,v in observations.items():
            check(set(v)==set(TRACK),"WINDOW_TRACK")
            for name,label in v.items():
                replay_session._feedback(depth_pair._stream(streams,name,k),label["hits"],label,settings)
    if record["energy"] is None:
        return False
    check(observations and record["scheduled"] is True and (not history or history[-1]["day"]<day),
          "WINDOW_INPUT")
    history.append(dict(day=day,energy=record["energy"]))
    del history[:-METHOD["max_events"]]
    return True


def statement(session):
    grid = scheduled_risk.scheduled_slots(session)
    ticks = {i:clock for i,clock in grid.items() if clock["kind"]=="statement"}
    if session["session_type"]=="regular":
        check([x["slot_end"][11:16] for x in ticks.values()]==METHOD["grids"]
              and [x["lead"] for x in ticks.values()]==[4,2,0],"WINDOW_TIMES")
    return ticks


def distributions(point,model,meeting):
    mu,sig = point["sides"]["with"]
    check(type(meeting) is bool and late_factor.finite(mu) and late_factor.finite(sig) and sig>0
          and point["sides"]["matched"]==[0.,sig],"WINDOW_POINT")
    scales = dict(control=1.,adaptive=model["scale"],**{k:METHOD[k] for k in ("fixed","low","high")})
    sides = {k:[mu,sig*(scale if meeting else 1.)] for k,scale in scales.items()}
    sides.update(zero=[0.,sig],matched=[0.,sides["fixed"][1]],
                 matched_adaptive=[0.,sides["adaptive"][1]])
    check(all(late_factor.finite(v[1]) and v[1]>0 for v in sides.values()),"WINDOW_SCALE")
    return sides


def freeze(session,status,prior,history,streams,settings):
    day = session["session_date"]
    check(status in ("scheduled","ordinary","quarantine") and
          (not history or history[-1]["day"]<session["previous_session"]),"WINDOW_DELAY")
    model = fit(history)
    ticks = statement(session)
    check(ticks or status=="ordinary","WINDOW_SESSION")
    run = []
    previous = 0
    for r in prior:
        step = r["step"]
        check(type(step) is int and step>previous,"WINDOW_ORDER")
        previous = step
        if step not in ticks:
            continue
        item = ticks[step]
        check(instant(item["slot_end"])==instant(r["start"]) and
              instant(r["end"])==instant(r["start"])+slots.HORIZON,"WINDOW_PERIOD")
        sides = distributions(r,model,status=="scheduled")
        bands = {k:scheduled_risk._interval(streams,k,step,*sides[k],settings) for k in TRACK}
        check(canonical(bands["control"])==canonical(r["bands"]["with"])
              and len({bool(v) for v in bands.values()})==1,"WINDOW_COVER")
        run.append(dict(item,end=r["end"],sides=sides,bands=bands))
    check([p["step"] for p in run]==list(ticks)[:len(run)],"WINDOW_PREFIX")
    return dict(day=day,status=status,model=model,points=run)


def close(issue,seal,old,labels,complete):
    """S75. Check the entire issue before scoring, then recalculate against prior controls."""
    check(digest(canonical(issue))==seal and type(complete) is bool,"WINDOW_SEAL")
    scheduled = issue["status"]=="scheduled"
    old_map = {item["step"]:item for item in old}
    grades,missing,update,energies = [],[],{},[]
    for point in issue["points"]:
        step = point["step"]
        v = distributions(old_map[step],issue["model"],scheduled)
        check(canonical(v)==canonical(point["sides"]),"WINDOW_DISTRIBUTION")
        if step not in labels:
            missing.append(step)
            continue
        label = labels[step]
        y = label["y"]
        check(late_factor.finite(y),"WINDOW_TARGET")
        metrics = {k:scheduled_risk._metrics(y,*v[k],point["bands"].get(k)) for k in UNIVERSE}
        anchor = label["scores"]["with"]
        ref = metrics["control"]
        check(anchor["log_score"]==ref["score"] and canonical(anchor["aci"])==canonical(ref["hits"]),
              "WINDOW_REFERENCE")
        mu,sig = v["control"]
        grades.append(dict(step=step,lead=point["lead"],log={k:m["score"] for k,m in metrics.items()},
                            sides={k:metrics[k] for k in TRACK},y=y,err=abs(y-mu),
                            hit=(y*mu>0 if y and mu else None)))
        if complete:
            update[str(step)] = {k:dict(error_bps=(y-mu)/v[k][1],hits=metrics[k]["hits"]) for k in TRACK}
            energies.append(min(METHOD["clip"],((y-mu)/sig)**2))
    check(not complete or not issue["points"] or len(grades)==len(update)==3,"WINDOW_COMPLETE")
    energy = fmean(energies) if scheduled and energies else None
    record = dict(day=issue["day"],scheduled=scheduled,feedback=update,energy=energy)
    return dict(grades=grades,missing=missing),record

GROUPS = ("announced","advance","boundary","active","ordinary","complete","quarantine")


def select(row,group):
    check(group in GROUPS,"WINDOW_GROUP")
    need = group if group in ("ordinary","quarantine") else "scheduled"
    if row["status"]!=need or (group=="active" and not row["active"]):
        return []
    grades = row["grades"]
    if group=="complete" and len(grades)!=3:
        return []
    return [r for r in grades if (group!="advance" or r["lead"]>0)
            and (group!="boundary" or r["lead"]==0)]


def difference(points,a="fixed",b="control"):
    return fmean(r["log"][a]-r["log"][b] for r in points) if points else None


def aggregate(rows,group):
    units = [values for row in rows if (values:=select(row,group))]
    if not units:
        return None
    samples = [r for vs in units for r in vs]
    signed = [g["hit"] for g in samples if g["hit"] is not None]
    logs = {k:fmean(fmean(v["log"][k] for v in vs) for vs in units) for k in UNIVERSE}
    check(group not in ("ordinary","quarantine") or logs["control"]==logs["fixed"]==logs["adaptive"],
          "WINDOW_NON_EVENT")
    def delta(a,b):
        return fmean(difference(v,a,b) for v in units)
    return dict(days=len(units),n=len(samples),logs=logs,matched=delta("fixed","matched"),
                delta=delta("fixed","control"),adaptive=delta("adaptive","control"),
                learned=delta("adaptive","fixed"),gain_days=sum(difference(v)>0 for v in units),
                calibrated=sum(v["sides"]["fixed"]["hits"] is not None for v in samples),
                bands={k:scheduled_risk._side(units,k) for k in TRACK},mae=fmean(v["err"] for v in samples),
                zero_mae=fmean(abs(v["y"]) for v in samples),votes=len(signed),hits=sum(signed))


def summary(rows):
    check([r["day"] for r in rows]==sorted(set(r["day"] for r in rows)),"WINDOW_SORT")
    return dict(days=len(rows),scheduled=sum(r["status"]=="scheduled" for r in rows),
                censored=sum(r["status"]=="quarantine" for r in rows),
                issued=sum(r["issued"] for r in rows),missing=sum(len(r["missing"]) for r in rows),
                scored=sum(len(r["grades"]) for r in rows),updates=sum(r["matured"] for r in rows),
                changes=sum(r["changed"] for r in rows),alarms=sum(r["alarm"] for r in rows),
                groups={g:aggregate(rows,g) for g in GROUPS})


def inference(rows):
    reports = {}
    for name,(group,a,b) in TESTS.items():
        pairs = {r["day"]:[x["log"][a]-x["log"][b] for x in select(r,group)]
                 for r in rows if r["status"]=="scheduled"}
        reports[name] = training.day_test(pairs,aggregation="mean",alternative="greater")
    family = training.family_tests(list(TESTS),reports)
    passing = {k:training.factor_screen(reports[k]["paired_sessions"],reports[k]["t"],q)
               for k,q in family["q_adjusted"].items()}
    diffs = {r["day"]:difference(r["grades"]) for r in rows if r["status"]=="scheduled" and r["grades"]}
    leave_out = {}
    if len(diffs)>1:
        total = fsum(diffs.values())
        leave_out = {d:(total-v)/(len(diffs)-1) for d,v in diffs.items()}
    return dict(reports=reports,family=family,statistical_screen=passing,omit_one=leave_out)
