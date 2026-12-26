"""Purged post-close training. Only immutable, matured history enters fits."""
from __future__ import annotations

from collections import Counter, defaultdict
from math import fsum, sqrt

from .. import training
from ..core import check, instant
from ..history_fit import _solve
from ..slots import HORIZON, MINUTE, latency_status
from ..observations import volume_ratio
from .signal_factors import REGIMES, RULE, bounds, normalize, number, pin, scope, table
from .signal_kernel import branch, drift, probabilities, verified, window

# S31-S35, R12 and Q34. A study fit has no effect on these gates.
TRAIN, TEST, EMBARGO, OOS, RETEST, SHADOW = 252, 10, 1, 60, 5, 10
SEED = ("c2_doji_body_ratio", "c2_upper_long", "c2_lower_long")
DEFAULTS = dict(ridge=.1, other_penalty=2., gate_pseudocount=10.)
GATE_RANGES = dict(trend_strong=(1.5,2.), trend_weak=(1.1,1.4),
                   range_bound=(.5,.8), event=(.5,.7), no_dominant=(.9,1.1))


def parameters(settings):
    options = settings.get("signal", {})
    check(type(options) is dict and options.keys() <= DEFAULTS.keys(), "SIGNAL_OPTIONS")
    out = dict(DEFAULTS, **options)
    check(all(number(x) for x in out.values()) and .01 <= out["ridge"] <= 1 and
          1 <= out["other_penalty"] <= 5 and 1 <= out["gate_pseudocount"] <= 60,
          "SIGNAL_PARAMETERS")
    return out


def schedule(calendar, at):
    """Calendar holes occupy a date and block credit, even on a short week."""
    now = instant(at)
    closed, target = {}, None
    for row in calendar or ():
        if not row.get("open_at"):
            continue
        opening, close = bounds(row)
        check(instant(row["available_at"]) <= now, "FUTURE_CALENDAR")
        check(not (opening <= now < close), "NO_INTRADAY_FIT")
        if close <= now:
            if closed:
                last = next(reversed(closed))
                check(row["previous_session"] == last and
                      closed[last]["next_session"] == row["session_date"], "CALENDAR_HOLE")
            closed[row["session_date"]] = row
        elif target is None:
            target = row["session_date"]
    if target is None and closed:
        target = closed[next(reversed(closed))]["next_session"]
    return closed, target


def _check_sample(row, session, settings, now):
    day, slot = row["day"], row["slot"]
    f, card = row["features"], row["card"]
    width = settings["minutes"]
    opening, close = bounds(session)
    check(type(slot) is int and slot >= 0, "SLOT_ID")
    end = opening+(slot+1)*width*MINUTE
    check(not f.get("gaps") and verified(f) and day == f["day"] and f["slot"] == slot and
          f["scope"] == scope(settings) and f["slot_end"] == end.isoformat() and
          f["duration"] == (close-opening)//MINUTE and
          latency_status(instant(f["available_at"])-end) == "READY" and
          end+HORIZON <= close <= now and f["card_digest"] == pin(card),
          "SAMPLE_BINDING")
    check(not f["quality"]["restart_minute"], "INTERRUPTION")
    check(row["cost_bps"] == f["cost_bps"] and
          (row["cost_bps"] is None or number(row["cost_bps"])), "COST_BINDING")
    check(number(row["actual_bps"]), "NO_LABEL")
    # Without a label clock, even a past value cannot establish availability.
    check(row.get("matured_at"), "MISSING_LABEL_CLOCK")
    ready = instant(row["matured_at"])
    check(end+HORIZON <= ready <= now, "IMMATURE_LABEL")
    probs = probabilities(card)
    win = window(card, slot, end, f["duration"], width)
    return dict(day=day, slot=slot, end=end, ready=ready, card=card, win=win,
                realized=f["r_sofar_bps"], y=row["actual_bps"], raw=f["raw"].copy(),
                drift=drift(win,card["mu_id"],f["r_sofar_bps"]),
                cost=f["cost_bps"], market=card["beta_market"]*f["raw"]["market_bps"],
                probs=probs, key=branch(card,probs,False), row=row)


def collect(samples, calendar, settings, at):
    days, target = schedule(calendar, at)
    now, width = instant(at), settings["minutes"]
    groups, errors, invalid = defaultdict(dict), Counter(), set()
    last = None
    for row in samples:
        day = row.get("day") if type(row) is dict else None
        if day not in days:
            errors["NO_CLOSED_SESSION"] += 1
            continue
        try:
            point = _check_sample(row,days[day],settings,now)
            key = day, point["slot"]
            check(last is None or key > last, "DUPLICATE_OR_UNORDERED")
            last = key
            groups[day][point["slot"]] = point
        except (KeyError, ValueError, AttributeError, TypeError, OverflowError) as exc:
            invalid.add(day)
            errors[str(exc) if type(exc) is ValueError else "INVALID_SAMPLE"] += 1
    usable = {}
    for day, session in days.items():
        opening, close = bounds(session)
        duration = (close-opening)//MINUTE
        group = groups[day]
        if day in invalid or len(group) != (duration-6)//width or len({
                r["row"]["features"]["card_digest"] for r in group.values()}) != 1:
            if group:
                errors["INCOMPLETE_OR_MIXED_DAY"] += 1
            group = {}
        usable[day] = group
    return days, target, usable, dict(errors)


