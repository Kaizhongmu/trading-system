"""HIST-25. Seasonal risk for previously issued six-minute stock forecasts."""
from collections import Counter
from math import isclose
import re

from . import replay_beta as beta, replay_candidate, replay_session, replay_terminal
from . import stock_scale as scale, stock_scale_metrics as metrics, training
from .core import canonical, check, decode, digest, instant
from .shadow_exchange import private_dir, private_read, timestamp

METHOD = dict(
    design="HIST-25", balance="study only, historical sample evaluation, dev reuse",
    clock="T-2, last 20 scheduled sessions with holes, regular only",
    first_day=62, last_day=100, last_price_day=98, series=4, target_members=3,
    slot_minutes=2, horizon_minutes=6, source_minutes=5, bucket_minutes=30,
    sessions=20, half_life_sessions=10, minimum=10, harmonics=1,
    shape="per-member complete tapes. EWMA five-minute RV divided by 30 in each phase, first Fourier "
          "in log units, renormalize variance sum, integrate the next six minutes",
    prior="unchanged original common pooled model sigma at issue",
    pool="n/(n+p) on log variance, n complete sessions, otherwise original",
    prior_sessions=dict(primary=10,fast=5,slow=20), limits=[0.5,2],
    forbidden="no change to direction or missing slots, prices after T-2, test, holdout reopening, "
              "release, orders or live counts",
    results="Gaussian central 80/90, width, interval score, log score, bps, nonzero votes. No ACI until 120 days",
    grids=["all","fixed6"], alignment="10:00 ET + 6*k, no gap compression",
    tests="primary vs base, base_zero, base_beta, zero_native, matched_zero, matched_beta. fast and slow vs "
          "base only. Both grids. Paired day log, one-sided, BY together",
    principal="all_primary_base", shadow_minimum=10, minimum_sessions=60, aci_days=120,
    day_credit=0, orders=False, production=False, eligible=False, not_independent=True)
LIMITS = dict(orders=False, production=False, eligible=False, independent=False,
              held_out=False, day_credit=0, promotion=False, aci=False)
_TARGETS = ("primary", "fast", "slow")
_REFERENCES = ("base", "base_zero", "base_beta", "zero_native", "matched_zero", "matched_beta")
_ID = ("slot_end","member")
_FIELDS = (*_ID, "model","market_beta","sigma_bps","zero_sigma_bps")


def _pin(pin):
    check(type(pin) is str and re.fullmatch("[a-f0-9]{64}",pin), "STOCK_PIN")
    return pin


def _same(a,b):
    check(canonical(a)==canonical(b), "STOCK_EVIDENCE")


def _key(entry):
    check(type(entry["member"]) is int and 0<=entry["member"]<4, "STOCK_MEMBER")
    return tuple(entry[k] for k in _ID)


def _bind(plan,pin,source,output):
    p = replay_candidate.read_locked(plan,_pin(pin))
    for item in (plan,source["plan_path"],source["archive"]):
        check(output not in item.parents, "STOCK_SOURCE")
    for key in ("factors","minute","output"):
        root = private_dir(source[key])
        check(root!=output and root not in output.parents and output not in root.parents,"STOCK_SOURCE")
    parent = decode(private_read(source["plan_path"],_pin(source["pin"])))
    _same(p,dict(schema="HIST-25-v1",registered_at=p["registered_at"],method=METHOD,
                 protocol=source["pin"],parent=_pin(p["parent"]),development=parent["development_pin"],
                 archive=parent["archive_pin"]))
    check(instant(parent["created_at"])<=instant(p["registered_at"])<=instant(timestamp()),"STOCK_CLOCK")
    _same([scale._RULE,scale._MINIMUM,scale._PRIORS,scale._BUCKETS],
          [dict(sessions=METHOD["sessions"],half_life_sessions=METHOD["half_life_sessions"]),
           METHOD["minimum"],METHOD["prior_sessions"],13])
    days = [r["session_date"] for r in beta.evaluation_sessions(available_at=parent["created_at"])
            if r["open_at"]][:100]
    check(len(days)==100 and days[61]==parent["expected_start"] and days[99]==parent["expected_end"],
          "STOCK_CALENDAR")
    return p,days


