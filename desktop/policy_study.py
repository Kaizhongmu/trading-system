"""Append anonymous daily policy windows to the existing pinned pool study."""
from statistics import fmean

from trading_system import late_state, policy_intervals, policy_replay, policy_windows
from trading_system import replay_candidate, risk_bands, risk_reports
from trading_system.core import ET, canonical, check, decode, instant
from trading_system.intraday_tuning import _numeric
from trading_system.shadow_exchange import private_read, timestamp
from .replay_projection import _snapshot


def _bind(value, required):
    check(required.keys()<=value.keys() and canonical({k:value[k] for k in required})==canonical(required),"POLICY_BINDING")


def _read(ref,reader,method,origin,after,days):
    folder,pin,protocol,plan_pin,review,review_pin = ref
    plan = replay_candidate.read_locked(protocol,risk_reports._pin(plan_pin))
    proof = decode(private_read(review,risk_reports._pin(review_pin)))
    limits = dict(schema=method["schema"],**reader.LIMITS)
    _bind(plan,dict(method=method,**limits))
    _bind(plan["origin"],origin)
    _bind(proof,dict(plan=plan_pin,summary=risk_reports._pin(pin),verified=True,
                     last=days[-1],through=days[-3],days=len(days),**limits))
    check(proof["independent"] is False and instant(after)<=instant(plan["registered_at"])
          <=instant(proof["checked"])<=instant(timestamp()),"POLICY_RECEIPT_TIME")
    count = 8 if reader is policy_replay else 6
    _bind(proof["checks"],dict(preseal=len(days),denied=0,postprefix_reads=0,raw_tape_reads=0,
                               checks=count*len(days)))
    doc,rows = reader.read_results(folder,pin)
    _bind(doc,dict(pin=plan_pin,promotions=0,eliminations=0,head=risk_reports._pin(proof["head"]),
                   state=risk_reports._pin(proof["state"]),**limits))
    first = decode(private_read(folder/"origin.json",risk_reports._pin(doc["origin"])))
    _bind(first,dict(pin=plan_pin,clock_pin=risk_reports._pin(proof["clock"]),**reader.LIMITS))
    check(doc["independent"] is False and [r["day"] for r in rows]==days
          and type(proof["files"]) is int and proof["files"]==3*len(days)+len(doc["months"])+3,"POLICY_SCOPE")
    return proof,rows


def _side(grades,name):
    result = {}
    for level in ("80","90"):
        cells = [g["metrics"][name][level] for g in grades]
        check(all(type(c["hit"]) is bool and _numeric(c["width"]) and _numeric(c["score"])
                  and c["score"]>=c["width"]>=0 and (not c["hit"] or c["score"]==c["width"])
                  for c in cells),"POLICY_INTERVAL")
        result["h"+level] = sum(c["hit"] for c in cells)
        result["w"+level] = fmean(c["width"] for c in cells)
        result["s"+level] = fmean(c["score"] for c in cells)
    return result


def _interval(points,grades):
    check(len(grades)==len(points),"POLICY_PAIRS")
    if not grades:
        return None
    for point,g in zip(points,grades):
        _bind(g,dict(step=point["step"],lead=point["lead"]))
        base = point["sides"]["adaptive"]
        for level in ("80","90"):
            _bind(g["metrics"]["reference"][level],dict(hit=base["hits"][level],width=base["span"][level]))
        for key in ("reference","control"):
            a,b = (g["metrics"][key][q] for q in ("80","90"))
            check(a["hit"]<=b["hit"] and a["width"]<=b["width"],"POLICY_NESTED")
    return dict(n=len(grades),baseline=_side(grades,"reference"),candidate=_side(grades,"control"))


