"""Magnitude-only recalibration of already issued forecasts. No order or live entry point."""
from math import fsum, isclose, isfinite
from statistics import fmean

from . import depth_pair, learning, midquote_fit, phase_metrics, phase_scale
from . import replay_session, risk_bands, scheduled_risk, training
from .core import canonical, check, decode, digest, instant
from .stock_scale_metrics import _number
from .tuning_reports import hac_pairs

METHOD = dict(
    schema="HIST-28", parent="HIST-27", window=252, minimum=60, lag=2,
    prior=dict(primary=60, weak=30, strong=120),
    method="C=day mean of (y/s)*(mu/s), D=day mean of (mu/s)^2. "
           "Average only full mature sessions. Clip sum(C)/sum(D) to [0,1], "
           "or zero if D=0, then multiply by n/(n+prior). No intercept or sign reversal.",
    archive="Already seen development period only. No new evidence of independent performance.",
    forecast="Scale the existing signed forecast center only. All arms use issued HIST-27 primary sigma. "
             "Score every resolved issued slot, but only learn from full sessions. Separate T-2 ACI.",
    primary="2026_all_primary_zero",
    family="Both periods, all slots and every third scheduled slot, each prior versus zero and old. "
           "One BY family, one-sided improvement and five-lag HAC. Reused history is exploratory.",
    source="https://www.itl.nist.gov/div898/handbook/eda/section3/eda3661.htm",
    contrasts="https://onlinelibrary.wiley.com/doi/10.1002/for.3980030207",
)

STEPS = risk_bands.SLOTS
ARMS = (*METHOD["prior"], "old", "zero")
GRIDS = {k:frozenset(v) for k,v in risk_bands.GRIDS.items()}


def rule():
    return learning._rule_key(dict(formula=METHOD["method"],thresholds=dict(status="NOT_APPLICABLE")))


def moment(pairs):
    """Two numbers per complete day suffice for the likelihood as a function of the multiplier."""
    check(len(pairs)==len(STEPS), "AMP_MOMENT_GRID")
    xy, xx = [], []
    for mu, sd, y in pairs:
        check(all(map(_number, (mu, sd, y))) and sd>0, "AMP_NUMERIC")
        x = mu/sd
        xy.append(x*(y/sd))
        xx.append(x*x)
    c,d = fmean(xy), fmean(xx)
    check(isfinite(c) and isfinite(d), "AMP_NONFINITE")
    return [c,d]


def fit(history):
    dates = [r["day"] for r in history]
    check(len(history)<=METHOD["window"] and dates==sorted(set(dates)), "AMP_HISTORY")
    m = [r["moment"] for r in history if r["moment"] is not None]
    check(all(_number(c) and _number(d) and d>=0 and (d or c==0) for c,d in m), "AMP_INPUT")
    n = len(m)
    weights = None
    if n>=METHOD["minimum"]:
        cross, energy = fsum(c for c,_ in m), fsum(d for _,d in m)
        slope = min(1.,max(0.,cross/energy)) if energy else 0.
        weights = {name:slope*n/(n+w) for name,w in METHOD["prior"].items()}
    return dict(through=dates[-1] if dates else None,n=n,weights=weights,active=weights is not None,
                version=digest(canonical(weights)) if weights else None)


def advance(i, sessions, history, queue, streams, settings):
    j = i-METHOD["lag"]
    day = lambda n:sessions[n]["session_date"]
    check(sorted(queue)==[day(k) for k in range(max(0,j),i)], "AMP_QUEUE")
    if j<0:
        check(not history,"AMP_FIRST")
        return False
    training._check_fit(instant(sessions[j]["close_at"]),instant(sessions[i]["open_at"]))
    past = queue.pop(day(j))
    history.append(dict(day=day(j),moment=past["moment"]))
    del history[:-METHOD["window"]]
    check([h["day"] for h in history]==[day(k) for k in range(max(0,j+1-METHOD["window"]),j+1)],
          "AMP_CAP")
    feedback = past["feedback"]
    if feedback:
        check(past["moment"] is not None and set(feedback)=={str(s) for s in STEPS},"AMP_FEEDBACK")
        for step,r in feedback.items():
            state = depth_pair._stream(streams,"primary",step)
            replay_session._feedback(state,r["hits"],r,settings)
    return past["moment"] is not None


def freeze(points, model, streams, settings):
    phase_metrics._check_inputs(points,{})
    out = []
    if model["active"]:
        for p in points:
            # Each live-equivalent calculation sees only its own closed-slot parent and past state.
            step,mu,s = p["step"],p["mu"],p["sd"]["primary"]
            locations = {k:mu*w for k,w in model["weights"].items()}
            locations.update(old=mu, zero=0.)
            band = scheduled_risk._interval(streams,"primary",step,locations["primary"],s,settings)
            out.append([step,s,locations,band])
    return out


def _empty():
    return dict(n=0,aci=dict(n=0,h80=0,h90=0),
                side={k:dict(total=0.,mae=0.,hits=0,votes=0,h80=0,h90=0) for k in ARMS})


