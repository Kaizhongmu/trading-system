"""Research only. Conditional scale calibration. No changes to the point forecast."""
from __future__ import annotations

from math import fsum, isfinite, sqrt

from . import late_factor as common, learning
from .core import canonical, check, digest

NAME = "lagged_risk_bands_six"
SLOTS = tuple(range(384,4609,24))
GRIDS = {"all":SLOTS,"six":SLOTS[::3]}
METHOD = dict(
    name=NAME, scope="one market midpoint archive, chronological history, six-minute label",
    signal="calibrate variance with lagged complete standardized residuals conditional on the frozen relative risk",
    condition="joint sigma/current sigma, low <0.80, high >1.25, inclusive middle",
    edges=[.80,1.25], prior_days=10, pool_days=5, scale=[.75,1.50], lag=2, minimum=30, lookback=60, half_life=20,
    estimator="A[j]=mean(I[j]); B[j]=mean(I[j]*((y-joint_mu)/joint_sigma)^2); W=2^(-session_age/20); G=(sum(W*B)+10)/(sum(W*A)+10); F[j]=(sum(W*B[j])+5*G)/(sum(W*A[j])+5)",
    correction="sigma_new=joint_sigma*clip(sqrt(F[j]),.75,1.50); keep joint mu and original zero; matched zero uses sigma_new",
    conditions="use full days only for training and ACI. Confirmed prefixes may score. One missing day consumes one position",
    base="continuous HIST-15 joint frozen rule. Price pair T-2 trailing 252, full slot-scale and intraday state",
    support="regular dates from three archived periods. Never read post-prefix heldout results or prices",
    sequence=list(range(2017,2027)), first="2017-01-03", end="2026-08-27", exclude_from="2026-08-28",
    confirm="chronological and previously viewed development. Not an independent or forward test",
    primary="2026_all_without", design="earlier annual diagnostic, 2026 Jan-Aug authorized prefix as main contrast",
    checks="registered BY grouped per year x 2 fixed grids x 3 controls, 60 tests total. Only measurable daily cluster comparisons enter",
    alternative="same risk-calibrated zero, native zero, old joint. Equal day log. Report Gaussian and separate T-2 ACI 80 and 90",
    limits="no approved real-time or point-in-time data, no issuer selection, no recognized events, beta/OFI/net unavailable, g fixed 1",
    no_direction_change=True, shadow=10, production=False, day_credit=0, orders=False, eligible=False)
REFS = ["https://pages.stern.nyu.edu/rengle/EngleSokalskaChanda.Aug.2.2005.pdf",
        "https://academic.oup.com/jfec/article-abstract/10/1/54/755620",
        "https://arxiv.org/abs/2106.00170"]

BANDS = common.BANDS
_BUCKETS = range(3)


def idea():
    levels = {"status":"NOT_APPLICABLE"}
    learning._thresholds("new_factors",levels,False)
    return learning._rule_key(dict(formula=METHOD["signal"],thresholds=levels))


def bucket(point):
    now,base = point["sides"]["joint"],point["sides"]["current"]
    check(all(common.finite(x) for x in (*now,*base)) and min(now[1],base[1])>0
          and now[0]==.5*base[0],"BAND_FORECAST")
    ratio = now[1]/base[1]
    low,high = METHOD["edges"]
    return 0 if ratio<low else 2 if ratio>high else 1


def fit(history):
    """Aggregate complete days with equal within-day weight. Keep calendar holes in half-life."""
    dates = [r["day"] for r in history]
    check(dates==sorted(set(dates)) and len(dates)<=METHOD["lookback"],"BAND_ORDER")
    used,weights = [],[]
    for i,r in enumerate(history):
        if r["pair"] is None:
            continue
        a,b = r["pair"]
        check(len(a)==len(b)==3 and all(common.finite(x) and 0<=x<=1 for x in a)
              and abs(fsum(a)-1)<1e-12 and all(common.finite(x) and x>=0 for x in b)
              and all(a[j]>0 or b[j]==0 for j in _BUCKETS),"BAND_MOMENT")
        used.append(r)
        weights.append(2.**(-(len(history)-1-i)/METHOD["half_life"]))
    def total(side,j):
        return fsum(w*r["pair"][side][j] for r,w in zip(used,weights))
    a,b = ([total(side,j) for j in _BUCKETS] for side in (0,1))
    prior,pool = METHOD["prior_days"],METHOD["pool_days"]
    grand = (fsum(b)+prior)/(fsum(a)+prior)
    factors = [(b[j]+pool*grand)/(a[j]+pool) for j in _BUCKETS]
    check(all(isfinite(v) and v>0 for v in factors),"BAND_ESTIMATE")
    lo,hi = METHOD["scale"]
    active = len(used)>=METHOD["minimum"]
    multipliers = [min(hi,max(lo,sqrt(v))) for v in factors] if active else None
    result = dict(n=len(used),active=active,exposure=a,loss=b,grand=grand,relative_variance=factors,
                  multipliers=multipliers,rule=idea(),training_start=used[0]["day"] if used else None,
                  through=used[-1]["day"] if used else None,evidence=digest(canonical(list(history))))
    return dict(result,version=digest(canonical(result)) if active else None)