def _issue(model,base):
    # Each output reads only the contemporaneous point and lagged variance curve.
    issued = []
    for r in base["rows"]:
        if "reason" in r:
            continue
        p = {k:r[k] for k in _FIELDS}
        check(p["slot_end"][:10]==base["day"],"STOCK_DATE")
        issued.append(dict(p, **scale.scales(model,p["member"],p["slot_end"],p["sigma_bps"])))
    keys = [_key(p) for p in issued]
    check(keys==sorted(set(keys)) and len(keys)==base["counts"]["issued"]-base["counts"]["unmatched"],
          "STOCK_KEYS")
    return issued


def _settle(pred,closed):
    pairs = {_key(p):p for p in pred}
    actual = closed["results"]
    keys = [_key(r) for r in actual]
    check(keys==sorted(set(keys)) and pairs.keys()>=set(keys) and len(pairs)==len(pred)
          and len(keys)==closed["counts"]["paired"]
          and len(pairs)-len(keys)==closed["counts"]["paired_missing"],"STOCK_PAIRS")
    points = [dict(pairs[_key(r)],actual_bps=r["actual_bps"]) for r in actual]
    summary = {k:metrics.daily(points,nonoverlap=k=="fixed6") for k in METHOD["grids"]}
    if points:
        old = closed["primary"]
        check(old["n"]==len(points)==summary["all"]["n"],"STOCK_N")
        for ours,theirs in (("base","model"),("base_zero","zero_prediction"),("base_beta","market_beta"),
                            ("zero_native","original_zero")):
            left,right = summary["all"]["side"][ours],old["sides"][theirs]
            for a,b in (("log_score","log_score"),("mae","mae_bps"),("mse","mse"),
                        ("coverage80","covered_80"),("coverage90","covered_90")):
                check(isclose(left[a],right[b],rel_tol=1e-12,abs_tol=1e-12),"STOCK_BASE")
    return summary


def _stats(rows):
    counts = Counter()
    for r in rows:
        counts.update(r["counts"])
    return dict(days=len(rows),counts=dict(counts),
                **{g:metrics.aggregate([r[g] for r in rows]) for g in METHOD["grids"]})


def _tests(rows):
    tests = {}
    for grid in METHOD["grids"]:
        for side in _TARGETS:
            for base in _REFERENCES if side=="primary" else ("base",):
                series = {}
                for r in rows:
                    arms = r[grid]["side"] if r[grid] else None
                    series[r["day"]] = (arms[side]["log_score"]-arms[base]["log_score"],) if arms else ()
                tests["_".join((grid,side,base))] = training.day_test(series,aggregation="mean",
                                                                    alternative="greater")
    check(len(tests)==16 and METHOD["principal"] in tests, "STOCK_FAMILY")
    return dict(comparisons=tests,family=training.family_tests(list(tests),tests))

