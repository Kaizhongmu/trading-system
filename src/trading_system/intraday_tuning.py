"""Fixed, research-only forecast transformations on a sealed two-minute replay."""
from __future__ import annotations

from datetime import timedelta
from math import fsum, isclose, isfinite, log, sqrt
from statistics import fmean

from . import depth_pair, early_archive, midquote_fit, replay_candidate, replay_session, scheduled_risk, training
from .core import canonical, check, decode, digest, instant
from .shadow_exchange import private_dir, private_read, timestamp

HYPOTHESES = {
    "current":[1.,0.,6], "shrink":[.5,0.,6],
    "unpooled":[1.,1.,6], "scale":[1.,.75,6], "joint":[.5,.75,6],
    "fast":[.5,.75,3], "slow":[.5,.75,12],
}
PAIRINGS = {
    "shrink_vs_current":["shrink","current"],
    "unpooled_vs_current":["unpooled","current"],
    "scale_vs_unpooled":["scale","unpooled"],
    "scale_vs_current":["scale","current"],
    "joint_vs_scale":["joint","scale"],
    "joint_vs_current":["joint","current"],
    "joint_vs_zero":["joint","zero"],
    "joint_vs_matched":["joint","matched"],
    "fast_vs_current":["fast","current"],
    "slow_vs_current":["slow","current"],
}
TUNE_POLICY = dict(schema="HIST-15",candidates=HYPOTHESES,comparisons=PAIRINGS,
    primary="joint_vs_current",ordered=[2023,2024], development_year=2023,stress_year=2024,
    formula="z0=1; zt=(1-a)*zprev+a*3*(closed_r2/sigma6)^2, a=1-2^(-1/HL); sigma'=sigma6*clip(sqrt((1-p)+p*zt),.6,2); mu'=b*mu",
    candidates_order="b,p,HL in closed 2m slots", max_age=0, reset="new day or gap",
    old_price="HIST-12 exact issue path / market midpoint only", gap="never train partial",
    source="all booked 6m labels after forecasts frozen; no later window or real receives",
    horizons=[2,6],prior_lag=2,mode="research",test="paired daily mean, one sided BY by reporting period with all ten fixed contrasts",
    level="no independent test, no optimizing on stress, no new issuance credit",
    min_days=60, selection="joint is fixed across periods, sensitivity only, no data-driven reselection",
    bands="ACI on normalized errors only, current and joint, identical dates T-2",
    scores="day-equal log, QLIKE for mean-free second moments, pooled MAE RMSE hit, common calibrated band denominators",
    official=False,orders=False,production=False,day_credit=0)

BANDS = ("current","joint")
NAMES = (*HYPOTHESES,"zero","matched")
Q = ("80","90")


def _numeric(x):
    return type(x) in (int,float) and isfinite(x)


def advance(i, sessions, deferred, streams, settings):
    if i<2:
        check(len(deferred)==i,"TUNE_WARMUP")
        return 0
    closed = sessions[i-2]
    day = closed["session_date"]
    training._check_fit(instant(closed["close_at"]),instant(sessions[i]["open_at"]))
    check(sorted(deferred)==[day,sessions[i-1]["session_date"]],"TUNE_LAG")
    rows = deferred.pop(day)
    check(not rows or (closed["session_type"]=="regular"
          and set(rows)==set(map(str,range(384,4609,24)))),"TUNE_INCOMPLETE")
    for step,values in rows.items():
        check(set(values)==set(BANDS),"TUNE_PARALLEL")
        for name,row in values.items():
            replay_session._feedback(depth_pair._stream(streams,name,step),row["hits"],row,settings)
    return len(rows)


def _update(memory, r2, sigma):
    """Trailing EWMA of closed, non-overlapping returns. Never a forward innovation."""
    check(_numeric(r2) and _numeric(sigma) and sigma>0, "TUNE_PRICE")
    v = 3*(r2/sigma)**2
    check(isfinite(v),"TUNE_VARIANCE")
    for lag in (3,6,12):
        a = 1.-2.**(-1./lag)
        memory[lag] = (1.-a)*memory.get(lag,1.)+a*v


def predict(memory, r2, center, sigma, zero):
    check(_numeric(center) and len(zero)==2 and zero[0]==0 and _numeric(zero[1]) and zero[1]>0,
          "TUNE_CONTROL")
    _update(memory,r2,sigma)
    distributions = {}
    for name,(b,p,lag) in HYPOTHESES.items():
        multiplier = min(2.,max(.6,sqrt((1.-p)+p*memory[lag])))
        distributions[name] = [b*center,multiplier*sigma]
    return dict(distributions,zero=list(zero),matched=[0.,distributions["joint"][1]])


