"""Conditional residual scales for sealed six-minute market forecasts. No live path."""
from datetime import timedelta
from math import exp, fsum, isfinite, log, sqrt

from . import depth_pair, learning, midquote_fit, replay_session, risk_bands
from . import scheduled_risk, slots, training
from .core import canonical, check, digest, instant

METHOD = {
    "schema": "HIST-27",
    "parent": "HIST-20",
    "start": "2017-01-03",
    "end": "2026-08-27",
    "days": 2426,
    "months": 116,
    "study": "conditional scale for already viewed midpoint archive. Fixed mean, no labels or price rows beyond authorized prefix, no real-time credit.",
    "hypothesis": "Does adapting residual variance by clock segment and current issued sigma versus its past same-clock reference improve the distribution over the existing conditional forecast?",
    "basis": "https://www.kellogg.northwestern.edu/faculty/todorov/htm/papers/tod.pdf",
    "horizon_minutes": 6,
    "step_minutes": 2,
    "open_grid": "10:02",
    "last": "15:54",
    "lag": 2,
    "prior_days": 20,
    "half_life": 10,
    "min_reference": 10,
    "reference": "exp(EWMA(log(issued risk) over complete same-slot sessions, gaps consume age))",
    "groups": "before 11, 11 until 15, 15 through last regular slot ET. ratio below 0.8, through 1.25 inclusive, above 1.25",
    "edges": [
        0.8,
        1.25
    ],
    "window": 120,
    "minimum": 60,
    "min_mass": 10,
    "prior": 30,
    "fast": 15,
    "slow": 60,
    "limits": [
        0.8,
        1.25
    ],
    "z_cap": 6,
    "moment": "Full active-parent session with valid reference only. Count and sum of min(squared standardized error,36) per cell. Average over total slots in that block, or all slots for global and level. Equal session weights including zero shares. With mass <10 use one, otherwise sqrt((sum_losses+prior)/(sum_mass+prior)), bounded. No clipping when scoring.",
    "arms": "primary,fast,slow: clock times level. time: clock only. level: rank only. global: no grouping. base: unchanged. zero: zero mean with primary scale. Primary ACI only, existing specification, full days, 120 errors.",
    "tests": "BY across all planned estimable tests with unestimable contrasts reported. Whole history and 2026 development prefix; every slot and every third slot starting 10:02. Primary vs base, zero, time, level, global. Fast and slow vs base. 28 planned. S39 primary vs base and matched zero on paired all-slot days. HAC5 sensitivity.",
    "primary": "2026_all_primary_base",
    "holdout_access": False,
    "day_credit": 0,
    "orders": False,
    "eligible": False,
    "production": False,
    "independent": False
}
STEPS = risk_bands.SLOTS
BLOCKS = tuple(0 if s < 1080 else 1 if s < 3960 else 2 for s in STEPS)
SIZES = tuple(BLOCKS.count(b) for b in range(3))
ARMS = ("primary","base","zero","time","level","global","fast","slow")
CELLS = tuple(range(9))


def rule():
    levels = {"status":"NOT_APPLICABLE"}
    learning._thresholds("new_factors",levels,False)
    return learning._rule_key(dict(formula=METHOD["hypothesis"],thresholds=levels))


def _finite(v):
    return type(v) in (float,int) and isfinite(v)


def _reference(history):
    rows = [(2.**(-age / METHOD["half_life"]),r["sigma"])
            for age,r in enumerate(reversed(history[-METHOD["prior_days"]:])) if r["sigma"] is not None]
    if len(rows)<METHOD["min_reference"]:
        return None
    check(all(len(v)==len(STEPS) and all(_finite(x) and x>0 for x in v) for _,v in rows),
          "PHASE_REFERENCE")
    total = fsum(w for w,_ in rows)
    return [exp(fsum(w*log(v[i]) for w,v in rows)/total) for i in range(len(STEPS))]


def _cell(j, sigma, ref):
    check(_finite(sigma) and sigma>0 and _finite(ref) and ref>0,"PHASE_RISK")
    low,high = METHOD["edges"]
    level = 0 if sigma<low*ref else 2 if sigma>high*ref else 1
    return 3*BLOCKS[j]+level


def _daily(cells):
    check(len(cells)==9,"PHASE_CELLS")
    for b in range(3):
        part = cells[b*3:b*3+3]
        check(all(type(n) is int and n>=0 and _finite(s) and 0<=s<=METHOD["z_cap"]**2*n
                  for n,s in part) and sum(n for n,_ in part)==SIZES[b],"PHASE_COUNTS")
    return cells


def _table(values):
    sums = [[fsum(r[c][side] for r in values) for side in range(2)] for c in CELLS]

    def ratio(group, size, prior):
        n = fsum(sums[c][0] for c in group)/size
        total = fsum(sums[c][1] for c in group)/size
        lo,hi = METHOD["limits"]
        return 1. if n<METHOD["min_mass"] else min(hi,max(lo,sqrt((total+prior)/(n+prior))))

    table = []
    for c in CELLS:
        b,level = divmod(c,3)
        p = METHOD["prior"]
        main = ratio([c],SIZES[b],p)
        table.append(dict(primary=main,zero=main,base=1.,
                          fast=ratio([c],SIZES[b],METHOD["fast"]),
                          slow=ratio([c],SIZES[b],METHOD["slow"]),
                          time=ratio(range(b*3,b*3+3),SIZES[b],p),
                          level=ratio(range(level,9,3),len(STEPS),p),
                          **{"global":ratio(CELLS,len(STEPS),p)}))
    return table