class _Risk:
    def __init__(self,dates,root,output,pin,save):
        self.dates,self.root,self.output,self.save = dates,root,output,save
        self.rows,self.period,self.months = [],[],{}
        self.head = save("protocol.json",dict(plan=pin,**LIMITS))
        self.pending,self.last = None,None

    def issue(self,day,market,history,source):
        i = 61+len(self.rows)
        check(self.pending is None and i<=99 and self.dates[i]==day
              and [d for d,_ in history]==self.dates[i-21:i-1],"STOCK_PREFIX")
        base = decode(private_read(self.root/(day+".forecast.json"),source))
        check(base["day"]==day and base["cutoff"]==self.dates[i-2]
              and base["through"]<=base["cutoff"],"STOCK_LAG")
        model = scale.fit(history,market)
        check(model["through"]==base["cutoff"],"STOCK_END")
        active = sum(int(m["active"]) for m in model["members"].values())
        version = digest(canonical(dict(prior=base["version"],curve=model,method=METHOD)))
        issued = _issue(model,base)
        item = dict(day=day, start=history[0][0], through=model["through"], inputs=digest(canonical(history)),
                    prior=base["version"], source=source, version=version, previous=self.head, active=active)
        pin = self.save(day+".forecast.json",dict(item,model=model,issued=issued,**LIMITS))
        self.pending = item,pin

    def close(self,day,source):
        check(self.pending is not None and self.pending[0]["day"]==day,"STOCK_PENDING")
        item,pin = self.pending
        forecast = decode(private_read(self.output/(day+".forecast.json"),pin))
        closed = decode(private_read(self.root/(day+".review.json"),source))
        check(closed["day"]==day and closed["forecast"]==item["source"],"STOCK_LINK")
        scores = _settle(forecast["issued"],closed)
        row = dict(item,forecast=pin,source_review=source,counts=closed["counts"],**scores)
        self.head = self.save(day+".review.json",dict(row,**LIMITS))
        self.last,self.pending = forecast["model"],None
        self.rows.append(dict(row,review=self.head))
        self.period.append(self.rows[-1])
        month = day[:7]
        if len(self.rows)==39 or month!=self.dates[61+len(self.rows)][:7]:
            self.months[month] = self.save(month+".month.json",dict(month=month,rows=self.period,
                                                   totals=_stats(self.period),**LIMITS))
            self.period = []

    def finish(self):
        check(not self.period and self.pending is None and len(self.rows)==39
              and [r["day"] for r in self.rows]==self.dates[61:100],"STOCK_INCOMPLETE")
        final = self.rows[-1]
        last = dict(as_of=final["day"],through=final["through"],forecast=final["forecast"],
                    version=final["version"],prior=final["prior"],model=self.last,
                    head=self.head,requires_verified_history=True,**LIMITS)
        state = self.save("state.json",last)
        curves = [digest(canonical(decode(private_read(self.output/(r["day"]+".forecast.json"),
                                              r["forecast"]))["model"]["members"])) for r in self.rows]
        return dict(head=self.head,state=state,months=self.months,totals=_stats(self.rows),
                    reestimates=len(self.rows),coefficient_changes=sum(x!=y for x,y in zip(curves,curves[1:])),
                    active_days=sum(bool(r["all"] and r["all"]["active_n"]) for r in self.rows),
                    **_tests(self.rows),**LIMITS)


def run(*,plan,pin,source,output,verify=False,on_month=None):
    """Only the frozen development protocol is supported. Parent is always read-only."""
    output = private_dir(output)
    check(set(source)=={"archive","factors","minute","plan_path","pin","output"},"STOCK_SOURCE_KEYS")
    spec,dates = _bind(plan,pin,source,output)
    save,finish = replay_session._pinned(output,verify)
    observer = _Risk(dates,source["output"],output,pin,save)
    parent = beta.run(**source,verify=True,_observer=observer)
    check(digest(canonical(parent))==spec["parent"],"STOCK_PARENT")
    replay_terminal.limits(parent,dict(point_in_time=False,eligible=False,released=False,day_credit=0,
                                     effective_sessions=0,frozen_evaluated=False,production_changed=False))
    answer = dict(schema="HIST-25-v1",plan=pin,parent=spec["parent"],**observer.finish())
    _same(parent["totals"]["counts"],answer["totals"]["counts"])
    save("summary.json",answer)
    finish()
    if on_month is not None:
        for month,p in answer["months"].items():
            on_month(month,decode(private_read(output/(month+".month.json"),p))["totals"])
    return decode(canonical(answer))


def restore(*,summary_pin,state_pin,**args):
    """Recompute parent and child. A forged scale with a valid shape cannot be restored."""
    result = run(verify=True,**args)
    check(digest(canonical(result))==_pin(summary_pin) and result["state"]==_pin(state_pin),"STOCK_RESTORE")
    state = decode(private_read(args["output"]/"state.json",state_pin))
    replay_terminal.limits(state,LIMITS)
    check(state["head"]==result["head"] and state["requires_verified_history"] is True,"STOCK_STATE")
    return state