def standardize(days, rows, width, names, *, fit):
    """Each past slot gets the transform available before its own open."""
    histories = defaultdict(list)
    panel = {}
    for day, session in days.items():
        opening, close = bounds(session)
        minutes = (close-opening)//MINUTE
        previous = histories[minutes]
        today = rows[day]
        if today and len(previous) >= RULE["sessions"]:
            volume = previous[-RULE["sessions"]:]
            for slot, p in today.items():
                raw = p["raw"]
                flat = [x.get(slot,{}).get("volume") for x in volume]
                raw["volume_ratio"] = volume_ratio(raw["volume"],flat)
            if fit:
                prof = table(previous[-TRAIN:], minutes, width, names)
                for slot,p in today.items():
                    p["z"] = normalize(prof,slot,p["raw"],names)
        panel[day] = list(today.values())
        previous.append({slot:p["raw"] for slot,p in today.items()})
    profiles = {str(length):table(hist[-TRAIN:],length,width,names)
                for length,hist in histories.items()}
    return panel, profiles


def _weights(row):
    probs = row["probs"]
    return probs["trend"], probs["range_bound"], probs["event"]


def _weighted_fit(rows, names, weights, params):
    """Ridge WLS with a common zero prior and day-clustered sandwich errors."""
    total = fsum(weights)
    if not total:
        return dict.fromkeys(names,0.), dict.fromkeys(names,None)
    weight = [w/total for w in weights]
    columns = [[p["z"][k] for p in rows] for k in names]
    y = [p["y"]-p["drift"] for p in rows]
    gram = []
    for j, (name, x) in enumerate(zip(names,columns)):
        penalty = params["ridge"]*(1 if name.startswith("c") else params["other_penalty"])
        gram.append([fsum(w*a*b for a,b,w in zip(x,col,weight)) +
                     (penalty if i==j else 0.) for i,col in enumerate(columns)])
    beta = _solve(gram,[fsum(w*a*b for a,b,w in zip(x,y,weight)) for x in columns])
    scores = defaultdict(lambda:[0.]*len(names))
    for row,target,w in zip(rows,y,weight):
        x = row["z"]
        error = target-fsum(b*x[k] for b,k in zip(beta,names))
        score = scores[row["day"]]
        for j,k in enumerate(names):
            score[j] += w*error*x[k]
    n = len(scores)
    effects = [_solve(gram,v) for v in scores.values()]
    se = ([sqrt(fsum(x*x for x in col)*n/(n-1)) for col in zip(*effects)]
          if n>1 else [None]*len(names))
    return dict(zip(names,beta)),dict(zip(names,se))


def ofi_fit(rows, params):
    valid = [(p["z"]["ofi"],p["y"]) for p in rows
             if "ofi" in p.get("z",{}) and p["row"]["features"]["ofi_mode"]=="TRUE_OFI"]
    if not valid:
        return None
    return fsum(x*y for x,y in valid)/(fsum(x*x for x,_ in valid)+params["ridge"]*len(valid))


def _gate(rows, coefs, names, params):
    numerator, denominator = defaultdict(float), defaultdict(float)
    for p in rows:
        key = p["key"]
        if key not in GATE_RANGES:
            continue
        signal = fsum(w*coefs[r][k]*p["z"][k]
                      for r,w in zip(REGIMES,_weights(p)) for k in names)
        x = signal/p["win"].sigma_bps
        numerator[key] += x*(p["y"]-p["drift"])/p["win"].sigma_bps
        denominator[key] += x*x
    table_ = {}
    for key,(lo,hi) in GATE_RANGES.items():
        if denominator[key]:
            a = params["gate_pseudocount"]
            table_[key] = min(hi,max(lo,(numerator[key]+a)/(denominator[key]+a)))
        else:
            table_[key] = 1.
        if key != "event":
            table_["extreme_"+key] = max(.5,.8*table_[key]) if denominator[key] else 1.
    return table_


def fit_model(rows, names, params, *, gated=False):
    """Caller fixes a common row set before any ablation."""
    if not names:
        return {}
    check(rows and len(set(names))==len(names), "NO_TRAINING_ROWS")
    by_day = Counter(p["day"] for p in rows)
    coefs, errors = {}, {}
    for index,key in enumerate(REGIMES):
        weights = [_weights(p)[index]/by_day[p["day"]] for p in rows]
        coefs[key], errors[key] = _weighted_fit(rows,names,weights,params)
    return dict(regimes=coefs, standard_errors=errors, factors=list(names),
                sessions=len(by_day), observations=len(rows),
                first_day=rows[0]["day"], last_day=rows[-1]["day"],
                gate=_gate(rows,coefs,names,params) if gated else {})


def eligible(panel, dates, names, *, as_of=None):
    """Keep the same rows for both sides. Day completeness was checked on intake."""
    return [p for day in dates for p in panel[day]
            if (as_of is None or p["ready"] <= as_of) and
            all(k in p.get("z",{}) for k in names)]


def folds(panel, days):
    """Disjoint ten-day tests. The embargo uses the exchange calendar, not rows."""
    ordered = list(days)
    for i in range(TRAIN+EMBARGO,len(ordered)-TEST+1,TEST):
        support = ordered[i-TRAIN-EMBARGO:i+TEST]
        first = instant(days[ordered[i]]["open_at"])
        fit_at = instant(days[ordered[i-1]]["close_at"])
        training._check_fit(fit_at,first)
        end = instant(days[support[-1]]["close_at"])
        # Every support interval ends six minutes after its original slot end.
        groups = {d:[((d,p["slot"]),p["end"],p["end"]+HORIZON,p["ready"])
                     for p in panel[d]] for d in support[:TRAIN+EMBARGO]}
        part = training._partition(groups,support,TRAIN+EMBARGO,fit_at,first,end,EMBARGO)
        yield dict(train_dates=support[:TRAIN], test_dates=support[-TEST:],
                   fit_at=fit_at, purged=len(part["purged"]), deferred=len(part["immature"]),
                   embargoed=len(part["embargoed"]), train_keys=set(part["train"]))