def freeze(session, issued, records, streams, settings):
    """Read the signed base forecast and same-timestamp input only. Resets every session."""
    memory, output, cursor = {}, [], 0
    start = instant(session["open_at"])
    end = instant(session["close_at"])
    for base, record in zip(issued,records):
        step = base["step"]
        check(type(step) is int and 384<=step<=4608 and step%24==0 and step>cursor
              and step==record["step"] and record["status"]==base["route"] in ("PAIRED","WITHOUT_ONLY")
              and session["session_type"]=="regular" and record["slot_end"]==base["slot_end"]
              and start+timedelta(seconds=5*step)==instant(base["slot_end"])
              and record["horizon_end"]==base["horizon_end"]
              and instant(base["slot_end"])+timedelta(minutes=6)==instant(base["horizon_end"])<=end,
              "TUNE_CLOCK")
        if step!=cursor+24:
            memory.clear()
        cursor = step
        mu,sigma = base["model"]
        check(len(record["prices"])==4 and record["predictions"]["without"][0]==mu
              and record["predictions"]["zero"]==base["zero"],"TUNE_ORIGINAL")
        sides = predict(memory,record["prices"][0],mu,sigma,base["zero"])
        bands = {k:scheduled_risk._interval(streams,k,step,*sides[k],settings) for k in BANDS}
        check(sides["current"]==base["model"] and bands["current"]==base["bands"]["scaled_at_issue"]
              and bool(bands["current"])==bool(bands["joint"]),"TUNE_CALIBRATION")
        output.append(dict(step=step,route=base["route"],sides=sides,bands=bands))
    check(len(output)==len(issued)==len(records),"TUNE_ALIGNMENT")
    return output


def _totals():
    return dict(log_sum=0.,abs_sum=0.,square_sum=0.,qlike_sum=0.,votes=0,hits=0,g80=0,g90=0)


def _coverage():
    return dict(n=0,h80=0,h90=0,w80=0.,w90=0.)


def settle(rows, result):
    """Open the result only after the day's complete forecast file is committed."""
    groups = {"PAIRED":result["scores"],"WITHOUT_ONLY":result["base"]}
    missing = set(map(str,result["missing"]))
    a,b = map(set,groups.values())
    check(type(result["clean"]) is bool and not a&b and not missing&(a|b)
          and len(rows)==len(a)+len(b)+len(result["missing"])
          and {str(r["step"]) for r in rows}==a|b|missing and len(missing)==len(result["missing"]),
          "TUNE_OUTCOMES")
    side = {k:_totals() for k in NAMES}
    bands = {k:_coverage() for k in BANDS}
    updates = {}
    for r in rows:
        key = str(r["step"])
        if key in missing:
            continue
        check(key in groups[r["route"]],"TUNE_ROUTE")
        record = groups[r["route"]][key]
        y = record["without"]["actual_bps"]
        check(_numeric(y) and record["zero"]["actual_bps"]==y,"TUNE_LABEL")
        feedback = {}
        for name in NAMES:
            mu,sigma = r["sides"][name]
            score = midquote_fit._side(y,(mu,sigma))
            if name=="zero":
                check(score["log_score"]==record["zero"]["log_score"],"TUNE_ZERO")
            ref = side[name]
            ref["log_sum"] += score["log_score"]
            ref["abs_sum"] += abs(y-mu)
            ref["square_sum"] += (y-mu)**2
            ref["qlike_sum"] += 2*log(sigma)+(y/sigma)**2
            if y and mu:
                ref["votes"] += 1
                ref["hits"] += int(y*mu>0)
            for q in Q:
                ref["g"+q] += int(score["covered_"+q])
            if name in BANDS:
                band = r["bands"][name]
                hits = None
                if band:
                    v = bands[name]
                    v["n"] += 1
                    hits = {}
                    for q in Q:
                        lo,hi = band[q]
                        hits[q] = lo<=y<=hi
                        v["h"+q] += int(hits[q])
                        v["w"+q] += hi-lo
                feedback[name] = dict(error_bps=(y-mu)/sigma,hits=hits)
        if result["clean"]:
            updates[key] = feedback
    check(not result["clean"] or (not missing and len(updates) in (0,177)),"TUNE_FEEDBACK")
    check(bands["current"]["n"]==bands["joint"]["n"],"TUNE_BAND_COUNT")
    return dict(n=len(rows)-len(missing),missing=len(missing),side=side,bands=bands),updates

