"""HIST-06. Event-clock midpoint research. Caller verifies archives and seals bytes.

read(day) supplies a strict 5-second prefix starting at 09:30:05 ET. A quote
beyond the first break must never be included. No opening value is inferred.
"""
from __future__ import annotations

from math import fsum, isfinite, sqrt
from statistics import NormalDist

from . import history_fit, learning, minute_replay, replay_factors, training
from .calibration import log_score
from .core import ET, canonical, check, digest, instant
from .observations import log_bps
from .sessions import trading_days
from .slots import HORIZON, slot_schedule

_WIDTHS = (2, 5, 15, 30)
_NAMES = tuple(f"midquote_log_bps_{w}" for w in _WIDTHS)
_SIDES = ("model", "zero", "intercept")
_Z80, _Z90 = NormalDist().inv_cdf(.9), NormalDist().inv_cdf(.95)


def _phase(n):
    if n < 60:
        return "warmup"
    if n in (60,164):
        return "embargo"
    return "development" if n < 164 else "frozen"


def _version(rows, sessions, n, previous):
    state = minute_replay._version(rows, sessions, n, previous)
    model = state["model"]
    if n <= 161:  # Last model usable on a development date is trained through day 162.
        full, controls = replay_factors._models(rows)
        check(full == model, "MID_FIT_DRIFT")
        state["without"] = {}
        for j, name in enumerate(_NAMES):
            state["without"][name] = dict(controls[history_fit._NAMES[j]],
                                           features=list(_NAMES[:j]+_NAMES[j+1:]))
    model["features"] = list(_NAMES)
    center = model["intercept_bps"]
    model["intercept_sigma_bps"] = sqrt(fsum((r[4]-center)**2 for r in rows)/len(rows))
    check(model["intercept_sigma_bps"] > 0, "MID_INTERCEPT")
    state["version"] = digest(canonical(model))
    state["fit_days"] = len({r[0] for r in rows})
    return state


def _grid(session):
    ends = slot_schedule(session, slot_minutes=2, as_of=session["available_at"])
    check(len(ends) == 192, "MID_SESSION_LENGTH")
    return tuple((24*i, end) for i,end in enumerate(ends,1))


def _features(prefix, t):
    check(360 < t <= 4608 and t%24 == 0, "MID_SLOT")
    return tuple(log_bps(prefix[t-12*w-1],prefix[t-1]) for w in _WIDTHS)


def _freeze(prefix, grid, state, phase):
    records = []
    for t,end in grid:
        row = dict(slot_end=end, step=t)
        if t <= 360:
            row["status"] = "short_window"
        elif t > len(prefix):
            row["status"] = "gap"
        else:
            x = _features(prefix,t)
            row.update(status="training_only",features=x)
            if phase in ("development","frozen") and state is None:
                row["status"] = "not_ready"
            elif state is not None and phase in ("development","frozen"):
                model = state["model"]
                row.update(status="issued",model=(history_fit._predict(model,x),model["sigma_bps"]),
                           zero=(0.,model["zero_sigma_bps"]),
                           intercept=(model["intercept_bps"],model["intercept_sigma_bps"]))
                if phase == "development":
                    row["without"] = {}
                    for i,name in enumerate(_NAMES):
                        control = state["without"][name]
                        mu = history_fit._predict(control,replay_factors._omit(x,i))
                        row["without"][name] = (mu,control["sigma_bps"])
        records.append(row)
    return records


def _side(y, distribution):
    mu,sigma = distribution
    error = y-mu
    return dict(error_bps=error,log_score=log_score(y,mu,sigma),hit=None if y == 0 else y*mu > 0,
                covered_80=abs(error) <= _Z80*sigma,covered_90=abs(error) <= _Z90*sigma)


def _reveal(day, prefix, records, *, train):
    added, results = [], []
    for row in records:
        if "features" not in row:
            continue
        t,end = row["step"],row["slot_end"]
        if t+72 > len(prefix):
            check(not train,"MID_INCOMPLETE_TRAINING")
            if row["status"] == "issued":
                results.append(dict(slot_end=end,reason="MISSING_HORIZON"))
            continue
        y = log_bps(prefix[t-1],prefix[t+71])
        if train:
            added.append((day,end,0,row["features"],y))
        if row["status"] != "issued":
            continue
        scored = {name:_side(y,row[name]) for name in _SIDES}
        scored.update(slot_end=end,horizon_end=(instant(end)+HORIZON).astimezone(ET).isoformat(),actual_bps=y)
        if "without" in row:
            scored["without"] = {k:_side(y,dist) for k,dist in row["without"].items()}
        results.append(scored)
    check(not train or len(added)==177, "MID_TRAINING_SIZE")
    return added,results


