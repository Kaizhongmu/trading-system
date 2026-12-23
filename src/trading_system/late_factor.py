"""Low frequency candidate and deterministic paired forecast using only a completed prefix."""
from __future__ import annotations

from datetime import timedelta
from math import fsum, isfinite, sqrt

from . import depth_pair, learning, midquote_fit, replay_session, scheduled_risk, training
from .core import canonical, check, digest, instant
from .observations import log_bps


NAME = "first_half_hour_to_late_six"
REF = "https://www.sciencedirect.com/science/article/pii/S0304405X18301351"
START, END, STEP, HORIZON = 4320, 4608, 24, 72
SLOTS = tuple(range(START,END+1,STEP))
INDEPENDENT_STARTS = SLOTS[::3]
NAMES = ("with","without","matched","zero")
CONTRASTS = ("without","matched","zero")
METHOD = dict(
    name=NAME,reference=REF,scope="one market ETF, research only, raw midquote not executable or adjusted",
    signal="10000*ln(M_d[359]/M_previous_regular[4679]), adjacent complete trading day only",
    clock="5-second interval END, ET wall time. Previous close and 10:00:00 proxies, no future imputation",
    windows=dict(first=START,last=END,stride=STEP,horizon=HORIZON,diagnostic=list(INDEPENDENT_STARTS)),
    basis="HIST-15 joint vs unchanged joint, no reversal of the new slope, identical sigma and g=1",
    target="residual of 6m return minus frozen joint mean, average across all 13 complete starts per day",
    fit="no intercept, clip(n/(n+30)*sum(x*residual)/sum(x*x),0,.20), zero prior",
    minimum=60,lookback=252,lag=2,prior_days=30,slope_limit=.2,shadow=10,
    lag_basis="trading sessions including gaps; previous close is input only; T-2 for learning and calibration",
    gap="no inference without feature; retain earlier predictions and missing outcomes; never fit partial day",
    variations="non-overlapping 5 starts, no post-hoc reselection, no day screen by realized volatility",
    calibration="two normalized ACI paths, same eligible days for training and scores; Gaussian also reported",
    tests="one-sided daily paired log deltas BY family by year, 5 years x 2 grids x 3 controls, 30 registered",
    metrics="log day equal, pooled MAE RMSE direction n coverage, zero fixed and same risk, t and adjusted q",
    primary="2022 all overlapping starts log score with minus without, daily means. Five-start grid secondary",
    sequence=[2020,2021,2022,2023,2024],start="empty",status="chronological reconstruction, not independent",
    limitations="news, approved prior, official close return, distributions, executable costs, comparable OFI and beta unavailable",
    approvals=False,independent=False,real_time=False,day_credit=0,orders=False)

BANDS = ("with","without")
GRIDS = {"all":SLOTS,"six":INDEPENDENT_STARTS}


def idea():
    levels = dict(status="NOT_APPLICABLE")
    learning._thresholds("new_factors",levels,False)
    return learning._rule_key(dict(formula=METHOD["signal"],thresholds=levels))


def finite(value):
    return type(value) in (int,float) and isfinite(value)


def feature(session,previous,opening):
    """The sole same-day argument is the 10:00 ET interval-end observation."""
    if session["session_type"]!="regular" or previous is None or opening is None:
        return None
    check(previous["day"]==session["previous_session"] and previous["complete"] is True
          and previous["regular"] is True and previous["end"]==4680 and opening["end"]==360
          and opening["day"]==session["session_date"],"LATE_FEATURE_CLOCK")
    return log_bps(previous["mid"],opening["mid"])


def fit(history):
    """One observation per training day. Missing sessions still consume the rolling window."""
    return _fit(history, moment, idea(), METHOD)


def moment(pair):
    x,y = pair
    check(finite(x) and finite(y),"LATE_NUMERIC")
    return x*x, x*y


def _fit(history, transform, key, method):
    check(len(history)<=method["lookback"] and [x["day"] for x in history]==
          sorted(set(x["day"] for x in history)),"LATE_ORDER")
    sample = [x for x in history if x["pair"] is not None]
    n = len(sample)
    sums = [transform(r["pair"]) for r in sample]
    xx,xy = zip(*sums) if sums else ([],[])
    den,num = fsum(xx),fsum(xy)
    check(isfinite(den) and isfinite(num),"LATE_FIT")
    active = n>=method["minimum"] and den>0
    slope = min(method["slope_limit"],max(0.,n/(n+method["prior_days"])*num/den)) if active else None
    result = dict(n=n,xx=den,xy=num,slope=slope,active=active,rule=key,
                  training_start=sample[0]["day"] if n else None,through=sample[-1]["day"] if n else None,
                  evidence=digest(canonical(sample)))
    return dict(result,version=digest(canonical(result)) if active else None)