def _project(bands,rows,intervals):
    check(len(bands)==len(rows)==len(intervals),"POLICY_LENGTH")
    method = policy_windows.METHOD
    grid = risk_bands.SLOTS[117:120]  # 13:56, 13:58 and 14:00 ET
    result,history = [],[]
    for i,(old,r,v) in enumerate(zip(bands,rows,intervals)):
        past = result[i-2] if i>=2 else None
        matured = bool(past and past["status"]=="scheduled" and past["complete"])
        if matured:
            history.append(past["day"])
        day,status = old["day"],r["status"]
        check(status in ("ordinary","scheduled","quarantine")
              and (status=="quarantine")==(day==method["exception"]),"POLICY_STATUS")
        cap = past["day"] if past else None
        common = dict(day=day,status=status,cap=cap,matured=matured,through=history[-1] if history else None)
        n = min(len(history),method["max_events"])
        issued = min(3,max(0,old["issued"]-117))
        scored = min(3,max(0,old["all"]["n"]-117))
        complete = old["reason"] is None
        _bind(r,dict(common,n=n,active=n>=method["min_events"],
                     issued=issued,complete=complete,reason=old["reason"],**policy_replay.LIMITS))
        _bind(v,dict(common,n=len(history),active=len(history)>=policy_intervals.METHOD["window"],
                     parent=r["receipt"],full=complete and status=="scheduled",scored=scored,
                     **policy_intervals.LIMITS))
        risk_reports._pin(v["version"])
        scale = r["scale"]
        check(_numeric(scale) and method["lower"]<=scale<=method["upper"]
              and (r["active"] or scale==method["fixed"]),"POLICY_SCALE")
        points = r["grades"]
        steps = [g["step"] for g in points]
        check(scored<=issued and steps==list(grid[:scored])
              and all(type(g["step"]) is int and type(g["lead"]) is int and
                      g["lead"]==4-2*grid.index(g["step"]) for g in points)
              and (not complete or len(points)==3),"POLICY_STEPS")
        scores = {}
        for k in policy_windows.TRACK:
            values = [g["log"][k] for g in points]
            check(all(_numeric(x) for x in values),"POLICY_SCORE")
            scores[k] = fmean(values) if values else None
        matches = points if status=="scheduled" and v["active"] else []
        result.append(dict(day=day,status=status,issued=issued,scored=len(points),complete=complete,
                      history=len(history),n=n,active=r["active"],scale=scale,
                      interval=_interval(matches,v["grades"]),**scores))
    check(sum(r["status"]=="scheduled" for r in result)==method["events"],"POLICY_EVENTS")
    return result


def overlay(page,manifest,refs):
    value = _snapshot(page,manifest["projection_sha256"],has_risk=True)
    check(value["schema"]==manifest["schema"] and late_state.no_credit(value) and late_state.no_credit(manifest)
          and {"bands","bands_at","pool","pool_at"}<=value.keys()
          and not {"policy","policy_at"}.intersection(value) and len(refs)==12,"POLICY_TEMPLATE")
    days,_ = risk_reports._calendar()
    check([b["day"] for b in value["bands"]]==days,"POLICY_DATES")
    origin = dict(plan=manifest["bands_plan_sha256"],summary=manifest["bands_sha256"],
                  review=manifest["bands_receipt_sha256"],price=manifest["bands_price_sha256"])
    first,rows = _read(refs[:6],policy_replay,policy_windows.METHOD,origin,value["bands_at"],days)
    source = {k:first[k] for k in ("plan","summary","head","state","clock")}
    last,intervals = _read(refs[6:],policy_intervals,policy_intervals.METHOD,dict(source,proof=refs[5]),
                           first["checked"],days)
    check(last["clock"]==first["clock"],"POLICY_CLOCK")
    value["policy_at"] = instant(last["checked"]).astimezone(ET).isoformat(timespec="microseconds")
    value["policy"] = _project(value["bands"],rows,intervals)
    return canonical(value)


def lineage(base,refs):
    ref,expected = refs
    return dict(base,pool_projection=base["projection_sha256"],projection_sha256=expected,
                policy_sha256=ref[1],policy_plan_sha256=ref[3],policy_receipt_sha256=ref[5],
                intervals_sha256=ref[7],intervals_plan_sha256=ref[9],intervals_receipt_sha256=ref[11])
