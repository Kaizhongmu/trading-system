"""HIST-25. Seasonal variance on closed five-minute bps returns only.

The replay owns exchange dates, regular-session eligibility and the T-2 cut.
This module never consumes the target tape or any realized market move.
"""
from datetime import date
from math import exp, fsum, isfinite, log

from . import seasonality
from .core import ET, check, instant

_RULE = dict(sessions=20, half_life_sessions=10)
_BUCKETS = 13
_MINIMUM = 10
_PRIORS = dict(primary=10, fast=5, slow=20)


def _day(value):
    check(type(value) is str, "SCALE_DATE")
    day = date.fromisoformat(value)
    check(day.isoformat()==value and day.weekday()<5, "SCALE_DATE")
    return value


def _index(value):
    return type(value) is int and 0<=value<4


def _finite(value):
    return type(value) in (int,float) and isfinite(value)


def _member(observations):
    n = len(observations)
    fallback = dict(n=n, active=False, variance=None)
    if n<_MINIMUM:
        return fallback
    total = fsum(w for w,_ in observations)
    raw = [fsum((w/total)*(fsum(x*x for x in tape[j:j+6])/30)
                for w,tape in observations) for j in range(0,78,6)]
    check(all(map(isfinite,raw)), "SCALE_ENERGY")
    if min(raw)<=0:
        return fallback
    logs = {j:log(v) for j,v in enumerate(raw)}
    curve = [seasonality._fourier(logs,_BUCKETS,j) for j in range(_BUCKETS)]
    peak = max(curve)
    shape = [exp(v-peak) for v in curve]
    mass = fsum(raw)/fsum(shape)
    variance = [v*mass for v in shape]
    check(all(isfinite(v) and v>0 for v in variance), "SCALE_CURVE")
    return dict(n=n, active=True, variance=variance)


def fit(history,market):
    """Twenty ordered (date, four replay_beta._five_minute outputs) pairs, oldest first."""
    check(_index(market) and type(history) in (list,tuple)
          and len(history)==_RULE["sessions"], "SCALE_WINDOW")
    samples = {str(i):[] for i in range(4) if i!=market}
    through = ""
    try:
        for pair,w in zip(history,seasonality._weights(_RULE)):
            check(type(pair) in (list,tuple) and len(pair)==2, "SCALE_PAIR")
            day,tape = pair
            check(_day(day)>through and type(tape) in (list,tuple) and len(tape)==4, "SCALE_SEQUENCE")
            through = day
            for i,values in enumerate(tape):
                if values is None:
                    continue
                check(type(values) in (list,tuple) and len(values)==78
                      and all(_finite(x) and isfinite(x*x) for x in values), "SCALE_RETURNS")
                if i!=market:
                    samples[str(i)].append((w,values))
        return dict(through=through, market=market, members={k:_member(v) for k,v in samples.items()})
    except OverflowError as exc:
        raise ValueError("SCALE_OVERFLOW") from exc


def scales(model,member,slot_end,prior):
    """Integrate [t,t+6) and shrink in log variance, returning six-minute sigmas."""
    market = model["market"]
    check(_index(market) and _index(member) and member!=market and _finite(prior) and prior>0,
          "SCALE_INPUT")
    t = instant(slot_end).astimezone(ET)
    minute = t.hour*60+t.minute
    check(slot_end.endswith(("-04:00","-05:00")) and t.weekday()<5
          and t.date().isoformat()>_day(model["through"]) and not (t.second or t.microsecond)
          and 600<=minute<=954 and minute%2==0, "SCALE_SLOT")
    row = model["members"][str(member)]
    n,active,v = row["n"],row["active"],row["variance"]
    check(type(n) is int and 0<=n<=_RULE["sessions"] and type(active) is bool, "SCALE_COUNT")
    if not active:
        check(v is None, "SCALE_INACTIVE")
        return dict.fromkeys(_PRIORS,float(prior)) | {"active":False}
    check(n>=_MINIMUM and type(v) is list and len(v)==_BUCKETS
          and all(_finite(x) and x>0 for x in v), "SCALE_VARIANCE")
    j,offset = divmod(minute-570,30)
    first = min(6,30-offset)
    integrated = first*v[j] + ((6-first)*v[j+1] if first<6 else 0.)
    check(isfinite(integrated) and integrated>0, "SCALE_HORIZON")
    # Half the log variance ratio equals the log standard deviation ratio.
    change = .5*log(integrated)-log(prior)
    bound = log(2.)
    result = dict(active=True)
    for name,p in _PRIORS.items():
        shift = max(-bound,min(bound,(n/(n+p))*change))
        value = prior*exp(shift)
        check(isfinite(value) and value>0, "SCALE_VALUE")
        result[name] = value
    return result