def fit(history):
    days = [r["day"] for r in history]
    check(days==sorted(set(days)) and len(days)<=METHOD["window"],"PHASE_HISTORY")
    data = [_daily(r["cells"]) for r in history if r["cells"] is not None]
    ref = _reference(history)
    active = len(data)>=METHOD["minimum"] and ref is not None
    table = _table(data) if active else None
    version = digest(canonical([table,ref])) if active else None
    return dict(active=active,n=len(data),through=days[-1] if days else None,
                oldest=days[0] if days else None,ref=ref,table=table,rule=rule(),version=version)


def advance(i,sessions,queue,history,streams,settings):
    lag = METHOD["lag"]
    check(sorted(queue)==[s["session_date"] for s in sessions[max(0,i-lag):i]],"PHASE_QUEUE")
    if i<lag:
        return False
    session = sessions[i-lag]
    day = session["session_date"]
    training._check_fit(instant(session["close_at"]),instant(sessions[i]["open_at"]))
    past = queue.pop(day)
    check(past["day"]==day and (not history or history[-1]["day"]<day),"PHASE_DELAY")
    history.append({k:past[k] for k in ("day","cells","sigma")})
    del history[:-METHOD["window"]]
    obs = past["feedback"]
    if obs:
        check(past["cells"] is not None and set(obs)=={str(s) for s in STEPS},"PHASE_FEEDBACK")
        for step,row in obs.items():
            state = depth_pair._stream(streams,"primary",step)
            replay_session._feedback(state,row["hits"],row,settings)
    return past["cells"] is not None


def distributions(j,mu,sigma,fit):
    """Conditional on the current issued scale and immutable prior table only."""
    c = _cell(j,sigma,fit["ref"][j])
    sd = {k:sigma*fit["table"][c][k] for k in ARMS}
    check(_finite(mu) and all(_finite(x) and x>0 for x in sd.values()) and
          sd["zero"]==sd["primary"] and sd["base"]==sigma,"PHASE_DISTRIBUTIONS")
    return c,sd


def freeze(session,cap,forecast,model,streams,settings):
    ref,table = model["ref"],model["table"]
    live = model["active"]
    check(cap==model["through"] and (cap is None or cap<session["previous_session"])
          and live is (model["n"]>=METHOD["minimum"] and ref is not None)
          and (table is not None)==live and model["rule"]==rule()
          and model["version"]==(digest(canonical([table,ref])) if live else None),"PHASE_VERSION")
    check(len(forecast)<=len(STEPS) and (not forecast or session["session_type"]=="regular"),
          "PHASE_REGULAR")
    left,right = instant(session["open_at"]),instant(session["close_at"])
    issued = []
    for j,q in enumerate(forecast):
        step = q["step"]
        t = left+timedelta(seconds=5*STEPS[j])
        check(type(step) is int and step==STEPS[j] and t==instant(q["start"]) and
              t+slots.HORIZON==instant(q["end"])<=right,"PHASE_CLOCK")
        mu,sigma = q["sides"]["with"]
        check(_finite(mu) and _finite(sigma) and sigma>0,"PHASE_ORIGIN")
        if live:
            cell,sd = distributions(j,mu,sigma,model)
            aci = scheduled_risk._interval(streams,"primary",step,mu,sd["primary"],settings)
            issued.append(dict(step=step,mu=mu,cell=cell,sd=sd,aci=aci))
    return issued

def settle(day,forecast,points,pin,model,labels,full):
    """Accumulate only complete days for updates, score every issued and resolved item."""
    check(pin==digest(canonical(points)) and type(full) is bool and
          len(points)==(len(forecast) if model["active"] else 0) and
          set(labels)<={x["step"] for x in forecast} and
          all(type(k) is int for k in labels),"PHASE_SEAL")
    check(not full or len(forecast)==len(labels)==len(STEPS),"PHASE_FULL")
    risk,observed,feedback = [],{},{}
    cells = [[0,0.] for _ in CELLS] if full and model["ref"] is not None else None
    for j,q in enumerate(forecast):
        step = q["step"]
        mu,sigma = q["sides"]["with"]
        check(type(step) is int and step==STEPS[j] and _finite(mu) and _finite(sigma) and sigma>0,
              "PHASE_PARENT")
        risk.append(sigma)
        if points:
            item = points[j]
            cell,sd = distributions(j,mu,sigma,model)
            check(canonical([item["step"],item["mu"],item["cell"],item["sd"]])
                  ==canonical([step,mu,cell,sd]),"PHASE_MATCH")
        if step not in labels:
            continue
        row = labels[step]
        y = row["y"]
        check(_finite(y) and row["scores"]["with"]["log_score"]==midquote_fit._side(y,(mu,sigma))["log_score"],
              "PHASE_PARENT_SCORE")
        if cells is not None:
            tab = cells[_cell(j,sigma,model["ref"][j])]
            tab[0] += 1
            tab[1] += min(abs((y-mu)/sigma),METHOD["z_cap"])**2
        if points:
            observed[step] = y
            if full:
                bands = item["aci"]
                hits = {k:lo<=y<=hi for k,(lo,hi) in bands.items()} if bands else None
                feedback[str(step)] = dict(error_bps=(y-mu)/sd["primary"],hits=hits)
    if cells is not None:
        _daily(cells)
    return observed,dict(day=day,sigma=risk if full else None,cells=cells,feedback=feedback)


def monitor(day,queue,grid):
    alarms = {}
    for name,values in queue.items():
        if grid["n"]:
            scores = grid["side"]
            gain = scores["primary"]["log_score"]-scores[name]["log_score"]
            values.append([day,gain])
            del values[:-10]
        alarms[name] = bool(grid["n"]) and training.shadow_deterioration(values)["shadow_alert"]
    return alarms
