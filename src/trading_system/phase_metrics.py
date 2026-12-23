"""HIST-27. Anonymous, paired diagnostics only. The caller supplies the complete date spine."""
from datetime import date
from math import fsum, isclose, sqrt
from statistics import fmean

from . import risk_bands, training
from .core import check
from .policy_intervals import metrics
from .stock_scale_metrics import _number, _score
from .tuning_reports import hac_pairs

ARM = ("primary","base","zero","time","level","global","fast","slow")
_CONTRASTS = tuple(("primary",k) for k in ARM[1:6]) + (("fast","base"),("slow","base"))
_LEVELS = ("80","90")
_PRIMARY = "2026_all_primary_base"


def _check_inputs(points,labels):
    slots = risk_bands.SLOTS
    check(type(points) is list and len(points)<=len(slots) and type(labels) is dict,"PHASE_INPUT")
    check(all(type(k) is int and _number(v) for k,v in labels.items())
          and labels.keys() <= set(slots[:len(points)]),"PHASE_LABEL")
    for step,p in zip(slots,points):
        check(type(p) is dict and p.keys()=={"step","cell","mu","sd","aci"}
              and type(p["step"]) is int and p["step"]==step and _number(p["mu"])
              and type(p["cell"]) is int and 0<=p["cell"]<9,"PHASE_POINT")
        sd = p["sd"]
        check(type(sd) is dict and sd.keys()==set(ARM) and all(_number(v) and v>0 for v in sd.values())
              and sd["primary"]==sd["zero"],"PHASE_SCALE")
        b = p["aci"]
        if b is not None:
            check(type(b) is dict and b.keys()==set(_LEVELS)
                  and all(type(v) is list and len(v)==2 and all(map(_number,v)) for v in b.values())
                  and b["90"][0]<=b["80"][0]<=b["80"][1]<=b["90"][1],"PHASE_ACI")


def _avg(items,key,n):
    return fsum(size*v[key] for size,v in items)/n if n else None


def _bands(items,n):
    result = {}
    for q in _LEVELS:
        hits = sum(v["h"+q] for _,v in items)
        result.update({"h"+q:hits,"coverage"+q:hits/n if n else None,
                       "w"+q:_avg(items,"w"+q,n),"score"+q:_avg(items,"score"+q,n)})
    return result


def _combine(issued,scored,*,daily=False):
    """Combine either single slots or daily grids. Only log_score weights records equally."""
    n = sum(r["n"] for r in scored)
    aci = [(r["aci"]["n"],r["aci"]) for r in scored if r["aci"]["n"]]
    m = sum(size for size,_ in aci)
    side = {}
    for k in ARM:
        items = [(r["n"],r["side"][k]) for r in scored]
        hits,votes = (sum(v[f] for _,v in items) for f in ("hits","votes"))
        # Pool squared errors before taking the root. Never average daily RMSEs.
        mse = fsum(size*(v["mse"] if daily else v["rmse"]**2) for size,v in items)/n if n else None
        side[k] = dict(log_score=fmean(v["log_score"] for _,v in items) if n else None,
                       slot_log_score=_avg(items,"slot_log_score",n),mae=_avg(items,"mae",n),
                       rmse=sqrt(mse) if n else None,hits=hits,votes=votes,accuracy=hits/votes if votes else None,
                       **_bands(items,n))
    bands = dict(n=m,**_bands(aci,m))
    check(all(x is None or _number(x) for row in (*side.values(),bands) for x in row.values()),"PHASE_NONFINITE")
    return dict(days=int(bool(n)) if daily else len(scored),issued=issued,n=n,missing=issued-n,side=side,aci=bands)


def _slot(p,y):
    side = {}
    for k in ARM:
        v = _score(y,0. if k=="zero" else p["mu"],p["sd"][k])
        check(all(map(_number,v.values())),"PHASE_NONFINITE")
        for q in _LEVELS:
            v["h"+q] = v.pop("coverage"+q)
            v["w"+q] = v.pop("width"+q)
        v["slot_log_score"] = v["log_score"]
        side[k] = v
    aci = dict(n=int(p["aci"] is not None))
    if aci["n"]:
        for q,b in metrics(y,p["aci"]).items():
            aci.update({"h"+q:int(b["hit"]),"w"+q:b["width"],"score"+q:b["score"]})
    return dict(n=1,side=side,aci=aci)


def grade(points,labels):
    """Validate the entire issued prefix, then score exactly the labelled steps of each fixed grid."""
    _check_inputs(points,labels)
    try:
        paired = {p["step"]:_slot(p,labels[p["step"]]) for p in points if p["step"] in labels}
        result = {}
        for key,grid in risk_bands.GRIDS.items():
            issued = sum(step<=points[-1]["step"] for step in grid) if points else 0
            result[key] = _combine(issued,[paired[s] for s in grid if s in paired],daily=True)
        return result
    except ArithmeticError as exc:
        raise ValueError("PHASE_OVERFLOW") from exc