def _delta(values, name, *, factor=False):
    if not values:
        return None
    def diff(row):
        other = row["without"][name] if factor else row[name]
        return training._daily_number(row["model"]["log_score"]-other["log_score"])
    return sum(diff(r) for r in values)/len(values)


def _day(values, development):
    day = dict(n=len(values),deltas={name:_delta(values,name) for name in _SIDES[1:]})
    for name in _SIDES:
        rows = [r[name] for r in values]
        day[name] = dict(abs=fsum(abs(r["error_bps"]) for r in rows),
                         squared=fsum(r["error_bps"]**2 for r in rows),
                         log=fsum(r["log_score"] for r in rows)/len(rows) if rows else None,
                         hits=sum(r["hit"] is True for r in rows),
                         votes=sum(r["hit"] is not None for r in rows),
                         p80=sum(r["covered_80"] for r in rows),p90=sum(r["covered_90"] for r in rows))
    if development:
        day["without"] = {name:dict(delta=_delta(values,name,factor=True),
                                    abs=fsum(abs(r["without"][name]["error_bps"]) for r in values))
                          for name in _NAMES}
    return day


def _test(series):
    return training.day_test({day:(value,) for day,value in series.items()},
                             aggregation="mean",alternative="greater")


def _metrics(history):
    obs = sum(v["n"] for v in history.values())
    days = sum(v["n"] > 0 for v in history.values())
    result = dict(observations=obs,evaluated_days=days,differences={})
    for name in _SIDES:
        rows = [v[name] for v in history.values() if v["n"]]
        def total(key):
            return sum(r[key] for r in rows)
        votes,hits = total("votes"),total("hits")
        log = fsum(r["log"] for r in rows)/days if days else None
        result[name] = dict(mae_bps=fsum(r["abs"] for r in rows)/obs if obs else None,
                            rmse_bps=sqrt(fsum(r["squared"] for r in rows)/obs) if obs else None,
                            mean_log_score=log,nll=-log if days else None,
                            direction_hits=hits,direction_total=votes,hit_rate=hits/votes if votes else None,
                            covered_80=total("p80"),covered_90=total("p90"),
                            coverage_80=total("p80")/obs if obs else None,
                            coverage_90=total("p90")/obs if obs else None)
    for name in _SIDES[1:]:
        series = {d:v["deltas"][name] for d,v in history.items()}
        test = _test(series)
        delta = {k:result["model"][k]-result[name][k] if obs else None for k in ("mae_bps","rmse_bps")}
        result["differences"][name] = dict(delta,mean_daily_log_gain_nats=test["mean"],test=test,
                                          positive_days=sum(x is not None and x>0 for x in series.values()))
    return result


def _factors(history):
    clusters = {k:{d:v["without"][k]["delta"] for d,v in history.items()} for k in _NAMES}
    tests = {k:_test(series) for k,series in clusters.items()}
    family = training.family_tests(_NAMES,tests)
    obs = sum(v["n"] for v in history.values())
    factors,rules = {},{}
    for name,width in zip(_NAMES,_WIDTHS):
        series,test = clusters[name],tests[name]
        t,q,n = test.get("t"),family["q_adjusted"].get(name),test["paired_sessions"]
        diagnostic = training.shadow_deterioration(list(series.items()))
        formula = f"log_bps(mid[t-{width}min], mid[t])"
        levels = dict(status="NOT_APPLICABLE",reason="Continuous midpoint return")
        learning._thresholds("new_factors",levels,False)
        rules[name] = learning._rule_key(dict(formula=formula,thresholds=levels))
        factors[name] = dict(status=test["status"],reason=test.get("reason"),formula=formula,
                             observations=obs,paired_sessions=n,mean_log_gain_nats=test["mean"],
                             with_mae_bps=fsum(v["model"]["abs"] for v in history.values())/obs if obs else None,
                             without_mae_bps=fsum(v["without"][name]["abs"] for v in history.values())/obs if obs else None,
                             t=t,p_raw=test.get("p_raw"),q_adjusted=q,replay_ten_days=n>=10,
                             s34_shortfall=max(0,60-n),diagnostic=diagnostic,
                             factor_screen=q is not None and training.factor_screen(n,t,q),eligible=False)
    check(len(set(rules.values()))==4,"MID_DUPLICATE")
    return dict(factors=factors,family=family,learning=dict(rule_keys=rules,inspect_learning="NOT_RUN",
                signed_bundle=False,proposal_created=False,applied=False),eligible=False,day_credit=0)