def _score(grid,y,s,locations,hit):
    grid["n"] += 1
    if hit:
        grid["aci"]["n"] += 1
        for k,v in hit.items():
            grid["aci"]["h"+k] += int(v)
    for k,mu in locations.items():
        a = grid["side"][k]
        v = midquote_fit._side(y,(mu,s))
        a["total"] += v["log_score"]
        a["mae"] += abs(v["error_bps"])
        a["h80"] += int(v["covered_80"])
        a["h90"] += int(v["covered_90"])
        a["votes"] += int(bool(y and mu))
        a["hits"] += int(bool(y and mu) and (mu>0)==(y>0))


def settle(points, held, seal, model, actual, full, original):
    check(type(full) is bool and len(actual)==len(points) and
          all(y is None or _number(y) for y in actual), "AMP_LABELS")
    check(len(held)==(len(points) if model["active"] else 0) and
          digest(canonical(held))==seal, "AMP_SEAL")
    if full:
        check(len(points)==len(STEPS) and None not in actual,"AMP_INCOMPLETE")
    grids = {key:_empty() for key in GRIDS}
    pairs,feedback = [],{}
    for j,(p,y) in enumerate(zip(points,actual)):
        step,mu,s = p["step"],p["mu"],p["sd"]["primary"]
        if full:
            pairs.append((mu,s,y))
        if not held:
            continue
        tick,sigma,centers,band = held[j]
        check(tick==step and sigma==s and centers==dict(
            {k:mu*w for k,w in model["weights"].items()},old=mu,zero=0.),"AMP_ISSUE")
        if y is None:
            continue
        hit = {k:lo<=y<=hi for k,(lo,hi) in band.items()} if band else None
        if full:
            feedback[str(tick)] = dict(error_bps=(y-centers["primary"])/sigma,hits=hit)
        for key,steps in GRIDS.items():
            if tick in steps:
                _score(grids[key],y,sigma,centers,hit)
    for key,g in grids.items():
        g["issued"] = sum(p[0] in GRIDS[key] for p in held)
        g["missing"] = g["issued"]-g["n"]
        for side in g["side"].values():
            side["log_score"] = side.pop("total")/g["n"] if g["n"] else None
        if model["active"]:
            parent = original[key]
            check((g["n"],g["issued"])==(parent["n"],parent["issued"]), "AMP_COUNT")
            if g["n"]:
                for k,source in (("old","primary"),("zero","zero")):
                    check(isclose(g["side"][k]["log_score"],parent["side"][source]["log_score"],
                                  rel_tol=1e-11,abs_tol=1e-11), "AMP_RECONCILE")
    return grids,dict(moment=moment(pairs) if full else None,feedback=feedback)


def _group(grids):
    active = [r for r in grids if r["n"]]
    n = sum(r["n"] for r in active)
    result = dict(days=len(active),n=n,issued=sum(r["issued"] for r in grids),
                  missing=sum(r["missing"] for r in grids),
                  aci={k:sum(r["aci"][k] for r in active) for k in ("n","h80","h90")},side={})
    for k in ARMS:
        scores = [r["side"][k] for r in active]
        result["side"][k] = dict(log_score=fmean(v["log_score"] for v in scores) if n else None,
            mae=fsum(v["mae"] for v in scores)/n if n else None,
            **{col:sum(v[col] for v in scores) for col in ("h80","h90","votes","hits")})
    return result


def stats(rows):
    return dict(days=len(rows),mature=sum(r["mature"] for r in rows),
                estimates=sum(r["active"] for r in rows),updates=sum(r["changed"] for r in rows),
                silent=sum(r["active"] and r["weights"]["primary"]==0 for r in rows),
                alerts={k:sum(r["alarm"][k] for r in rows) for k in ("zero","old")},
                **{g:_group([r["grids"][g] for r in rows]) for g in GRIDS})


def summary(rows):
    check([r["day"] for r in rows]==sorted({r["day"] for r in rows}),"AMP_DATES")
    tests,spans = {},{}
    for period in ("full","2026"):
        group = rows if period=="full" else [r for r in rows if r["day"].startswith("2026-")]
        spans[period] = stats(group)
        for grid in GRIDS:
            for new in METHOD["prior"]:
                for base in ("old","zero"):
                    days,pairs = {},{}
                    for i,row in enumerate(group):
                        values = row["grids"][grid]
                        day = row["day"]
                        days[day] = []
                        if values["n"]:
                            side = values["side"]
                            diff = side[new]["log_score"]-side[base]["log_score"]
                            pairs[i] = diff
                            days[day].append(diff)
                    result = training.day_test(days,aggregation="mean",alternative="greater")
                    result["nw5"] = hac_pairs(pairs) if result["status"]=="MEASURED" else None
                    tests[f"{period}_{grid}_{new}_{base}"] = result
    family = training.family_tests(list(tests),tests)
    for k,row in tests.items():
        row["q"] = family["q_adjusted"].get(k)
    # The shared training routine returns tuples. Keep a single JSON representation
    # in both the in-memory summary and its restored form.
    return decode(canonical(dict(primary=METHOD["primary"],spans=spans,tests=tests,family=family)))
