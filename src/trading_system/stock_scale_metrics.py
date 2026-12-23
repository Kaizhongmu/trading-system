"""HIST-25 paired regular-session metrics. Session eligibility and T-2 belong to the caller."""
from datetime import date
from math import isfinite, sqrt
from statistics import fmean

from .calibration import log_score
from .core import ET, check, instant
from .midquote_fit import _Z80, _Z90
from .policy_intervals import metrics

_SCALES = ("primary","fast","slow")
SIDES = (*_SCALES,"matched_zero","matched_beta","base","base_zero","base_beta","zero_native")
_NUMBERS = ("actual_bps","model","market_beta","sigma_bps","zero_sigma_bps",*_SCALES)
_FIELDS = {"slot_end","member","active",*_NUMBERS}
_MEANS = ("log_score","mae","mse","coverage80","coverage90","width80","width90","score80","score90")
_LIMITS = (("80",_Z80),("90",_Z90))


def _number(x):
    try:
        return type(x) in (float,int) and isfinite(x)
    except OverflowError:
        return False


def _paired(points,nonoverlap):
    seen,selected = set(),[]
    day = None
    for p in points:
        check(type(p) is dict and p.keys()==_FIELDS and type(p["member"]) is int
              and 0<=p["member"]<4 and type(p["active"]) is bool,"SCALE_POINT")
        stamp = p["slot_end"]
        t = instant(stamp).astimezone(ET)
        minute = (t.hour-10)*60+t.minute
        check(stamp.endswith(("-04:00","-05:00")) and t.weekday()<5 and 0<=minute<=354 and not minute%2
              and not t.second and not t.microsecond,"SCALE_GRID")
        check(day is None or day==t.date(),"SCALE_DAY")
        day = t.date()
        key = (minute,p["member"])
        check(key not in seen,"SCALE_DUPLICATE")
        seen.add(key)
        check(all(_number(p[k]) for k in _NUMBERS)
              and all(p[k]>0 for k in ("sigma_bps","zero_sigma_bps",*_SCALES)),"SCALE_VALUE")
        check(p["active"] or all(p[k]==p["sigma_bps"] for k in _SCALES),"SCALE_FALLBACK")
        # Validate the entire input before dropping off-grid pairs, including duplicate timestamps.
        if not nonoverlap or minute%6==0:
            selected.append(p)
    return day,selected


def _score(y,mu,sigma):
    error = y-mu
    # Center on zero to avoid subtracting a large location from both interval endpoints.
    bounds = {q:(-z*sigma,z*sigma) for q,z in _LIMITS}
    bands = metrics(error,bounds)
    vote = bool(y and mu)
    out = dict(log_score=log_score(y,mu,sigma),mae=abs(error),mse=error*error,
               votes=int(vote),hits=int(vote and (y>0)==(mu>0)))
    for q,b in bands.items():
        out["coverage"+q] = int(b["hit"])
        out["width"+q] = b["width"]
        out["score"+q] = b["score"]
    return out


def _merge(items):
    hits,votes = sum(r["hits"] for r in items),sum(r["votes"] for r in items)
    try:
        out = {k:fmean(r[k] for r in items) for k in _MEANS}
    except ArithmeticError as exc:
        raise ValueError("SCALE_NONFINITE") from exc
    check(all(_number(x) for x in out.values()),"SCALE_NONFINITE")
    return dict(out,hits=hits,votes=votes,hit_rate=hits/votes if votes else None,rmse=sqrt(out["mse"]))


def daily(points, *, nonoverlap=False):
    """Return one day or None. Each pair is (ET slot end, anonymous member), never a row index."""
    check(type(points) is list and type(nonoverlap) is bool,"SCALE_INPUT")
    try:
        day,selected = _paired(points,nonoverlap)
        if not selected:
            return None
        groups = {k:[] for k in SIDES}
        for p in selected:
            y,mu,beta = p["actual_bps"],p["model"],p["market_beta"]
            base,primary = p["sigma_bps"],p["primary"]
            arms = {k:(mu,p[k]) for k in _SCALES}
            arms.update(matched_zero=(0.,primary),matched_beta=(beta,primary),base=(mu,base),
                        base_zero=(0.,base),base_beta=(beta,base),zero_native=(0.,p["zero_sigma_bps"]))
            for name,(mean,sigma) in arms.items():
                groups[name].append(_score(y,mean,sigma))
        return dict(day=day.isoformat(),n=len(selected),active_n=sum(p["active"] for p in selected),
                    side={k:_merge(v) for k,v in groups.items()})
    except ArithmeticError as exc:
        raise ValueError("SCALE_NONFINITE") from exc


def aggregate(days):
    """Equal weight per nonempty day, except direction votes and hits which are counts."""
    check(type(days) is list,"SCALE_DAYS")
    rows = [d for d in days if d is not None]
    if not rows:
        return None
    seen = set()
    for d in rows:
        check(type(d) is dict and d.keys()=={"day","n","active_n","side"} and type(d["day"]) is str
              and d["day"] not in seen
              and type(d["n"]) is int and type(d["active_n"]) is int and 0<=d["active_n"]<=d["n"]
              and 0<d["n"]<=4*178 and type(d["side"]) is dict and set(d["side"])==set(SIDES),"SCALE_DAY")
        stamp = date.fromisoformat(d["day"])
        check(stamp.isoformat()==d["day"] and stamp.weekday()<5,"SCALE_DAY")
        seen.add(d["day"])
        for v in d["side"].values():
            check(type(v) is dict and v.keys()=={*_MEANS,"rmse","hits","votes","hit_rate"}
                  and all(_number(v[k]) for k in _MEANS) and type(v["hits"]) is type(v["votes"]) is int
                  and 0<=v["hits"]<=v["votes"]<=d["n"] and 0<=v["coverage80"]<=v["coverage90"]<=1
                  and 0<=v["width80"]<=v["width90"] and all(v["score"+q]>=v["width"+q] for q,_ in _LIMITS)
                  and v["mae"]>=0 and v["mse"]>=0 and _number(v["rmse"]) and v["rmse"]==sqrt(v["mse"])
                  and (_number(v["hit_rate"]) and v["hit_rate"]==v["hits"]/v["votes"] if v["votes"]
                       else v["hit_rate"] is None),"SCALE_SIDE")
    return dict(days=len(rows),n=sum(d["n"] for d in rows),active_n=sum(d["active_n"] for d in rows),
                side={k:_merge([d["side"][k] for d in rows]) for k in SIDES})
