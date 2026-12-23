"""Scheduled release windows. No text, event outcomes or hindsight calendars here."""
from __future__ import annotations

from datetime import timedelta
from math import isfinite
from statistics import fmean

from . import depth_pair, midquote_fit, replay_clock, replay_session, slots, training
from .core import check, instant

POLICY = dict(source="HIST-10", event_clock=["14:00","14:30"], slot_minutes=2, horizon=6,
              window="[t,t+6)", lag=2, sides=["control","candidate"], target="candidate",
              multiplier=1.5, sensitivity=[1.25,2.0], training_signal=None, use_text=False,
              inference="primary_day_equal_meeting_days_one_sided_BY", min_test_days=10,
              s34=60, minimum_shadow=10, exclusion="previous_protocol", calibrated_days=120,
              gamma=.005, iv_off=1.1, training="clean_days_both_paths_same_positions",
              direction=False, independent=False, release=False, live_days=0, orders=False)
FORMULA = "sigma1 = sigma0 * (1.5 if t <= scheduled_time < t+6min else 1)"
LEVELS = dict(status="DEFINED", loose="1.25 sigma", central="1.5 sigma", strict="2 sigma")

SIDES = ("control", "candidate")
ALT = ("low", "high")
LEVEL = ("80", "90")
GROUPS = ("meeting", "other", "statement", "conference", "advance", "boundary", "complete")


def scheduled_slots(session):
    """Same six windows on every regular day. A half day has no exposure."""
    if session["session_type"] == "early_close":
        return {}
    check(session["session_type"] == "regular", "SCHEDULE_SESSION")
    day = session["session_date"]
    events = [instant(replay_clock.et(day, hhmm)) for hhmm in POLICY["event_clock"]]
    selected = {}
    for step, stamp in midquote_fit._grid(session):
        start = instant(stamp)
        for name, at in zip(("statement", "conference"), events):
            if start <= at < start + slots.HORIZON:
                lead = (at-start)//timedelta(minutes=1)
                check(lead in (0,2,4) and step not in selected, "SCHEDULE_EDGE")
                selected[step] = dict(step=step, slot_end=stamp, lead=lead, kind=name)
    check(len(selected)==6, "SCHEDULE_CLOCK")
    return selected


def _interval(state, name, step, mu, sigma, settings):
    band = depth_pair._band(state, name, step, 0., settings)
    return {k:[mu+sigma*z for z in pair] for k,pair in band.items()} if band else None


def freeze(session, issued, meeting, state, settings):
    clocks = scheduled_slots(session)
    check(type(meeting) is bool and (not meeting or clocks), "SCHEDULE_EVENT")
    previous, output = 0, []
    for r in issued:
        step = r["step"]
        check(type(step) is int and step > previous, "SCHEDULE_ORDER")
        previous = step
        if step not in clocks:
            continue
        tick = clocks[step]
        start = instant(tick["slot_end"])
        check(tick["slot_end"] == r["slot_end"] and instant(r["horizon_end"]) == start+slots.HORIZON,
              "SCHEDULE_GRID")
        mu, sigma = r["model"]
        check(isfinite(mu) and isfinite(sigma) and sigma > 0 and r["route"] in
              ("PAIRED","WITHOUT_ONLY"), "SCHEDULE_PRICE")
        risk = [sigma, sigma*POLICY["multiplier"] if meeting else sigma]
        bands = {k:_interval(state,k,step,mu,s,settings) for k,s in zip(SIDES,risk)}
        check(bands["control"] == r["bands"]["scaled_at_issue"]
              and bool(bands["control"]) == bool(bands["candidate"]), "SCHEDULE_CALIBRATION")
        output.append(dict(tick, route=r["route"], horizon_end=r["horizon_end"], mu=mu,
                           sigma=dict(zip(SIDES,risk)), bands=bands))
    return output


def _metrics(y, mu, sigma, band):
    side = midquote_fit._side(y, (mu,sigma))
    widths = [2*z*sigma for z in (midquote_fit._Z80,midquote_fit._Z90)]
    hits = {k:lo<=y<=hi for k,(lo,hi) in band.items()} if band else None
    return dict(score=side["log_score"], covered={k:side["covered_"+k] for k in LEVEL},
                width=dict(zip(LEVEL,widths)), hits=hits,
                span={k:hi-lo for k,(lo,hi) in band.items()} if band else None)