def comparison(rows, *, test=True):
    """Daily aggregates are the paired units. QLIKE is for scale with zero drift."""
    usable = [r for r in rows if r["n"]]
    total = sum(r["n"] for r in usable)
    if not total:
        return None
    sides,checks = {},{}
    for k in NAMES:
        def add(field):
            return fsum(r["side"][k][field] for r in usable)
        votes,hits = int(add("votes")),int(add("hits"))
        sides[k] = dict(log_score=fmean(r["side"][k]["log_sum"]/r["n"] for r in usable),
                        mae_bps=add("abs_sum")/total,rmse_bps=sqrt(add("square_sum")/total),
                        qlike=fmean(r["side"][k]["qlike_sum"]/r["n"] for r in usable),
                        votes=votes,hits=hits,accuracy=hits/votes if votes else None,
                        gaussian80=add("g80")/total,gaussian90=add("g90")/total)
    for k in BANDS:
        n = sum(r["bands"][k]["n"] for r in usable)
        z = {field:fsum(r["bands"][k][field] for r in usable)/n if n else None
             for field in ("h80","h90","w80","w90")}
        checks[k] = dict(n=n,**z)
    diffs, reports = {},{}
    for key,(a,b) in PAIRINGS.items():
        days = {r["day"]:[(r["side"][a]["log_sum"]-r["side"][b]["log_sum"])/r["n"]]
                if r["n"] else [] for r in rows}
        check(len(days)==len(rows),"TUNE_DATES")
        vector = [v[0] for v in days.values() if v]
        mean = fmean(vector)
        check(isclose(mean,sides[a]["log_score"]-sides[b]["log_score"],abs_tol=1e-10),"TUNE_AVERAGE")
        diffs[key] = dict(mean=mean,better=sum(t>0 for t in vector),worse=sum(t<0 for t in vector))
        if test:
            reports[key] = training.day_test(days,aggregation="mean",alternative="greater")
    family = training.family_tests(list(PAIRINGS),reports) if test else None
    return dict(days=len(rows),scored_days=len(usable),n=total,side=sides,calibration=checks,
                differences=diffs,reports=reports,family=family)


def audit_base(row, graded):
    n = graded["n"]
    check(row["issued"]==n+graded["missing"] and row["missing"]==graded["missing"]
          and row["eligible"] is False and row["day_credit"]==0,"TUNE_SOURCE_COUNT")
    prior = row["daily"]
    check((prior is None)==(n==0),"TUNE_BASE_MISSING")
    if not n:
        return
    calc = graded["side"]["current"]
    known = prior["sides"]["model"]
    covered = graded["bands"]["current"]
    check(prior["n"]==n and prior["calibrated"]==covered["n"]
          and all(covered["h"+q]==prior["intervals"]["scaled_at_issue"][q]["hits"] for q in Q)
          and all(calc[k]==known[k] for k in ("hits","votes"))
          and isclose(calc["log_sum"]/n,known["log_score"],rel_tol=0,abs_tol=1e-9)
          and isclose(calc["abs_sum"],known["abs_sum"],rel_tol=1e-12,abs_tol=1e-8),
          "TUNE_ORIGINAL_METRICS")




def _scope(protocol, pin, reference, previous, source):
    p = replay_candidate.read_locked(protocol,pin)
    check(canonical(p["policy"])==canonical(TUNE_POLICY) and instant(p["registered_at"])<=instant(timestamp()),
          "TUNE_PLAN")
    plan = replay_candidate.read_locked(reference,p["base_plan"])
    early_archive._scope(plan)
    sessions = early_archive.calendar(plan)
    original = decode(private_read(source/"summary.json",p["base_run"]))
    check(original["protocol"]==p["base_plan"] and digest(canonical(sessions))==p["dates"]
          and p["settings"]==plan["settings"] and original["head"]==previous
          and original["production_changed"] is False and original["live_days"]==0
          and instant(plan["registered_at"])<=instant(p["registered_at"]),"TUNE_LINK")
    return p,sessions,original


def _source_rows(source, summary, dates):
    """Consume sealed pointers only. Daily outcomes are opened after the child issues."""
    last = summary["origin"]
    pos = 0
    for m,pin in sorted(summary["months"].items()):
        month = decode(private_read(source/(m+".month.json"),pin))
        check(month["month"]==m and month["rows"],"TUNE_MONTH")
        for row in month["rows"]:
            day = row["day"]
            check(day[:7]==m and dates[pos]==day and row["previous"]==last,"TUNE_SEQUENCE")
            yield row
            pos += 1
            last = row["receipt"]
        check(last==month["head"],"TUNE_MONTH_HEAD")
    check(last==summary["head"] and pos==len(dates),"TUNE_END")


