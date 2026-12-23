"""HIST-26 diagnostics. One paired daily observation per mode and contrast."""
from math import fsum, sqrt
from statistics import fmean

from . import preopen_signal as signal, training
from .core import check

LAGS = {"recent": 2, "delay": 82}


def _side(rows, arm):
    items = [d["side"][arm] for d in rows]
    n = sum(d["n"] for d in rows)
    votes, hits = (sum(r[k] for r in items) for k in ("votes", "hits"))
    check(0 <= hits <= votes <= n and n == signal.METHOD["members"] * len(items), "PREOPEN_SCORES")
    return dict(log_score=fsum(r["log_sum"] for r in items)/n,
                mae=fsum(r["abs_sum"] for r in items)/n,
                rmse=sqrt(fsum(r["square_sum"] for r in items)/n),
                hits=hits, votes=votes, accuracy=hits/votes if votes else None,
                **{k:fsum(r[k] for r in items)/n for k in ("h80", "h90", "w80", "w90")})


def _hac5(values):
    """Descriptive Bartlett sensitivity. Do not substitute this for day_test."""
    mu = fmean(values)
    errors = [x-mu for x in values]
    variance = fsum(e*e for e in errors)
    variance += 2*fsum((1-j/6)*fsum(a*b for a,b in zip(errors[j:], errors))
                       for j in range(1,6))
    return mu*len(values)/sqrt(variance) if len(values)>5 and variance>0 else None


def aggregate(rows):
    check([r["day"] for r in rows] == sorted({r["day"] for r in rows}), "PREOPEN_DUPLICATE")
    results, tests = {}, {}
    for mode in LAGS:
        paired = [(r["day"], r["modes"][mode]) for r in rows if r["modes"][mode] is not None]
        if not paired:
            results[mode] = None
            continue
        sample = [r for _,r in paired]
        metrics = {a:_side(sample,a) for a in signal.ARMS}
        comparisons = {}
        for arm in signal.ARMS[1:]:
            by_day = {day:[(r["side"]["signal"]["log_sum"]-r["side"][arm]["log_sum"])/r["n"]]
                      for day,r in paired}
            values = [v[0] for v in by_day.values()]
            test = training.day_test(by_day, aggregation="mean", alternative="greater")
            tests[mode+"_"+arm] = test
            comparisons[arm] = dict(mean=fmean(values), t=test.get("t"), nw5=_hac5(values),
                                    q=None, improved=sum(x>0 for x in values))
        counts = {k:sum(d["aci"][k] for d in sample) for k in ("n","h80","h90","w80","w90")}
        aci = dict(n=counts["n"], **{k:counts[k]/counts["n"] if counts["n"] else None
                                     for k in ("h80","h90","w80","w90")})
        results[mode] = dict(days=len(sample), n=sum(r["n"] for r in sample),
                             metrics=metrics, differences=comparisons, aci=aci)
    check(len(tests)==len(LAGS)*(len(signal.ARMS)-1), "PREOPEN_FAMILY")
    family = training.family_tests(list(tests), tests)
    for mode,r in results.items():
        for arm,diff in r["differences"].items():
            key = mode+"_"+arm
            diff["q"] = family["q_adjusted"].get(key)
            diff["screen"] = (training.factor_screen(r["days"],diff["t"],diff["q"])
                              if diff["q"] is not None else False)
    return dict(results=results, family=family, tests=tests)