def close(rows, scores, meeting, clean):
    """Only outcomes reconciled to the source forecast may enter here."""
    by_step = {s["step"]:s for s in scores}
    check(len(by_step)==len(scores), "SCHEDULE_DUPLICATE_LABEL")
    graded, update = [], {}
    for row in rows:
        step = row["step"]
        if step not in by_step:
            continue
        old, mu, sigmas = by_step[step], row["mu"], row["sigma"]
        y = old["actual"]
        sides = {k:_metrics(y,mu,sigmas[k],row["bands"][k]) for k in SIDES}
        ctrl = sides["control"]
        check(ctrl["score"] == old["sides"]["model"]["log_score"]
              and ctrl["hits"] == old["hit"]["scaled_at_issue"]
              and (meeting or sigmas["candidate"] == sigmas["control"]), "SCHEDULE_CONTROL")
        better = sides["candidate"]["score"]
        alt = {k:midquote_fit._side(y,(mu,sigmas["control"]*v))["log_score"]-ctrl["score"]
               for k,v in zip(ALT,POLICY["sensitivity"])} if meeting else None
        zero = midquote_fit._side(y,(0.,sigmas["candidate"]))["log_score"]
        graded.append(dict(step=step, lead=row["lead"], kind=row["kind"], sides=sides,
                           actual=y, err=abs(y-mu), zero=zero, delta=better-ctrl["score"],
                           hit=(y*mu>0 if y and mu else None), sensitivity=alt))
        if clean:
            update[str(step)] = {k:dict(error_bps=(y-mu)/sigmas[k], hits=sides[k]["hits"]) for k in SIDES}
    if clean and rows:
        check(len(graded)==len(rows)==len(update)==6, "SCHEDULE_INCOMPLETE_UPDATE")
    return graded, update


def roll(i, sessions, pending, streams, settings):
    if i < 2:
        return 0
    origin = sessions[i-2]
    training._check_fit(instant(origin["close_at"]), instant(sessions[i]["open_at"]))
    check(sorted(pending) == [origin["session_date"],sessions[i-1]["session_date"]], "SCHEDULE_DELAY")
    rows = pending.pop(origin["session_date"])
    check(not rows or (origin["session_type"] == "regular"
                       and set(rows)==set(map(str,scheduled_slots(origin)))), "SCHEDULE_FEEDBACK")
    for step, pair in rows.items():
        check(set(pair) == set(SIDES), "SCHEDULE_PAIR")
        for k,v in pair.items():
            replay_session._feedback(depth_pair._stream(streams,k,step),v["hits"],v,settings)
    return len(rows)


def _slots(day, group):
    check(group in GROUPS, "SCHEDULE_GROUP")
    if day["meeting"] == (group=="other") or (group=="complete" and len(day["grades"])!=6):
        return []
    return [v for v in day["grades"] if group in ("meeting","complete","other") or
            v["kind"]==group or (group=="advance" and v["lead"]>0)
            or (group=="boundary" and v["lead"]==0)]


def _side(grouped, k):
    pool = [v["sides"][k] for vs in grouped for v in vs]
    dual = [r for r in pool if r["hits"]]
    def intervals(rows, status, width):
        return {q:dict(coverage=fmean(r[status][q] for r in rows),width_bps=fmean(r[width][q] for r in rows))
                for q in LEVEL} if rows else None
    return dict(log_score=fmean(fmean(v["sides"][k]["score"] for v in vs) for vs in grouped),
                gaussian=intervals(pool,"covered","width"), aci=intervals(dual,"hits","span"))


def aggregate(days, group):
    grouped = [vs for d in days if (vs:=_slots(d,group))]
    pool = [v for vs in grouped for v in vs]
    if not pool:
        return None
    def mean(f):
        return fmean(fmean(f(r) for r in vs) for vs in grouped)
    votes = [v["hit"] for v in pool if v["hit"] is not None]
    return dict(days=len(grouped), n=len(pool), votes=len(votes), hit=fmean(votes) if votes else None,
                calibrated=sum(r["sides"]["candidate"]["hits"] is not None for r in pool),
                sides={k:_side(grouped,k) for k in SIDES}, delta=mean(lambda v:v["delta"]),
                positive_days=sum(fmean(r["delta"] for r in vs)>0 for vs in grouped),
                paired_zero=mean(lambda v:v["sides"]["candidate"]["score"]-v["zero"]),
                mae_bps=fmean(r["err"] for r in pool),zero_mae_bps=fmean(abs(r["actual"]) for r in pool),
                sensitivity={k:mean(lambda v:v["sensitivity"][k]) for k in ALT} if group!="other" else None)


def inference(days):
    eligible = {d["day"]:tuple(v["delta"] for v in d["grades"]) for d in days if d["meeting"]}
    n = sum(bool(v) for v in eligible.values())
    if n < POLICY["min_test_days"]:
        return dict(status="DESCRIPTIVE_ONLY", meeting_days=n, primary_tests=0,
                    excluded=[k for k,v in eligible.items() if not v])
    rpt = training.day_test(eligible,aggregation="mean",alternative="greater")
    return dict(status=rpt["status"], meeting_days=n, primary=rpt,
                family=training.family_tests(["scheduled_scale"],{"scheduled_scale":rpt}))