def advance(i,market,history,pending,streams,settings,*,slots=SLOTS):
    if i<2:
        check(not history and len(pending)==i,"LATE_WARMUP")
        return 0
    s = market[i-2]
    d = s["session_date"]
    check(sorted(pending)==[d,market[i-1]["session_date"]] and
          (not history or history[-1]["day"]==s["previous_session"]),"LATE_DELAY")
    training._check_fit(instant(s["close_at"]),instant(market[i]["open_at"]))
    item = pending.pop(d)
    check(item["day"]==d and (item["pair"] is None or s["session_type"]=="regular"),"LATE_TRAIN")
    history.append(dict(day=d,pair=item["pair"]))
    labels = item["labels"]
    check(not labels or (item["pair"] is not None and sorted(map(int,labels))==list(slots)),
          "LATE_FEEDBACK")
    for key,pair in labels.items():
        check(set(pair)==set(BANDS),"LATE_BANDS")
        for name,value in pair.items():
            replay_session._feedback(depth_pair._stream(streams,name,key),value["hits"],value,settings)
    return len(labels)


def freeze(session,points,model,x,streams,settings):
    if x is None or not model["active"]:
        return []
    slope = model["slope"]
    check(session["session_type"]=="regular" and finite(x) and finite(slope)
          and 0<=slope<=METHOD["slope_limit"] and model["n"]>=METHOD["minimum"]
          and model["through"]<session["previous_session"],"LATE_MODEL")
    result = []
    for r in points:
        k = r["step"]
        if k<START:
            continue
        check(len(result)<len(SLOTS) and k==SLOTS[len(result)] and r["route"] in ("PAIRED","WITHOUT_ONLY"),
              "LATE_GRID")
        result.append(_forecast(session,r,slope*x,streams,settings))
    return result


def _forecast(session,r,shift,streams,settings,*,multiplier=1.):
    k = r["step"]
    start = instant(session["open_at"])+timedelta(seconds=5*k)
    end = start+timedelta(seconds=5*HORIZON)
    check(end<=instant(session["close_at"]),"LATE_HORIZON")
    mu,sigma = r["sides"]["joint"]
    zero = r["sides"]["zero"]
    check(finite(mu) and finite(sigma) and sigma>0 and finite(mu+shift)
          and r["sides"]["matched"]==[0.,sigma] and zero[0]==0.
          and finite(zero[1]) and zero[1]>0,"LATE_DISTRIBUTION")
    width = sigma*multiplier
    check(finite(width) and width>0,"BAND_SIGMA")
    dist = {"with":[mu+shift,width],"without":[mu,sigma],"matched":[0.,width],"zero":list(zero)}
    bands = {a:scheduled_risk._interval(streams,a,k,*dist[a],settings) for a in BANDS}
    check(bool(bands["with"])==bool(bands["without"]),"LATE_COMMON_BAND")
    return dict(step=k,start=start.isoformat(),end=end.isoformat(),sides=dist,bands=bands)


def settle(day,issued,points,x,labels):
    """Feedback opens only after issue. Price gaps after a forecast never retract it."""
    clean = labels["clean"]
    check(day==labels["day"] and type(clean) is bool,"LATE_DAY")
    keys = [r["step"] for r in issued]
    tail = [r for r in points if r["step"]>=START]
    check(keys==list(SLOTS[:len(keys)]) and (not issued or keys==[r["step"] for r in tail])
          and (not clean or not tail or len(tail)==len(SLOTS)),"LATE_PAIR")
    pairs,missing = _labels(labels)
    actual,errors = {},[]
    for r in tail:
        k = r["step"]
        if k in missing:
            continue
        key = str(k)
        check(key in pairs and key not in actual,"LATE_LABEL_KEY")
        y = pairs[key]["without"]["actual_bps"]
        check(finite(y) and pairs[key]["zero"]["actual_bps"]==y,"LATE_ACTUAL")
        errors.append(y-r["sides"]["joint"][0])
        actual[key] = y
    if clean and len(errors)==len(SLOTS) and x is not None:
        pair = [x,fsum(errors)/len(SLOTS)]
    else:
        pair = None
    return _grade(day,issued,actual,missing,pair)


def _labels(labels):
    clean = labels["clean"]
    pairs = {}
    for k in ("scores","base"):
        for step,values in labels[k].items():
            check(step not in pairs,"LATE_DUPLICATE")
            pairs[step] = values
    missing = set(labels["missing"])
    check(len(missing)==len(labels["missing"]) and not (missing & set(map(int,pairs)))
          and not (clean and missing),"LATE_MISSING")
    return pairs,missing


