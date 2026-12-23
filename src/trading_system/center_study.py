"""Scheduled research of conditional means on an immutable, equal-risk price forecast."""
from datetime import timedelta
from math import fsum, isfinite, sqrt
from statistics import fmean

from . import depth_pair, late_factor, learning, midquote_fit, replay_session, risk_bands
from . import scheduled_risk, slots, training
from .core import canonical, check, digest, instant


METHOD = dict(
    schema="HIST-24",
    parent="HIST-20",
    dates=["2017-01-03","2026-08-27"],
    days=2426,
    months=116,
    source="HIST-20 market quote midpoint, old risk retained on all arms; approved development prefix only",
    clock="America/New_York; closed two-minute grids 10:02 through 15:54, next six minutes. Do not read any later observations at input.",
    lag=2,
    window=252,
    minimum=60,
    interval_window=120,
    drift_prior=252,
    slope_prior=60,
    clock_prior=504,
    drift_cap=0.02,
    clock_cap=0.015,
    upper_slope=1,
    clip_y=4,
    clip_x=0.2,
    signal="x=clip(old_mu/issued_sigma,+/-0.2), z=clip(y/issued_sigma,+/-4) for fit only. Equal full days. b=clip(Cov(x,z)/Var(x),0,1)*n/(n+60), zero if no variance; a=clip(n/(n+252)*(mean(z)-b*mean(x)),+/-0.02).",
    point="center=issued_sigma*(a+b*x), primary. Clock candidate adds n/(n+504) times difference of past half-hour residual mean and grand mean clipped at +/-0.015 in sigma units. Half-hour assigned by forecast start, 12 buckets from 10:00 to 15:59. No cost or directional rule.",
    variants="old, matched zero, slope only, drift only (shrunken raw z mean), center, clock. One set of pre-issued sigmas. Clock vs center is with-versus-without; shrinkage zero prior, rolling 252 slots of trading days including gaps. ACI recomputed separately on active center and clock. Lag two for all feedback. 10 historical scored days flags observation only.",
    scoring="Prior full days, no tuning until 60. Score only active paired outcomes, including signed incomplete prefixes with valid labels. No partial day learning. Normal and T-2 ACI 80/90; all arms likelihood, direction hits excluding zero by arm and paired nonzero only, MAE, RMSE. Equal trading day mean log score; BY across 2 periods x 2 grids x 8 contrasts. No market beta on own quote, no OFI, no h/g change, no trading.",
    periods=["development","2026"],
    grids=["all","six"],
    contrasts={"center_zero":["center","zero"],"center_old":["center","old"],"clock_center":["clock","center"],"clock_zero":["clock","zero"],"clock_old":["clock","old"],"slope_zero":["slope","zero"],"drift_zero":["drift","zero"],"old_zero":["old","zero"]},
    primary="development_all_center_zero",
    robustness="Year-by-year point estimates, HAC Bartlett 5 and S39 on successive active market days separately. Holdout, post-cutoff and live counts out. 2026 is a subset of development. Descriptive sign agreement only.",
    eligibility="same historical archive used in earlier work; not independent. Never select on this exercise; no use in production, no replay credits.",
    references=["https://www.nber.org/books-and-chapters/economic-forecasts-and-expectations-analysis-forecasting-behavior-and-performance/evaluation-economic-forecasts","https://academic.oup.com/rfs/article-abstract/21/4/1509/1567518","https://onlinelibrary.wiley.com/doi/full/10.1111/j.1540-6261.2010.01573.x"],
)

