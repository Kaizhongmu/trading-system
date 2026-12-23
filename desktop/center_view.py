"""Append only matched daily aggregates from the externally verified mean calibration."""
from math import isclose

from trading_system import center_replay as replay, center_study as study, late_state, replay_candidate, risk_reports
from trading_system.core import ET, canonical, check, decode, digest, instant
from trading_system.intraday_tuning import _numeric
from trading_system.shadow_exchange import private_read, timestamp
from .policy_study import _bind
from .replay_projection import _snapshot


def _read(refs,manifest,after,days):
    source,summary,protocol,pin,review,receipt = refs
    plan = replay_candidate.read_locked(protocol,risk_reports._pin(pin))
    proof = decode(private_read(review,risk_reports._pin(receipt)))
    limits = dict(schema=study.METHOD["schema"],**replay.LIMITS)
    clock = risk_reports._pin(proof["clock"])
    origin = dict(plan=manifest["bands_plan_sha256"],summary=manifest["bands_sha256"],
                  review=manifest["bands_receipt_sha256"],price=manifest["bands_price_sha256"],
                  head=risk_reports._pin(plan["origin"]["head"]))
    _bind(plan,dict(method=study.METHOD,origin=origin,clock=clock,**limits))
    _bind(proof,dict(plan=pin,summary=risk_reports._pin(summary),verified=True,days=len(days),
                     last=days[-1],through=days[-3],files=3*len(days)+study.METHOD["months"]+3,**limits))
    _bind(proof["checks"],dict(preseal=len(days),checks=8*len(days),denied=0,
                               postprefix_reads=0,raw_tape_reads=0))
    check(instant(after)<instant(plan["registered_at"])<=instant(proof["checked"])<=instant(timestamp()),
          "CENTER_WITNESS_TIME")
    doc,rows = replay.read_results(source,summary,state_pin=risk_reports._pin(proof["state"]))
    first = dict(pin=pin,clock=clock,parent=origin,rule=study.identity(),**replay.LIMITS)
    _bind(doc,dict(pin=pin,origin=digest(canonical(first)),head=risk_reports._pin(proof["head"]),
                   state=risk_reports._pin(proof["state"]),promotions=0,eliminations=0,**limits))
    check([r["day"] for r in rows]==days,"CENTER_DATES")
    return instant(proof["checked"]).astimezone(ET).isoformat(timespec="microseconds"),rows


def _counts(n,*values):
    check(all(type(x) is int and 0<=x<=n for x in values),"CENTER_COUNTS")


def _grid(g,base,active):
    n = g["n"]
    _counts(len(study.STEPS),n)
    check(n==(base["n"] if active else 0),"CENTER_OBSERVED")
    if not n:
        check(canonical(g)==canonical(study._blank()),"CENTER_EMPTY")
        return None
    sides = g["side"]
    old,zero = sides["old"],sides["zero"]
    # HIST-20 uses fsum; HIST-24 accumulates each grid sequentially.
    _bind(old,dict(hits=base["hits"],votes=base["votes"],h80=base["g80"],h90=base["g90"]))
    _bind(zero,dict(hits=0,votes=0))
    for s in sides.values():
        _counts(n,s["votes"],s["h90"])
        _counts(s["votes"],s["hits"])
        _counts(s["h90"],s["h80"])
        check(_numeric(s["log_sum"]) and _numeric(s["abs_sum"]) and s["abs_sum"]>=0
              and _numeric(s["square_sum"]) and s["square_sum"]>=0,"CENTER_NUMBERS")
    check(all(isclose(side["log_sum"]/n,base[k]/n,rel_tol=0.,abs_tol=1e-10)
              for side,k in ((old,"log"),(zero,"matched")))
          and all(isclose(old[key],base[ref],rel_tol=1e-12,abs_tol=1e-8)
                  for key,ref in (("abs_sum","absolute"),("square_sum","square"))),"CENTER_PARENT_SCORES")
    out = [n,zero["abs_sum"]]
    for name in ("slope","drift","center","clock"):
        s = sides[name]
        item = [s[k] for k in ("log_sum","abs_sum","hits","votes")]
        if name in study.BANDS:
            p,b = g["paired"][name],g["bands"][name]
            _counts(min(old["votes"],s["votes"]),p["n"])
            _counts(p["n"],p["old"],p["new"])
            check(p["old"]<=old["hits"] and p["new"]<=s["hits"],"CENTER_COMMON")
            _counts(n,b["n"])
            _counts(b["n"],b["h90"])
            _counts(b["h90"],b["h80"])
            item.extend((p["n"],p["old"],p["new"],b["n"],b["h80"],b["h90"]))
        out.append(item)
    check(g["bands"]["center"]["n"]==g["bands"]["clock"]["n"],"CENTER_INTERVALS")
    return out


def _project(row,base):
    full = base["reason"] is None and base["issued"]==len(study.STEPS)
    active = row["n"]>=study.METHOD["minimum"]
    _counts(study.METHOD["window"],row["n"])
    _bind(row,dict(day=base["day"],reason=base["reason"],active=active,full=full,
                   issued=base["issued"] if active else 0,**replay.LIMITS))
    check(active or row["version"] is None,"CENTER_WARMUP")
    version = risk_reports._pin(row["version"])[:12] if active else None
    return dict(day=row["day"],version=version,n=row["n"],
                **{k:_grid(row["grids"][k],base[k],active) for k in study.METHOD["grids"]})


def overlay(page,manifest,refs):
    value = _snapshot(page,manifest["projection_sha256"],has_risk=True)
    check(value["schema"]==manifest["schema"] and late_state.no_credit(value) and late_state.no_credit(manifest)
          and {"bands","bands_at","pool","pool_at","policy","policy_at"}<=value.keys()
          and not {"center","center_at"}.intersection(value),"CENTER_TEMPLATE")
    days,_ = risk_reports._calendar()
    check(all([r["day"] for r in value[k]]==days for k in ("bands","policy")),"CENTER_TEMPLATE_DATES")
    value["center_at"],rows = _read(refs,manifest,value["policy_at"],days)
    value["center"] = [_project(r,b) for r,b in zip(rows,value["bands"])]
    return canonical(value)


def lineage(base,refs):
    ref,expected = refs
    return dict(base,policy_projection=base["projection_sha256"],projection_sha256=expected,
                center_sha256=ref[1],center_plan_sha256=ref[3],center_receipt_sha256=ref[5])
