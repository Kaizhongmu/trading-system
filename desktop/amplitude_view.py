"""HIST-28. Compact anonymous paired diagnostics from a verified HIST-27 projection."""
from math import isclose

from trading_system import amplitude, amplitude_replay, late_state, phase_scale, risk_reports
from trading_system.core import ET, canonical, check, digest, instant
from trading_system.shadow_exchange import timestamp
from trading_system.stock_scale_metrics import _number
from .policy_study import _bind
from .replay_projection import _snapshot


def _near(x,y):
    return _number(x) and isclose(x,y,abs_tol=1e-10,rel_tol=1e-11)


def _grid(g,parent,base,issued,weight):
    n = parent[0] if issued and parent else 0
    _bind(g,dict(issued=issued,n=n,missing=issued-n))
    if not n:
        empty = amplitude._empty()
        for s in empty["side"].values():
            s["log_score"] = None
        _bind(g,empty)
        return None
    s,a = g["side"],g["aci"]
    p,old,z = s["primary"],s["old"],s["zero"]
    _bind(old,dict(hits=base["hits"],votes=base["votes"],h80=parent[4],h90=parent[5]))
    _bind(z,dict(hits=0,votes=0))
    check(n==base["n"] and _near(old["log_score"],parent[1]) and _near(z["log_score"],parent[2])
          and _near(old["mae"],base["absolute"]) and _near(z["mae"],parent[3]*n),"AMP_VIEW_PARENT")
    for side in (p,old,z,a):
        size = a["n"] if side is a else n
        check(type(size) is type(side["h80"]) is type(side["h90"]) is int
              and 0<=side["h80"]<=side["h90"]<=size<=n,"AMP_VIEW_INTERVAL")
    check(_number(p["mae"]) and p["mae"]>=0 and _number(p["log_score"]),"AMP_VIEW_SCORE")
    if weight==0:
        _bind(p,z)
    else:
        _bind(p,dict(hits=old["hits"],votes=old["votes"]))
    # Preserve exact daily means for both contrasts. MAE is an absolute-error sum until display.
    return [n,p["log_score"],p["mae"],p["hits"],p["votes"],p["h80"],p["h90"],
            a["n"],a["h80"],a["h90"],old["log_score"],z["log_score"],z["h80"],z["h90"]]


def _project(rows,phase,bands):
    days,_ = risk_reports._calendar()
    check(len(rows)==len(phase)==len(bands)==len(days),"AMP_VIEW_LENGTH")
    full,items,alerts = [],[],{"old":[],"zero":[]}
    rule = amplitude.METHOD
    for i,(r,parent,b) in enumerate(zip(rows,phase,bands)):
        end = max(0,i+1-rule["lag"])
        n = sum(full[max(0,end-rule["window"]):end])
        active = n>=rule["minimum"]
        cap = days[end-1] if end else None
        check(parent["day"]==b["day"]==days[i] and b["cutoff"]==cap,"AMP_VIEW_DAY")
        issued = b["issued"] if parent["version"] else 0
        full.append(bool(issued) and b["reason"] is None)
        check(not full[-1] or issued==len(amplitude.STEPS)==parent["all"][0],"AMP_VIEW_FULL")
        changed = bool(active and i and rows[i-1]["active"] and rows[i-1]["version"]!=r["version"])
        _bind(r,dict(day=days[i],through=cap,n=n,active=active,changed=changed,reason=b["reason"],
                     full=full[-1],mature=bool(end and full[end-1]),**amplitude_replay.LIMITS))
        w = r["weights"]
        if active:
            check(set(w)==set(rule["prior"]) and all(map(_number,w.values()))
                  and r["version"]==digest(canonical(w)),"AMP_VIEW_VERSION")
            weight = w["primary"]
            slope = weight*(n+rule["prior"]["primary"])/n
            check(0<=weight<=n/(n+rule["prior"]["primary"]) and
                  all(_near(w[k],slope*n/(n+prior)) for k,prior in rule["prior"].items()),"AMP_VIEW_WEIGHT")
        else:
            check(w is r["version"] is None,"AMP_VIEW_WARMUP")
            weight,issued = None,0
        grids = r["grids"]
        item = dict(day=days[i],n=n,weight=weight,version=r["version"][:12] if active else None,
                    all=_grid(grids["all"],parent["all"],b["all"],issued,weight),
                    six=_grid(grids["six"],parent["six"],b["six"],(issued+2)//3,weight))
        alarm = phase_scale.monitor(days[i],alerts,grids["all"])
        _bind(r,dict(alarm=alarm))
        items.append(dict(item,alarm=alarm))
    return items


def overlay(html,replay,refs):
    value = _snapshot(html,replay["projection_sha256"],has_risk=True)
    check(value["schema"]==replay["schema"] and late_state.no_credit(value) and late_state.no_credit(replay)
          and {"bands","phase","phase_at"}<=value.keys() and not {"amplitude","amplitude_at"}.intersection(value),
          "AMP_TEMPLATE")
    args,summary,state,_,_ = refs
    source,sp,st,_,proof_pin = args["refs"]
    _bind(replay,dict(phase_plan_sha256=risk_reports._pin(source["pin"]),phase_sha256=risk_reports._pin(sp),
                      phase_state_sha256=risk_reports._pin(st),phase_receipt_sha256=risk_reports._pin(proof_pin)))
    from trading_system import amplitude_reports
    doc,rows,proof = amplitude_reports.read(refs)
    _bind(doc,dict(schema=amplitude.METHOD["schema"],plan=risk_reports._pin(args["pin"]),
                   state=risk_reports._pin(state),promotions=0,eliminations=0,**amplitude_replay.LIMITS))
    _bind(proof,dict(plan=args["pin"],summary=risk_reports._pin(summary),state=state))
    when = instant(proof["checked"])
    check(instant(value["phase_at"])<when<=instant(timestamp()),"AMP_VIEW_TIME")
    value["amplitude_at"] = when.astimezone(ET).isoformat(timespec="microseconds")
    value["amplitude"] = _project(rows,value["phase"],value["bands"])
    return canonical(value)


def lineage(base,refs):
    (args,summary,state,_,proof),expected = refs
    return dict(base,phase_projection=base["projection_sha256"],projection_sha256=risk_reports._pin(expected),
                amplitude_plan_sha256=risk_reports._pin(args["pin"]),amplitude_sha256=risk_reports._pin(summary),
                amplitude_state_sha256=risk_reports._pin(state),amplitude_receipt_sha256=risk_reports._pin(proof))