NAMES = ("old","zero","slope","drift","center","clock")
BANDS = ("center","clock")
LEVELS = ("80","90")
STEPS = risk_bands.SLOTS
TIMES = tuple(i//360-1 for i in STEPS)
BUCKETS = tuple(range(12))


def identity():
    return learning._rule_key(dict(formula=METHOD["signal"]+" "+METHOD["point"],
                                  thresholds={"status":"NOT_APPLICABLE"}))


def _clip(x,limit):
    return min(limit,max(-limit,x))


def moments(points):
    """One fully graded session. Clipping affects fitting only."""
    check(len(points)==len(STEPS),"CENTER_SUPPORT")
    groups = [[] for _ in BUCKETS]
    x,z = [],[]
    for j,(step,mean,sigma,y) in enumerate(points):
        check(step==STEPS[j] and type(step) is int and sigma>0 and
              all(map(late_factor.finite,(mean,sigma,y))),"CENTER_MOMENT")
        x.append(_clip(mean/sigma,METHOD["clip_x"]))
        z.append(_clip(y/sigma,METHOD["clip_y"]))
        groups[TIMES[j]].append((x[-1],z[-1]))
    return dict(x=fmean(x),z=fmean(z),xx=fmean(a*a for a in x),xz=fmean(a*b for a,b in zip(x,z)),
                local=[[fmean(col) for col in zip(*g)] for g in groups])


def fit(history):
    dates = [r["day"] for r in history]
    check(dates==sorted(set(dates)) and len(dates)<=METHOD["window"],"CENTER_HISTORY")
    used = [r["moments"] for r in history if r["moments"] is not None]
    n = len(used)
    active = n>=METHOD["minimum"]
    state = dict(rule=identity(),active=active,n=n,oldest=dates[0] if dates else None,
                 through=dates[-1] if dates else None)
    if not active:
        return dict(state,params=None,version=None)
    for r in used:
        check(len(r["local"])==len(BUCKETS) and
              all(late_factor.finite(r[k]) for k in ("x","z","xx","xz")) and
              all(len(b)==2 and all(map(late_factor.finite,b)) for b in r["local"]),"CENTER_FINITE")
    x,z,xx,xz = [fmean(r[k] for r in used) for k in ("x","z","xx","xz")]
    var = xx-x*x
    check(var>=-1e-14,"CENTER_VARIANCE")
    slope = (xz-x*z)/var if var>0 else 0.
    beta = min(METHOD["upper_slope"],max(0.,slope))*n/(n+METHOD["slope_prior"])
    residual = z-beta*x
    def prior(v):
        return _clip(n/(n+METHOD["drift_prior"])*v,METHOD["drift_cap"])
    local = []
    for j in BUCKETS:
        average = fmean(r["local"][j][1]-beta*r["local"][j][0] for r in used)
        local.append(_clip(n/(n+METHOD["clock_prior"])*(average-residual),METHOD["clock_cap"]))
    params = dict(beta=beta,alpha=prior(residual),drift=prior(z),local=local)
    return dict(state,params=params,version=digest(canonical(params)))


def roll(i,sessions,queue,history,streams,settings):
    lag = METHOD["lag"]
    check(sorted(queue)==[s["session_date"] for s in sessions[max(0,i-lag):i]],"CENTER_QUEUE")
    if i<lag:
        return False
    session = sessions[i-lag]
    day = session["session_date"]
    training._check_fit(instant(session["close_at"]),instant(sessions[i]["open_at"]))
    row = queue.pop(day)
    check(row["day"]==day and (not history or history[-1]["day"]<day),"CENTER_DELAY")
    history.append(dict(day=day,moments=row["moments"]))
    del history[:-METHOD["window"]]
    if row["feedback"]:
        check(row["moments"] is not None and sorted(map(int,row["feedback"]))==list(STEPS),"CENTER_BANDS")
        for step,observed in row["feedback"].items():
            check(set(observed)==set(BANDS),"CENTER_ARMS")
            for name,t in observed.items():
                replay_session._feedback(depth_pair._stream(streams,name,step),t["hits"],t,settings)
    return row["moments"] is not None


def means(mu,sigma,bucket,params):
    check(late_factor.finite(mu) and late_factor.finite(sigma) and sigma>0,"CENTER_SOURCE")
    slope = params["beta"]*_clip(mu/sigma,METHOD["clip_x"])
    value = params["alpha"]+slope
    return dict(old=mu,zero=0.,slope=sigma*slope,drift=sigma*params["drift"],center=sigma*value,
                clock=sigma*(value+params["local"][bucket]))


def freeze(session,cap,forecast,model,streams,settings):
    """The only intraday input at a grid is its own previously issued distribution."""
    day = session["session_date"]
    p = model["params"]
    check(cap==model["through"] and (cap is None or cap<session["previous_session"]) and
          model["active"] is (model["n"]>=METHOD["minimum"]) and
          (p is not None)==model["active"] and model["rule"]==identity() and
          model["version"]==(digest(canonical(p)) if p is not None else None),"CENTER_MODEL")
    if not model["active"]:
        return []
    check(len(forecast)<=len(STEPS) and (not forecast or session["session_type"]=="regular"),"CENTER_REGULAR")
    market_open,end = instant(session["open_at"]),instant(session["close_at"])
    output = []
    for j,q in enumerate(forecast):
        step = q["step"]
        at = market_open+timedelta(seconds=5*step)
        check(type(step) is int and step==STEPS[j] and at==instant(q["start"]) and
              at+slots.HORIZON==instant(q["end"])<=end,"CENTER_TIME")
        mu,sigma = q["sides"]["with"]
        values = means(mu,sigma,TIMES[j],p)
        bands = {name:scheduled_risk._interval(streams,name,step,values[name],sigma,settings) for name in BANDS}
        check(bool(bands["center"])==bool(bands["clock"]),"CENTER_ALIGNMENT")
        output.append([step,sigma,values,bands])
    return output


def _blank():
    return dict(n=0,side={name:dict(log_sum=0.,abs_sum=0.,square_sum=0.,hits=0,votes=0,h80=0,h90=0)
                          for name in NAMES},
                paired={name:dict(n=0,old=0,new=0) for name in BANDS},
                bands={name:dict(n=0,h80=0,h90=0,w80=0.,w90=0.) for name in BANDS})


def _score(target,y,sigma,values,bands):
    target["n"] += 1
    for name,mu in values.items():
        side = target["side"][name]
        m = midquote_fit._side(y,(mu,sigma))
        side["log_sum"] += m["log_score"]
        side["abs_sum"] += abs(m["error_bps"])
        side["square_sum"] += m["error_bps"]**2
        side["h80"] += int(m["covered_80"])
        side["h90"] += int(m["covered_90"])
        if y and mu:
            side["hits"] += int(m["hit"])
            side["votes"] += 1
        if name in BANDS:
            if y and mu and values["old"]:
                pair = target["paired"][name]
                pair["n"] += 1
                pair["old"] += int(y*values["old"]>0)
                pair["new"] += int(m["hit"])
            if bands[name]:
                result = target["bands"][name]
                result["n"] += 1
                for k in LEVELS:
                    lo,hi = bands[name][k]
                    check(isfinite(lo) and isfinite(hi) and lo<=mu<=hi,"CENTER_INTERVAL")
                    result["h"+k] += int(lo<=y<=hi)
                    result["w"+k] += hi-lo


def settle(day,source,held,seal,model,labels,full):
    check(digest(canonical(held))==seal and type(full) is bool and
          len(held)==(len(source) if model["active"] else 0),"CENTER_SEAL")
    totals = {g:_blank() for g in METHOD["grids"]}
    observed,feedback,missing = [],{},[]
    check(set(labels)<={p["step"] for p in source},"CENTER_OUTCOME_GRID")
    for j,p in enumerate(source):
        k = p["step"]
        mu,sigma = p["sides"]["with"]
        check(k==STEPS[j] and type(k) is int,"CENTER_ORDER")
        if held:
            step,s,values,bands = held[j]
            check(type(step) is int and step==k and late_factor.finite(s) and s==sigma and
                  canonical(values)==canonical(means(mu,sigma,TIMES[j],model["params"])),"CENTER_MATCH")
        if k not in labels:
            if held:
                missing.append(k)
            continue
        r = labels[k]
        y = r["y"]
        check(late_factor.finite(y) and r["scores"]["with"]["log_score"]==
              midquote_fit._side(y,(mu,sigma))["log_score"],"CENTER_PARENT")
        observed.append((k,mu,sigma,y))
        if not held:
            continue
        _score(totals["all"],y,s,values,bands)
        if j%3==0:
            _score(totals["six"],y,s,values,bands)
        if full:
            feedback[str(k)] = {name:dict(error_bps=(y-values[name])/s,
                hits={q:lo<=y<=hi for q,(lo,hi) in bands[name].items()} if bands[name] else None)
                for name in BANDS}
    check(not full or len(observed)==len(STEPS),"CENTER_COMPLETE")
    result = dict(grids=totals,missing=missing)
    return result,dict(day=day,moments=moments(observed) if full else None,feedback=feedback)

def delta(row,key):
    a,b = METHOD["contrasts"][key]
    return (row["side"][a]["log_sum"]-row["side"][b]["log_sum"])/row["n"] if row["n"] else None


def _group(data):
    valid = [d for d in data if d["n"]]
    if not valid:
        return None
    n = sum(v["n"] for v in valid)
    side,aci,paired = {},{},{}
    for name in NAMES:
        def total(k):
            return sum(v["side"][name][k] for v in valid)
        side[name] = dict(score=fmean(v["side"][name]["log_sum"]/v["n"] for v in valid),
            mae=total("abs_sum")/n,rmse=sqrt(total("square_sum")/n),hits=total("hits"),votes=total("votes"),
            h80=total("h80"),h90=total("h90"))
    for name in BANDS:
        aci[name] = {k:sum(v["bands"][name][k] for v in valid) for k in valid[0]["bands"][name]}
        paired[name] = {k:sum(v["paired"][name][k] for v in valid) for k in valid[0]["paired"][name]}
    return dict(days=len(valid),n=n,side=side,aci=aci,paired=paired,
                delta={k:fmean(delta(v,k) for v in valid) for k in METHOD["contrasts"]})


def summary(rows):
    check([r["day"] for r in rows]==sorted(set(r["day"] for r in rows)),"CENTER_DAYS")
    return dict(days=len(rows),input_days=sum(r["matured"] for r in rows),refits=sum(r["active"] for r in rows),
                changes=sum(r["changed"] for r in rows),issued=sum(r["issued"] for r in rows),
                missing=sum(len(r["missing"]) for r in rows),complete=sum(r["full"] for r in rows),
                grids={g:_group([r["grids"][g] for r in rows]) for g in METHOD["grids"]},
                alerts={k:sum(r["alarms"][k] for r in rows) for k in ("center_zero","center_old","clock_center")})


def review(rows):
    from .tuning_reports import hac_pairs
    reports,hac = {},{}
    for period in METHOD["periods"]:
        subset = [r for r in rows if period=="development" or r["day"][:4]==period]
        for grid in METHOD["grids"]:
            for contrast in METHOD["contrasts"]:
                name = "_".join((period,grid,contrast))
                values = {r["day"]:delta(r["grids"][grid],contrast) for r in subset}
                reports[name] = training.day_test({d:[v] for d,v in values.items()},
                                                  aggregation="mean",alternative="greater")
                hac[name] = hac_pairs({i:v for i,v in enumerate(values.values()) if v is not None},5)
    check(len(reports)==32 and METHOD["primary"] in reports,"CENTER_TESTS")
    family = training.family_tests(list(reports),reports)
    screens = {k:training.factor_screen(reports[k]["paired_sessions"],reports[k]["t"],q)
               for k,q in family["q_adjusted"].items()}
    return dict(reports=reports,family=family,hac=hac,screens=screens)


def diagnose(day,ledger,current):
    alarms = {}
    for name,values in ledger.items():
        gain = delta(current,name)
        if gain is not None:
            values.append([day,gain])
            del values[:-10]
        alarms[name] = gain is not None and training.shadow_deterioration(values)["shadow_alert"]
    return alarms