def advance(i,market,history,pending,streams,settings):
    return common.advance(i,market,history,pending,streams,settings,slots=SLOTS)


def _frozen(model):
    active,n,scales = model["active"],model["n"],model["multipliers"]
    check(type(n) is int and 0<=n<=METHOD["lookback"] and active is (n>=METHOD["minimum"])
          and model["rule"]==idea(),"BAND_LOCK")
    if not active:
        check(scales is None and model["version"] is None,"BAND_OFF")
        return
    lo,hi = METHOD["scale"]
    check(type(scales) is list and len(scales)==3 and all(common.finite(v) and lo<=v<=hi for v in scales)
          and model["version"]==digest(canonical({k:v for k,v in model.items() if k!="version"})),
          "BAND_VERSION")


def freeze(session,points,model,x,streams,settings):
    _frozen(model)
    if not model["active"] or not points:
        return []
    scales = model["multipliers"]
    check(x is None and session["session_type"]=="regular" and model["through"]<session["previous_session"],
          "BAND_MODEL")
    result = []
    for i,r in enumerate(points):
        check(i<len(SLOTS) and r["step"]==SLOTS[i] and r["route"] in ("PAIRED","WITHOUT_ONLY"),
              "BAND_GRID")
        j = bucket(r)
        row = common._forecast(session,r,0.,streams,settings,multiplier=scales[j])
        result.append(dict(row,group=j))
    return result


def settle(day,issued,points,x,labels,*,model):
    _frozen(model)
    check(len(issued)==(len(points) if model["active"] else 0),"BAND_ACTIVATION")
    clean = labels["clean"]
    check(x is None and labels["day"]==day and type(clean) is bool,"BAND_DAY")
    ticks = [r["step"] for r in points]
    check(ticks==list(SLOTS[:len(ticks)]) and (not clean or not ticks or len(ticks)==len(SLOTS))
          and (not issued or ticks==[r["step"] for r in issued]),"BAND_PAIR")
    pairs,missing = common._labels(labels)
    check(set(ticks)==set(map(int,pairs))|missing,"BAND_SUPPORT")
    actual = {}
    losses = [[],[],[]]
    for i,r in enumerate(points):
        step = r["step"]
        j = bucket(r)
        center,sigma = r["sides"]["joint"]
        if issued:
            entry = issued[i]
            s = entry["sides"]
            width = sigma*model["multipliers"][j]
            check(type(entry["group"]) is int and entry["group"]==j
                  and all(len(s[k])==2 and all(map(common.finite,s[k])) for k in common.NAMES)
                  and s["without"]==[center,sigma] and s["with"]==[center,width]
                  and s["matched"]==[0.,width] and s["zero"]==r["sides"]["zero"],
                  "BAND_MEAN")
        if step in missing:
            continue
        key = str(step)
        y = pairs[key]["without"]["actual_bps"]
        check(common.finite(y) and pairs[key]["zero"]["actual_bps"]==y,"BAND_LABEL")
        actual[key] = y
        losses[j].append(((y-center)/sigma)**2)
    n = len(SLOTS)
    pair = None
    if clean and len(actual)==n:
        pair = [[len(v)/n for v in losses],[fsum(v)/n for v in losses]]
    return common._grade(day,issued,actual,missing,pair)


def reason(session,tape,baseline,model):
    if session["session_type"]!="regular":
        return "SHORT_SESSION_EXCLUDED"
    if not tape["complete"]:
        return tape["reason"] or "INTERRUPTED"
    if not baseline:
        return "BASE_WARMUP"
    if not model["active"]:
        return "SCALE_WARMUP"
    return None


def tests(rows):
    return common._tests(rows,METHOD["sequence"],GRIDS,METHOD["primary"],60)