def run(*, protocol, pin, reference, previous, source, output, verify=False, on_month=None):
    """Use reviewed HIST-12 forecasts, same calendar, learning states, labels and eligibility."""
    source, output = private_dir(source), private_dir(output)
    check(source!=output and source not in output.parents and output not in source.parents,"TUNE_PATH")
    plan,sessions,base = _scope(protocol,pin,reference,previous,source)
    dates = [s["session_date"] for s in sessions]
    settings = plan["settings"]
    save,finish = replay_session._pinned(output,verify)
    start = head = save("origin.json", dict(schema="HIST-15",plan=pin,base=plan["base_run"],day_credit=0))
    streams = {name:{} for name in BANDS}
    queue,months,rows,part = {},{},[],[]
    for i,r in enumerate(_source_rows(source,base,dates)):
        day = dates[i]
        used = advance(i,sessions,queue,streams,settings)
        f = decode(private_read(source/(day+".forecast.json"),r["forecast"]))
        check(f["day"]==day and f["previous"]==r["previous"] and f["research_only"] is True
              and f["through"]==(dates[i-2] if i>=2 else None)
              and (not f["model"] or (i>=2 and r["model_through"]<=dates[i-2]))
              and r["model"]==f["model"],"TUNE_ASOF")
        records = [x for x in f["records"] if x["status"] in ("PAIRED","WITHOUT_ONLY")]
        forecasts = freeze(sessions[i],f["issued"],records,streams,settings)
        issue = save(day+".issue.json",dict(day=day,previous=head,original=r["forecast"],
                         model=f["model"],through=f["through"],points=forecasts,eligible=False,day_credit=0))
        result = decode(private_read(source/(day+".results.json"),r["results"]))
        check(result["day"]==day and result["forecast"]==r["forecast"] and result["clean"]==r["clean"],
              "TUNE_MATCH")
        graded,feedback = settle(forecasts,result)
        audit_base(r,graded)
        queue[day] = feedback
        closed = dict(graded,day=day,issue=issue,source=r["results"],clean=result["clean"],
            issued=len(forecasts),applied=used,pending=len(feedback),version=f["model"],
            refit=r["refit"],cutoff=f["through"],role=r["role"],reason=r["source_gap"],
            meeting=r["meeting"],training_digest=digest(canonical(feedback)),eligible=False,day_credit=0)
        head = save(day+".close.json",closed)
        row = dict(closed,receipt=head)
        rows.append(row)
        part.append(row)
        if i+1==len(sessions) or day[:7]!=dates[i+1][:7]:
            m = day[:7]
            values = comparison(part,test=False)
            months[m] = save(m+".month.json",dict(month=m,rows=part,summary=values,head=head))
            if on_month:
                on_month(m,values)
            part = []
    check(len(rows)==502 and sorted(queue)==dates[-2:] and len(months)==24
          and sum(x["pending"]-x["applied"] for x in rows)==sum(map(len,queue.values())), "TUNE_CARRY")
    state = dict(as_of=dates[-1],through=dates[-3],head=head,plan=pin,base_checkpoint=base["state"],
                 parameters=TUNE_POLICY,streams=depth_pair.serial(streams),queue=queue,
                 model=rows[-1]["version"],eligible=False,production_changed=False,day_credit=0,orders=False)
    state_pin = save("state.json",state)
    doc = dict(schema="HIST-15",plan=pin,origin=start,head=head,months=months,state=state_pin,
               fits_reused=sum(r["refit"] for r in rows),issued=sum(r["issued"] for r in rows),
               missed=sum(r["missing"] for r in rows),applied=sum(r["applied"] for r in rows),
               queued=sum(map(len,queue.values())),sequence=len(rows),
               development=comparison(rows[:250]),stress=comparison(rows[250:]),independent=False,
               production_changed=False,promotions=0,day_credit=0,eligible=False,orders=False)
    save("summary.json",doc)
    finish()
    return doc


def restore(*, summary_pin, **inputs):
    """Recreate the projection; the referenced research checkpoint must already be authenticated."""
    from fractions import Fraction
    folder = inputs["output"]
    raw = private_read(folder/"summary.json",summary_pin)
    summary = run(verify=True,**inputs)
    check(canonical(summary)==raw,"TUNE_RESTORE")
    bundle = decode(private_read(folder/"state.json",summary["state"]))
    original = decode(private_read(inputs["source"]/"final.json",bundle["base_checkpoint"]))
    model = original["depth"]["models"]
    check(original["eligible"] is bundle["eligible"] is False and
          original["day_credit"]==bundle["day_credit"]==0 and
          original["as_of"]==bundle["as_of"] and original["cutoff"]==bundle["through"] and
          bundle["model"]==model["version"]==digest(canonical(model["models"])),
          "TUNE_CHECKPOINT")
    for streams in bundle["streams"].values():
        for record in streams.values():
            record["rates"] = {int(k):Fraction(v) for k,v in record["rates"].items()}
            record["clipped"] = {int(k):v for k,v in record["clipped"].items()}
    return bundle,model
