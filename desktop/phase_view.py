"""HIST-27. Attach anonymous daily contrasts to their verified HIST-20 parent."""
from math import isclose

from trading_system import late_state, phase_metrics, phase_replay, phase_scale, risk_reports
from trading_system.core import ET, canonical, check, instant
from trading_system.shadow_exchange import timestamp
from .policy_study import _bind
from .replay_projection import _snapshot


def _grid(grid,base,issued):
    n = grid["n"]
    check(grid["issued"]==issued and n==(base["n"] if issued else 0),"PHASE_VIEW_PAIRS")
    if not n:
        return None
    side,aci = grid["side"],grid["aci"]
    primary,old,zero = side["primary"],side["base"],side["zero"]
    _bind(old,dict(hits=base["hits"],votes=base["votes"],h80=base["g80"],h90=base["g90"]))
    check(all(isclose(x,y,rel_tol=1e-12,abs_tol=1e-10) for x,y in (
        (old["log_score"],base["log"]/n),(old["mae"],base["absolute"]/n),
        (old["rmse"]**2,base["square"]/n))),"PHASE_VIEW_ORIGIN")
    # Parent direction, error, Gaussian counts and log already live in bands.
    return [n,primary["log_score"],zero["log_score"],zero["mae"],primary["h80"],primary["h90"],
            primary["w80"],primary["w90"],old["w80"],old["w90"],
            aci["n"],aci["h80"],aci["h90"],aci["w80"],aci["w90"]]


def _project(rows,bands):
    method = phase_scale.METHOD
    days,_ = risk_reports._calendar()
    check(len(rows)==len(bands)==len(days)==method["days"],"PHASE_VIEW_LENGTH")
    phase_metrics._validate(rows)
    full,usable,items = [],[],[]
    for i,(r,b) in enumerate(zip(rows,bands)):
        end = max(i+1-method["lag"],0)
        ref = sum(full[max(0,end-method["prior_days"]):end])>=method["min_reference"]
        n = sum(usable[max(0,end-method["window"]):end])
        active = ref and n>=method["minimum"]
        full.append(b["reason"] is None and b["issued"]==len(phase_scale.STEPS))
        usable.append(full[-1] and ref)
        cap = days[end-1] if end else None
        check(b["day"]==days[i] and b["cutoff"]==cap,"PHASE_VIEW_CLOCK")
        if active:
            version = risk_reports._pin(r["version"])[:12]
            risk_reports._pin(r["scale"])
        else:
            check(r["version"] is r["scale"] is None,"PHASE_VIEW_WARMUP")
            version = None
        changed = bool(active and i and rows[i-1]["active"] and rows[i-1]["version"]!=r["version"])
        update = changed and rows[i-1]["scale"]!=r["scale"]
        _bind(r,dict(day=b["day"],reason=b["reason"],full=full[-1],active=active,reference=ref,n=n,
                     cap=cap,matured=bool(end and usable[end-1]),changed=changed,table_update=update,
                     **phase_replay.LIMITS))
        issued = b["issued"] if active else 0
        items.append(dict(day=r["day"],n=n,version=version,update=update,
                          all=_grid(r["grids"]["all"],b["all"],issued),
                          six=_grid(r["grids"]["six"],b["six"],(issued+2)//3)))
    return items


def overlay(page,manifest,refs):
    data = _snapshot(page,manifest["projection_sha256"],has_risk=True)
    check(data["schema"]==manifest["schema"] and late_state.no_credit(data) and late_state.no_credit(manifest)
          and {"bands","bands_at","stock","stock_at"}<=data.keys() and len(data["stock"])==39
          and not {"phase","phase_at"}.intersection(data),"PHASE_TEMPLATE")
    from trading_system import phase_reports
    summary,rows,proof = phase_reports.read(refs)
    _bind(summary,dict(schema=phase_scale.METHOD["schema"],pin=risk_reports._pin(refs[0]["pin"]),
                       state=risk_reports._pin(refs[2]),promotions=0,eliminations=0,**phase_replay.LIMITS))
    _bind(proof["origin"],{k:risk_reports._pin(manifest["bands"+suffix+"_sha256"]) for k,suffix in
                           (("plan","_plan"),("summary",""),("review","_receipt"),("price","_price"))})
    when = instant(proof["checked"])
    check(instant(data["stock_at"])<when<=instant(timestamp()),"PHASE_TEMPLATE_TIME")
    data["phase_at"] = when.astimezone(ET).isoformat(timespec="microseconds")
    data["phase"] = _project(rows,data["bands"])
    return canonical(data)


def lineage(base,refs):
    (args,summary,state,_,receipt),expected = refs
    return dict(base,stock_projection=base["projection_sha256"],projection_sha256=risk_reports._pin(expected),
                phase_sha256=risk_reports._pin(summary),phase_plan_sha256=risk_reports._pin(args["pin"]),
                phase_state_sha256=risk_reports._pin(state),phase_receipt_sha256=risk_reports._pin(receipt))