def _counts(values,limit):
    return all(type(v) is int and 0<=v<=limit for v in values)


def _ratio(value,hits,n):
    return (_number(value) and value==hits/n) if n else value is None


def _validate(rows):
    try:
        _validate_grids(rows)
    except (KeyError,TypeError,AttributeError) as exc:
        raise ValueError("PHASE_SHAPE") from exc


def _validate_grids(rows):
    check(type(rows) is list,"PHASE_ROWS")
    prior = ""
    for r in rows:
        check(type(r) is dict and type(r.get("day")) is str and date.fromisoformat(r["day"]).isoformat()==r["day"]
              and r["day"]>prior and type(r.get("grids")) is dict and r["grids"].keys()==risk_bands.GRIDS.keys(),
              "PHASE_ORDER")
        prior = r["day"]
        a,b = r["grids"]["all"],r["grids"]["six"]
        for k,g in r["grids"].items():
            n = g["n"]
            check(_counts([g["issued"],n,g["missing"]],len(risk_bands.GRIDS[k]))
                  and n+g["missing"]==g["issued"] and type(g["days"]) is int and g["days"]==int(n>0)
                  and _counts([g["aci"]["n"]],n) and g["side"].keys()==set(ARM),"PHASE_COUNTS")
            for name,v in g["side"].items():
                check(_counts([v["hits"],v["votes"]],n) and v["hits"]<=v["votes"]
                      and (name!="zero" or not v["votes"])
                      and _ratio(v["accuracy"],v["hits"],v["votes"])
                      and all(_number(v[f]) if n else v[f] is None for f in ("log_score","slot_log_score","mae","rmse"))
                      and v["log_score"]==v["slot_log_score"] and (not n or min(v["mae"],v["rmse"])>=0
                          and (v["mae"]<=v["rmse"] or isclose(v["mae"],v["rmse"],rel_tol=1e-12))),
                      "PHASE_SCORES")
                if name!="zero":
                    check(all(v[f]==g["side"]["primary"][f] for f in ("mae","rmse","votes","hits")),"PHASE_MEAN")
            for name,v in (*g["side"].items(),("aci",g["aci"])):
                size = v["n"] if name=="aci" else n
                check(_counts([v["h80"],v["h90"]],size) and v["h80"]<=v["h90"]
                      and all(_ratio(v["coverage"+q],v["h"+q],size) for q in _LEVELS)
                      and all((_number(v[f]) and v[f]>=0) if size else v[f] is None
                              for f in ("w80","w90","score80","score90"))
                      and (not size or (v["w80"]<=v["w90"] and all(v["score"+q]>=v["w"+q] for q in _LEVELS))),
                      "PHASE_BANDS")
            check(all(g["side"]["primary"]["w"+q]==g["side"]["zero"]["w"+q] for q in _LEVELS),"PHASE_ZERO")
        check(b["issued"]==(a["issued"]+2)//3 and b["n"]<=a["n"] and b["missing"]<=a["missing"]
              and 0<=a["aci"]["n"]-b["aci"]["n"]<=a["n"]-b["n"],"PHASE_SUBSET")


def summary(rows):
    """One equally weighted log score per scored date. Other measures pool their own valid slots."""
    _validate(rows)
    result = {}
    for k in risk_bands.GRIDS:
        grids = [r["grids"][k] for r in rows]
        result[k] = _combine(sum(g["issued"] for g in grids),[g for g in grids if g["n"]])
    return result


def inference(rows):
    """One predeclared BY family. HAC5 keeps unscored session positions, including interruptions."""
    _validate(rows)
    tests = {}
    for span in ("full","2026"):
        group = rows if span=="full" else [r for r in rows if r["day"].startswith("2026-")]
        for key in risk_bands.GRIDS:
            for a,b in _CONTRASTS:
                days,pairs = {},{}
                for i,r in enumerate(group):
                    g = r["grids"][key]
                    if g["n"]:
                        delta = g["side"][a]["log_score"]-g["side"][b]["log_score"]
                        pairs[i] = delta
                        days[r["day"]] = [delta]
                    else:
                        days[r["day"]] = []
                report = training.day_test(days,aggregation="mean",alternative="greater")
                report["nw5"] = hac_pairs(pairs) if report["status"]=="MEASURED" else None
                tests[f"{span}_{key}_{a}_{b}"] = report
    family = training.family_tests(list(tests),tests)
    for k,t in tests.items():
        t["q"] = family["q_adjusted"].get(k)
    return dict(primary=_PRIMARY,tests=tests,family=family)