def _grade(day,issued,actual,missing,pair):
    updates = {}
    graded,absent = [],[]
    for issue in issued:
        k = issue["step"]
        key = str(k)
        if k in missing:
            absent.append(k)
            continue
        y = actual[key]
        scores = {}
        for name in NAMES:
            mu,sigma = issue["sides"][name]
            scores[name] = midquote_fit._side(y,(mu,sigma))
            scores[name]["voted"] = bool(y) and bool(mu)
            if name in BANDS:
                band = issue["bands"][name]
                hit = {q:lo<=y<=hi for q,(lo,hi) in band.items()} if band else None
                scores[name]["aci"] = hit
                if pair is not None:
                    updates.setdefault(key,{})[name] = dict(error_bps=(y-mu)/sigma,hits=hit)
        graded.append(dict(step=k,y=y,scores=scores))
    return graded,absent,dict(day=day,pair=pair,labels=updates)


def total(items):
    result = {}
    for name in NAMES:
        data = [r["scores"][name] for r in items]
        values = dict(log=fsum(v["log_score"] for v in data),absolute=fsum(abs(v["error_bps"]) for v in data),
                      square=fsum(v["error_bps"]**2 for v in data),
                      hits=sum(v["hit"] is True for v in data),
                      votes=sum(v["voted"] for v in data))
        for q in ("80","90"):
            values["gaussian"+q] = sum(int(v["covered_"+q]) for v in data)
        if name in BANDS:
            hits = [v["aci"] for v in data if v["aci"]]
            values.update(intervals=len(hits),h80=sum(int(v["80"]) for v in hits),
                          h90=sum(int(v["90"]) for v in hits))
        result[name] = values
    return dict(n=len(items),sides=result)


def compare(row):
    n = row["n"]
    a,b,z = (row["sides"][k] for k in ("with","without","zero"))
    check(n>0,"LATE_EMPTY")
    return dict(n=n,gain=(a["log"]-b["log"])/n,zero=(a["log"]-z["log"])/n,
                with_sum=a["absolute"],without_sum=b["absolute"])

def summary(rows,grid="all"):
    daily = [r[grid] for r in rows if r[grid]["n"]]
    n = sum(a["n"] for a in daily)
    side = {}
    for name in NAMES:
        def acc(field):
            return sum(a["sides"][name][field] for a in daily)
        votes,hits = acc("votes"),acc("hits")
        check(0<=hits<=votes<=n,"LATE_DIRECTION")
        values = dict(log=fsum(a["sides"][name]["log"]/a["n"] for a in daily)/len(daily) if daily else None,
                      mae=acc("absolute")/n if n else None,rmse=sqrt(acc("square")/n) if n else None,
                      hits=hits,votes=votes,hit=hits/votes if votes else None)
        for q in ("80","90"):
            values["gaussian"+q] = acc("gaussian"+q)/n if n else None
        if name in BANDS:
            size = acc("intervals")
            values.update(intervals=size,aci80=acc("h80")/size if size else None,aci90=acc("h90")/size if size else None)
        side[name] = values
    check(side["with"]["intervals"]==side["without"]["intervals"]<=n,"LATE_COVERAGE")
    return dict(scored=n,days=len(daily),sides=side,
                contrasts={k:side["with"]["log"]-side[k]["log"] if n else None for k in CONTRASTS})


def tests(rows):
    return _tests(rows,METHOD["sequence"],GRIDS,"2022_all_without",30)


def _tests(rows,sequence,grids,primary,size):
    reports = {}
    for year in sequence:
        part = [r for r in rows if r["day"][:4]==str(year)]
        for grid in grids:
            for name in CONTRASTS:
                deltas = {}
                for r in part:
                    x = r[grid]
                    side = x["sides"]
                    if x["n"]:
                        deltas[r["day"]] = [(side["with"]["log"]-side[name]["log"])/x["n"]]
                key = f"{year}_{grid}_{name}"
                reports[key] = training.day_test(deltas,aggregation="mean",alternative="greater")
    family = training.family_tests(list(reports),reports)
    check(family["registered"]==size and primary in reports,"LATE_FAMILY")
    for key,report in reports.items():
        q = family["q_adjusted"].get(key)
        report.update(q=q,screen=q is not None and
                      training.factor_screen(report["paired_sessions"],report["t"],q))
    return dict(primary=primary,reports=reports,family=family,promotion=False,day_credit=0)
