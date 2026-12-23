"""HIST-21. Prequential daily location pooling with the issued HIST-17 scale."""
from math import exp, fsum, isclose
from statistics import fmean

from . import daily_tuning as daily, depth_pair, replay_session, scheduled_risk, training
from .core import canonical, check, digest
from .intraday_tuning import _coverage, _numeric

COMPONENTS = ("matched","matched_beta","joint","drift")
CONTROLS = ("matched","matched_beta","joint","fixed","drift","zero","beta","base")
SIDES = ("mix",*CONTROLS)
METHOD = dict(
    schema="HIST-21",label="daily raw close log bps, historical issuer panel",
    parent="HIST-17 after restricted daily-prefix replay only",first="2025-01-02",end="2026-08-27",
    length=414,lag=2,split=250,issuers=4,minimum=30,lookback=120,prior=60,
    components=list(COMPONENTS),comparators=list(CONTROLS),half_life=60,
    drift="pooled mean of each complete day mean clip(y/issued_joint_sigma,-2.5,2.5); "
          "shrink to 0 with 60 zero days; clip to +/-0.1 and multiply by the issued joint sigma",
    limit=2.5,cap=.1,uniform_share=.001,
    evidence="daily issuer mean Gaussian log score minus equal-risk zero; T-2 complete day values; "
             "weight=2^(-session_age/60) over 120 sessions; softmax, then 0.001 pooled equally",
    forecast="weighted component means with unmodified joint sigma. Equal weights and drift checked separately",
    fallback="use exact historical joint until 30 complete days. Keep inactive component scores for learning",
    sensitive="fixed equal weights vs adaptive and fitted pooled drift vs adaptive. No post-run reselection",
    primary="2026_matched",unit="issuer scores averaged within day; equal day log; two years by eight controls BY",
    coverage="per-issuer candidate ACI with historical S22/T14 settings. Original joint interval for reference",
    scope="previously examined development history, four retrospective issuers, no contemporaneous universe",
    analysis="no independent evidence; no cost-adjusted claim, execution, credit or use as live forecast",
    references=["https://sites.stat.washington.edu/people/raftery/Research/PDF/Karny2010.pdf",
                "https://otexts.com/fpp3/combinations.html"],
    orders=False,production=False,eligible=False,independent=False,day_credit=0,holdout_access=False)


SHARED = ("matched","matched_beta","joint","zero","beta","base")


def _weights(gains):
    high = max(gains.values())
    odds = {k:exp(gains[k]-high) for k in COMPONENTS}
    total = fsum(odds.values())
    share = METHOD["uniform_share"]
    return {k:(1-share)*v/total+share/len(odds) for k,v in odds.items()}


def fit(history):
    """A missing day still consumes a session of the trailing window and of decay."""
    rows = history[-METHOD["lookback"]:]
    dates = [r["day"] for r in rows]
    check(dates==sorted(set(dates)),"POOL_ORDER")
    obs = []
    for age,r in enumerate(reversed(rows)):
        score = r["gains"]
        if score is None:
            check(r["z"] is None,"POOL_EMPTY")
            continue
        check(set(score)==set(COMPONENTS) and all(_numeric(x) for x in score.values())
              and score["matched"]==0 and _numeric(r["z"]) and abs(r["z"])<=METHOD["limit"],
              "POOL_GAINS")
        obs.append((2.**(-age/METHOD["half_life"]),r))
    n = len(obs)
    gains = {k:fsum(w*r["gains"][k] for w,r in obs) for k in COMPONENTS}
    d = fsum(r["z"] for _,r in obs)/(n+METHOD["prior"])
    limit = METHOD["cap"]
    return dict(n=n,drift=max(-limit,min(limit,d)),active=n>=METHOD["minimum"],
                weights=_weights(gains))


def combine(sides,params):
    """All point controls share one issued scale except the three raw historical arms."""
    check(all(len(sides[k])==2 and all(_numeric(x) for x in sides[k]) and sides[k][1]>0
              for k in SHARED),"POOL_POINT")
    mu,sig = sides["joint"]
    beta,s = sides["beta"]
    check(sides["matched"]==[0.,sig] and sides["matched_beta"]==[beta,sig]
          and sides["zero"]==[0.,s] and sides["base"][1]==s,"POOL_SCALES")
    weights = params["weights"]
    check(type(params["n"]) is int and 0<=params["n"]<=METHOD["lookback"]
          and params["active"] is (params["n"]>=METHOD["minimum"])
          and _numeric(params["drift"]) and abs(params["drift"])<=METHOD["cap"]
          and set(weights)==set(COMPONENTS)
          and all(_numeric(w) and 0<w<=1 for w in weights.values())
          and isclose(fsum(weights.values()),1.,rel_tol=0.,abs_tol=1e-14),"POOL_MODEL")
    controls = {k:list(sides[k]) for k in SHARED}
    controls["drift"] = [params["drift"]*sig,sig]
    average = fmean(controls[k][0] for k in COMPONENTS)
    mean = fsum(weights[k]*controls[k][0] for k in COMPONENTS) if params["active"] else mu
    return dict(controls,mix=[mean,sig],fixed=[average,sig])


