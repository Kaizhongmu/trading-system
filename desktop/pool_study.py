"""Extend a verified anonymous Mac snapshot with one daily study. No source filenames."""
from math import isclose

from trading_system import daily_pool as pool, daily_pool_replay as walk, pool_reports
from trading_system import late_state, replay_candidate
from trading_system.core import canonical, check, decode, digest, instant
from trading_system.intraday_tuning import _numeric
from trading_system.shadow_exchange import private_read, timestamp
from .replay_projection import _snapshot


def _order(n):
    rows = []
    for i in range(n):
        for book,price in (("open","forecast"),("close","review")):
            rows.extend(((i,"records",book),(i,"raw",price)))
            if i>=23:
                rows.append((i,"control",price))
    return digest(canonical(rows))


def _proof(manifest,plan,doc,ack,pin,dates):
    check(plan["plan"]==manifest["issuer_plan_sha256"] and plan["summary"]==manifest["issuer_sha256"]
          and plan["receipt"]==manifest["issuer_receipt_sha256"] and plan["schema"]==doc["schema"]=="HIST-21"
          and canonical(plan["method"])==canonical(pool.METHOD)
          and all(canonical({k:v[k] for k in walk.LIMITS})==canonical(walk.LIMITS) for v in (doc,plan)),
          "POOL_PARENT")
    check(ack["verified"] is True and ack["production"] is ack["eligible"] is ack["orders"] is False
          and late_state.no_credit(ack) and doc["promoted"] is False and ack["summary"]==pin
          and ack["state"]==doc["state"] and ack["head"]==doc["head"] and ack["plan"]==doc["pin"]
          and ack["parent"]==plan["plan"] and ack["root"]==plan["summary"]
          and ack["last"]==dates[-1] and ack["training_cut"]==dates[-3] and ack["pending"]==dates[-2:]
          and instant(plan["registered_at"])<=instant(ack["checked"])<=instant(timestamp()),"POOL_PROOF")
    n = len(dates)
    scope = ack["inputs"]
    total = 2*n+len(doc["months"])+3
    expected = dict(inputs=4*n+2*(n-23),parent=total,order=_order(n),
                    blocked=0,chronology=n,before_label=n,guard="development prefix only",actual_holdout_reads=0)
    check(canonical([scope,ack["sessions"],ack["files"]])==canonical([expected,n,total]),"POOL_SCOPE")


def _project(r,old):
    s,b,n = r["side"],r["bands"],r["n"]
    check((r["day"],r["through"],n)==(old["day"],old["through"],old["n"])
          and all(b["joint"][k]==old[h] for k,h in (("n","band_n"),("h80","joint80"),("h90","joint90")))
          and all(s["joint"][k]==old[h] for k,h in (("votes","votes"),("hits","hits"),("abs_sum","joint_abs")))
          and s["base"]["abs_sum"]==old["abs_sum"] and s["matched"]["abs_sum"]==old["zero_abs"],
          "POOL_POINT_HISTORY")
    for k,field in (("joint","joint"),("matched","match"),("matched_beta","beta_match"),
                    ("base","base"),("beta","beta"),("zero","zero")):
        v = old[field+"_log"]
        check((not n and v is None) or (n and isclose(s[k]["log_sum"]/n,v,rel_tol=0.,abs_tol=1e-10)),
              "POOL_LOG_HISTORY")
    sides = {}
    for k in pool.SIDES:
        values = s[k]
        fields = ("log_sum","square_sum","abs_sum")
        check(all(_numeric(values[j]) and (n or values[j]==0) for j in fields)
              and values["square_sum"]>=0 and values["abs_sum"]>=0,"POOL_MOMENTS")
        sides[k] = {j:values[j] for j in (*fields,"votes","hits")}
    bands = {k:{j:b[k][j] for j in ("n","h80","h90")} for k in ("joint","mix")}
    params = {j:r["params"][j] for j in ("n","active","weights","drift")}
    return dict(day=r["day"],n=n,through=r["through"],version=r["version"][:12],
                trained=r["trained"],side=sides,bands=bands,params=params)


def overlay(page,manifest,ref):
    value = _snapshot(page,manifest["projection_sha256"],has_risk=True)
    check(value["schema"]==manifest["schema"] and late_state.no_credit(value) and late_state.no_credit(manifest)
          and {"bands","bands_at","issuer","issuer_at"}<=value.keys()
          and not {"pool","pool_at"}.intersection(value),"POOL_TEMPLATE")
    folder,pin,protocol,plan_pin,review,review_pin = ref
    plan = replay_candidate.read_locked(protocol,walk._pin(plan_pin))
    ack = decode(private_read(review,walk._pin(review_pin)))
    doc,rows = walk.read_results(folder,pin)
    dates = [r["day"] for r in rows]
    check(doc["pin"]==plan_pin and [r["day"] for r in value["issuer"]]==dates,"POOL_OVERLAP")
    _proof(manifest,plan,doc,ack,pin,dates)
    pool_reports._scope(doc,rows)
    value["pool_at"] = ack["checked"]
    value["pool"] = [_project(r,old) for r,old in zip(rows,value["issuer"])]
    return canonical(value)


def lineage(base,refs):
    ref,expected = refs
    return dict(base,bands_projection=base["projection_sha256"],projection_sha256=expected,
                pool_sha256=ref[1],pool_plan_sha256=ref[3],pool_receipt_sha256=ref[5])