def _period(history, complete, development):
    result = _metrics(history)
    clean = {d:v for d,v in history.items() if d in complete}
    result["complete_only"] = _metrics(clean)
    if development:
        result.update(_factors(history))
        result["complete_only"].update(_factors(clean))
    return result


def run(sessions, read, save):
    """Run the fixed 60+1+103+1+60 calendar, never move a boundary for a gap."""
    sessions = tuple(sessions)
    check(len(sessions)==225,"MID_SCOPE")
    dates = trading_days(sessions,max((s["available_at"] for s in sessions),key=instant))
    check(tuple(s["session_date"] for s in sessions)==dates and
          [dates[i] for i in (0,60,61,163,164,165,224)] ==
          ["2026-01-02","2026-03-31","2026-04-01","2026-08-27","2026-08-28","2026-08-31","2026-11-23"],
          "MID_CALENDAR")
    rows,states,days,complete = [],{},[],set()
    development,frozen = {},{}
    fit_days,previous_review = 0,None
    for n,session in enumerate(sessions):
        day,phase = dates[n],_phase(n)
        source = read(day)
        prefix = source["prefix"]
        clean = source["complete"]
        check(type(clean) is bool and len(prefix)<=4680 and (not clean or len(prefix)==4680),"MID_PREFIX")
        state = states.get(163 if phase=="frozen" else n-2) if phase in ("development","frozen") else None
        if state:
            check(state["through"]<=dates[n-2],"MID_EMBARGO")
        identity = dict(day=day,phase=phase,version=state["version"] if state else None,
                        through=state["through"] if state else None,fit_rows=state["fit_rows"] if state else 0)
        records = [] if n==164 else _freeze(prefix,_grid(session),state,phase)
        forecast = save(day+".forecast.json",dict(identity,records=records,previous_review_sha256=previous_review))
        if n!=164:
            check(all(type(x) in (int,float) and isfinite(x) and x>0 for x in prefix),"MID_INVALID_PRICE")
        added,results = _reveal(day,prefix,records,train=clean and n<164) if n!=164 else ([],[])
        values = [r for r in results if "actual_bps" in r]
        daily = _day(values,phase=="development")
        factor_pin = None
        if clean:
            complete.add(day)
        if phase=="development":
            development[day] = daily
            factor_pin = save(day+".factors.json",dict(day=day,forecast_sha256=forecast,**_factors(development)))
        elif phase=="frozen":
            frozen[day] = daily
        updated,checkpoint = None,None
        if n<164:
            rows.extend(added)
            fit_days += int(bool(added))
            states[n] = states.get(n-1)
            if added and fit_days>=60:
                states[n] = _version(rows,sessions,n,states[n])
                updated = states[n]["version"]
                checkpoint = save(day+".checkpoint.json",dict(day=day,state=states[n],forecast_sha256=forecast))
        summary = dict(identity,updated=updated,issued=len(results),scored=len(values),
                       missing_labels=len(results)-len(values),short_window=sum(r["status"]=="short_window" for r in records),
                       gap_slots=sum(r["status"]=="gap" for r in records),
                       not_ready=sum(r["status"]=="not_ready" for r in records),added_rows=len(added),
                       complete=clean,reason=source["reason"],prefix_count=len(prefix),source_pin=source["source_pin"],
                       forecast_sha256=forecast,checkpoint_sha256=checkpoint,factors_sha256=factor_pin,
                       metrics=_metrics({day:daily}))
        previous_review = save(day+".review.json",dict(summary,results=results))
        days.append(dict(summary,review_sha256=previous_review))
    return dict(days=days,development=_period(development,complete,True),
                frozen_evaluation=_period(frozen,complete,False),scope="MARKET_MIDQUOTE_ONLY",
                features=list(_NAMES),fit_days=fit_days,fit_rows=len(rows),
                final_version=states[163]["version"] if states[163] else None,
                blocked=["NO_POINT_IN_TIME","NO_COST_EVIDENCE","NO_TRUE_OFI","SELF_BETA_NOT_APPLICABLE",
                         "G_NOT_IDENTIFIABLE","NO_LIVE_SHADOW","NO_SIGNED_LEARNING"],
                day_credit=0,effective_sessions=0,eligible=False,point_in_time=False,released=False)
