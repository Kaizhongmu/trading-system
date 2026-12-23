"""HIST-19. Confirmed buckets only. Keep the baseline for every abstention."""
from __future__ import annotations

from collections import deque
from math import fsum

from . import flow_signal, late_factor as shared, learning, seasonality
from .core import check

NAME = "net_buyer_dollars_six"
REF = "https://www.sciencedirect.com/science/article/pii/S0304405X07001833"
START, END, STEP, HORIZON = 384, 4608, 24, 72
SLOTS = tuple(range(START, END+1, STEP))
GRIDS = {"all": SLOTS, "six": SLOTS[::3]}
METHOD = dict(
    name=NAME, reference=REF, scope="market ETF research, end-interval midpoint, no executable or adjusted claims",
    signal="int(sum(mid_i*signed_volume_i)>0)-E20h10(flag), 72 closed 5s records (t-6m,t]",
    clock="NY wall clock interval end, first 10:02, last 15:54 ET, six minutes forward",
    proxy="signed shares times end mid approximate net dollar sign, no OFI, no inference on same-window R2",
    gap="null signed allowed only if no trades and zero dollars. Missing, invalid or empty 6m flow abstains",
    normal="binary centered at same slot across last 20 regular sessions T-2, EWMA HL10; sigma Fourier R02",
    basis="HIST-15 joint fixed, g=1, matched scale with vs without, control matched zero and native zero",
    target="(y-mu_joint)/sigma_joint; daily mean x*residual and x*x, full valid days only",
    fit="no intercept, beta=clip(n/(n+30)*sum(day_xy)/sum(day_xx),0,0.20), mean shift=sigma_joint*beta*x",
    minimum=60, lookback=252, lag=2, prior_days=30, slope_limit=.2, shadow=10,
    eligibility="keep gaps on exchange clock. No partial day training or ACI updates. No retroactive removal",
    windows=dict(first=START, last=END, stride=STEP, horizon=HORIZON, independent_stride=72),
    sequence=[2017,2018,2019], start="empty", development=2018,
    primary="2019_all_without", secondary="every third slot. 2017 initial warmup, 2018 development, 2019 fixed",
    tests="paired equal-day log gain one-sided BY across years x two grids x three controls; 18 registered",
    metrics="pooled MAE RMSE nonzero direction; Gaussian and ACI80/90 T-2; log day equal",
    status="historical reconstruction in an earlier uninspected period, not a new forward or independent test",
    limitations="news, company ratings, opening priors, OFI, independent beta and executable costs unavailable",
    production=False, orders=False, day_credit=0)

BANDS = shared.BANDS


def idea():
    levels = dict(status="NOT_APPLICABLE")
    learning._thresholds("new_factors",levels,False)
    return learning._rule_key(dict(formula=METHOD["signal"],thresholds=levels))


def moment(pair):
    xx,xy = pair
    check(shared.finite(xx) and shared.finite(xy) and 0<=xx<=1,"FLOW_PAIR")
    return xx,xy


def fit(history):
    return shared._fit(history,moment,idea(),METHOD)


def advance(i,market,history,pending,streams,settings):
    return shared.advance(i,market,history,pending,streams,settings,slots=SLOTS)


class Window:
    """Keep one extra regular day because eligibility is measured in exchange sessions."""

    def __init__(self,rule):
        check(rule["sessions"]==20 and rule["half_life_sessions"]==10
              and SLOTS==tuple(flow_signal.SLOTS),"FLOW_HISTORY")
        self.rule = rule
        self.rows = deque(maxlen=rule["sessions"]+1)

    def features(self,session,tape):
        if session["session_type"]!="regular":
            return {}
        check(not self.rows or self.rows[-1]["day"]<session["session_date"],"FLOW_ORDER")
        history = [r for r in self.rows if r["day"]<session["previous_session"]][-self.rule["sessions"]:]
        result = {}
        for step in SLOTS:
            if step not in tape["flow"]:
                continue
            key = str(step)
            z = seasonality.centered_flag(tape["flow"][step],[r["flags"].get(key) for r in history],self.rule)
            if z is not None:
                result[key] = z
        return result

    def finish(self,session,tape):
        # Final quality controls tomorrow's history, never this morning's forecasts.
        if session["session_type"]=="regular":
            day = session["session_date"]
            check(not self.rows or self.rows[-1]["day"]<day,"FLOW_REPEAT")
            keep = tape["flow"] if tape["complete"] else {}
            self.rows.append(dict(day=day,flags={str(k):v for k,v in keep.items()}))


def freeze(session,points,model,x,streams,settings):
    if not x or not model["active"]:
        return []
    slope = model["slope"]
    check(session["session_type"]=="regular" and shared.finite(slope)
          and 0<=slope<=METHOD["slope_limit"] and model["n"]>=METHOD["minimum"]
          and model["through"]<session["previous_session"],"FLOW_MODEL")
    result = []
    for i,r in enumerate(points):
        step = r["step"]
        check(i<len(SLOTS) and step==SLOTS[i] and r["route"] in ("PAIRED","WITHOUT_ONLY"),"FLOW_GRID")
        key = str(step)
        if key not in x:
            continue
        value = x[key]
        check(shared.finite(value) and abs(value)<=1,"FLOW_INPUT")
        sigma = r["sides"]["joint"][1]
        result.append(shared._forecast(session,r,sigma*slope*value,streams,settings))
    return result


def settle(day,issued,points,x,labels):
    clean = labels["clean"]
    check(day==labels["day"] and type(clean) is bool,"FLOW_DAY")
    steps = [r["step"] for r in points]
    check(steps==list(SLOTS[:len(steps)]) and (not clean or not steps or len(steps)==len(SLOTS))
          and (not issued or [r["step"] for r in issued]==[t for t in steps if str(t) in x]),"FLOW_ISSUED")
    pairs,missing = shared._labels(labels)
    check(set(steps)==set(map(int,pairs))|missing,"FLOW_SUPPORT")
    actual,xx,xy = {},[],[]
    for r in points:
        step = r["step"]
        if step in missing:
            continue
        key = str(step)
        y = pairs[key]["without"]["actual_bps"]
        check(shared.finite(y) and pairs[key]["zero"]["actual_bps"]==y,"FLOW_ACTUAL")
        actual[key] = y
        if key in x:
            v = x[key]
            mu,sigma = r["sides"]["joint"]
            check(shared.finite(v) and abs(v)<=1 and shared.finite(mu) and shared.finite(sigma)
                  and sigma>0, "FLOW_SCALE")
            xx.append(v*v)
            xy.append(v*((y-mu)/sigma))
    n = len(SLOTS)
    pair = [fsum(xx)/n,fsum(xy)/n] if clean and len(xx)==n else None
    return shared._grade(day,issued,actual,missing,pair)


def reason(session,tape,x,baseline,model):
    if session["session_type"]!="regular":
        return "SHORT_SESSION_EXCLUDED"
    if not tape["complete"]:
        return "INTERRUPTED"
    if not baseline:
        return "BASE_WARMUP"
    if len(x)!=len(SLOTS):
        return "FLOW_OR_HISTORY_GAP"
    if not model["active"]:
        return "FACTOR_WARMUP"
    return None


def tests(rows):
    return shared._tests(rows,METHOD["sequence"],GRIDS,METHOD["primary"],18)