def release(day,record,streams,settings):
    obs = record["feedback"]
    check(record["day"]==day and len(obs)==(0 if record["gains"] is None else METHOD["issuers"]),
          "POOL_MATURITY")
    for name,label in obs.items():
        replay_session._feedback(depth_pair._stream(streams,"mix",name),label["hits"],label,settings)


def freeze(day,cap,parent,history,streams,settings):
    names = sorted(parent["forecasts"])
    check(parent["day"]==day and len(names) in (0,METHOD["issuers"])
          and (not names or parent["until"]==cap)
          and (history[-1]["day"] if history else None)==cap
          and (cap is None or cap<day),"POOL_PREFIX")
    params = fit(history)
    points = {}
    for name in names:
        raw = parent["forecasts"][name]
        sides = combine(raw["sides"],params)
        interval = scheduled_risk._interval(streams,"mix",name,*sides["mix"],settings)
        check((interval is None)==(raw["bands"]["joint"] is None),"POOL_ACI_MATCH")
        points[name] = dict(sides=sides,band=interval)
    return dict(day=day,through=cap,params=params,version=digest(canonical(params)),forecasts=points)


def settle(issued,pin,labels,original):
    check(digest(canonical(issued))==pin,"POOL_CHANGED_AFTER_OPEN")
    points = issued["forecasts"]
    n = len(points)
    check(set(points)==set(labels) and n in (0,METHOD["issuers"]) and n==original["n"]
          and original["day"]==issued["day"],"POOL_PAIR")
    side = {k:dict(log_sum=0.,abs_sum=0.,square_sum=0.,votes=0,hits=0) for k in SIDES}
    cover = _coverage()
    zscores,feedback = [],{}
    for name in sorted(points):
        p = points[name]
        y = labels[name]["actual_bps"]
        check(_numeric(y),"POOL_TARGET")
        check(canonical(p["sides"])==canonical(combine(p["sides"],issued["params"])),"POOL_COUNTERFACTUAL")
        for k in SIDES:
            daily._score(y,p["sides"][k],side[k])
        m,sigma = p["sides"]["mix"]
        zscores.append(min(METHOD["limit"],max(-METHOD["limit"],y/sigma)))
        hits = None
        if p["band"] is not None:
            hits = {}
            cover["n"] += 1
            for q in ("80","90"):
                lo,hi = p["band"][q]
                check(_numeric(lo) and _numeric(hi) and lo<=m<=hi,"POOL_BAND")
                hits[q] = lo<=y<=hi
                cover["h"+q] += int(hits[q])
                cover["w"+q] += hi-lo
        feedback[name] = dict(error_bps=(y-m)/sigma,hits=hits)
    check(all(canonical(side[k])==canonical(original["side"][k]) for k in SHARED)
          and cover["n"]==original["bands"]["joint"]["n"],"POOL_LEDGER")
    gains = {k:(side[k]["log_sum"]-side["matched"]["log_sum"])/n for k in COMPONENTS} if n else None
    update = dict(day=issued["day"],feedback=feedback,gains=gains,z=fmean(zscores) if n else None)
    bands = dict(mix=cover,joint=original["bands"]["joint"],native=original["bands"]["native"])
    return dict(day=issued["day"],n=n,side=side,bands=bands),update


def aggregate(rows):
    return daily._summary(rows,False,SIDES,("mix","joint"),{k:("mix",k) for k in CONTROLS})


def family(rows):
    years,tests = {},{}
    for year in ("2025","2026"):
        part = [r for r in rows if r["day"][:4]==year]
        years[year] = aggregate(part)
        for k in CONTROLS:
            pairs = {r["day"]:[(r["side"]["mix"]["log_sum"]-r["side"][k]["log_sum"])/r["n"]]
                     for r in part if r["n"]}
            tests[year+"_"+k] = training.day_test(pairs,aggregation="mean",alternative="greater")
    joint = training.family_tests(list(tests),tests)
    screens = {k:training.factor_screen(tests[k]["paired_sessions"],tests[k]["t"],q)
               for k,q in joint["q_adjusted"].items()}
    return dict(years=years,tests=tests,family=joint,screens=screens)
