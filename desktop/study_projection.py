"""Verify three research receipts before adding anonymized per-session comparisons."""
from math import isclose, isfinite
import re

from trading_system import daily_tuning, daily_tuning_reports, intraday_tuning as tune
from trading_system import early_archive, replay_candidate, transfer_study
from trading_system.core import canonical, check, decode, digest, instant
from trading_system.shadow_exchange import private_dir, private_read, timestamp


def _daily_proof(plan,run,ack):
    # Each day contributes issue and close. Bindings, state and summary are singletons.
    check(ack.get("verified") is True and ack.get("plan")==run["pin"] and ack.get("day_credit")==0
          and ack.get("scope")==plan["scope"] and ack.get("prefix")==plan["time"]
          and ack.get("outputs")==2*run["days"]+len(run["months"])+3
          and type(ack.get("inputs")) is int and ack["inputs"]>=2*run["days"]
          and ack.get("head")==run["head"] and run["days"]==len(plan["dates"])
          and ack.get("gate")=="only dated files in scope, no mixed outcome or dates",
          "STUDY_PREFIX")


def _packet(ref,schema):
    root,pin,frozen,plan_pin,record,record_pin = ref
    private_dir(root)
    plan = replay_candidate.read_locked(frozen,plan_pin)
    run = decode(private_read(root/"summary.json",pin))
    ack = decode(private_read(record,record_pin))
    check(run["schema"]==schema and run["pin" if schema=="HIST-17" else "plan"]==plan_pin
          and run["production_changed"] is run["orders"] is run["eligible"] is run["independent"] is False
          and run["day_credit"]==0 and ack["eligible"] is False and ack["summary"]==pin
          and instant(plan["registered_at"])<=instant(ack["checked"])<=instant(timestamp()),
          "STUDY_RUN")
    if schema=="HIST-16":
        check(ack["plan"]==plan_pin and ack["state"]==run["state"] and ack["day_credit"]==0,
              "STUDY_STATE")
    if schema=="HIST-17":
        _daily_proof(plan,run,ack)
        check(canonical(plan["terms"])==canonical(daily_tuning.DAILY_METHOD),"STUDY_DAILY")
        pages,_ = daily_tuning_reports._load(root,pin)
        rows = [r for m in sorted(pages) for r in pages[m]["rows"]]
        check(plan["dates"]==[r["day"] for r in rows] and rows[-1]["through"]==ack["through"],
              "STUDY_WINDOW")
    else:
        check(canonical(tune.TUNE_POLICY)==canonical(plan["policy"]),"STUDY_METHOD")
        earlier = schema=="HIST-16"
        dates = transfer_study.dates() if earlier else early_archive.dates()
        split = 253 if earlier else 250
        rows = _prices(root,run,dates,split)
        check(ack["through"]==dates[-3],"STUDY_CUTOFF")
        if earlier:
            check(ack["months"]==24 and ack["checked_raw"] is ack["checked_rebuild"] is True
                  and ack["orders"] is False,"STUDY_RESTORE")
        else:
            check(ack["live_days"]==0 and ack["as_of"]==dates[-1] and ack["remaining"]==run["queued"]
                  and ack["params"]==digest(canonical(plan["policy"])) and ack["model"]==rows[-1]["version"],
                  "STUDY_PARAMETERS")
    return plan,ack["checked"],rows


def _prices(root,run,days,split):
    check(sorted(run["months"])==sorted({d[:7] for d in days}) and run["sequence"]==len(days)
          and run["promotions"]==0,"STUDY_MONTHS")
    rows = []
    for m,pin in sorted(run["months"].items()):
        v = decode(private_read(root/(m+".month.json"),pin))
        group = v["rows"]
        check(v["month"]==m and [r["day"] for r in group]==[d for d in days if d[:7]==m]
              and v["head"]==group[-1]["receipt"] and canonical(v["summary"])==
              canonical(tune.comparison(group,test=False)),"STUDY_ORDER")
        for r in group:
            n = len(rows)
            check(r["eligible"] is False and r["day_credit"]==0 and
                  r["cutoff"]==(days[n-2] if n>=2 else None) and
                  r["receipt"]==digest(canonical({k:v for k,v in r.items() if k!="receipt"})),
                  "STUDY_CLOSE")
            rows.append(r)
    check(run["head"]==rows[-1]["receipt"] and
          all(run[k]==sum(r[field] for r in rows) for k,field in
              (("issued","issued"),("missed","missing"),("applied","applied"))) and
          run["queued"]==sum(r["pending"]-r["applied"] for r in rows) and
          canonical(run["development"])==canonical(tune.comparison(rows[:split])) and
          canonical(run["stress"])==canonical(tune.comparison(rows[split:])),"STUDY_TOTAL")
    return rows


def _projection(r,mode,old=None):
    """Every display field is derived from one already verified day."""
    company = mode=="issuer"
    check(mode in ("early","cross","issuer") and (old is None)==(mode=="cross"),"STUDY_TRACK")
    key = "base" if company else "current"
    b,j = r["bands"][key],r["bands"]["joint"]
    s = r["side"]
    a,q = s[key],s["joint"]
    n = r["n"]
    def count(v):
        return type(v) is int and v>=0
    def num(v):
        return type(v) in (float,int) and isfinite(v)
    check(count(n) and b["n"]==j["n"] and all(all(count(g[h]) for h in ("n","h80","h90"))
          and g["h80"]<=g["h90"]<=g["n"]<=n for g in (b,j)),"STUDY_BANDS")
    check((a["hits"],a["votes"])==(q["hits"],q["votes"]) and
          count(a["hits"]) and count(a["votes"]) and a["hits"]<=a["votes"]<=n,
          "STUDY_DIRECTION")
    def avg(name):
        v = s[name]["log_sum"]
        check(num(v) and (n or v==0),"STUDY_LOG")
        return v/n if n else None
    def absolute(name):
        v = s[name]["abs_sum"]
        check(num(v) and v>=0 and (n or v==0),"STUDY_ABS")
        return v
    model = r["version"]
    check((model is None and not n) or type(model) is str and re.fullmatch("[a-f0-9]{64}",model),
          "STUDY_VERSION")
    version = model[:12] if model else None
    item = dict(day=r["day"],n=n,base_log=avg(key),scale_log=avg("scale"),joint_log=avg("joint"),
                match_log=avg("matched"),joint_abs=absolute("joint"),base80=b["h80"],base90=b["h90"],
                joint80=j["h80"],joint90=j["h90"],band_n=b["n"])
    if mode=="early":
        base = old["risk"]
        check(item["day"]==old["day"] and n==base["n"] and b["n"]==base["band_n"] and
              (b["h80"],b["h90"])==(base["norm80"],base["norm90"]) and
              r["issued"]==base["issued"]==n+r["missing"] and version==old["model"] and
              a["hits"]==old["hits"] and a["votes"]==old["votes"] and
              isclose(absolute(key),old["abs_sum"],rel_tol=1e-12,abs_tol=1e-8)
              and (not n or abs(item["base_log"]-old["log_score"])<=1e-9),"STUDY_EARLY_REFERENCE")
        return item
    item.update(abs_sum=absolute(key),zero_abs=absolute("zero"),zero_log=avg("zero"),
                votes=a["votes"],hits=a["hits"],version=version,through=r["through" if company else "cutoff"])
    if company:
        native = r["bands"]["native"]
        check(r["day"]==old["day"] and n==old["scored"] and old["phase"] in ("warmup","development")
              and version==old["version"] and a["hits"]==old["hits"] and a["votes"]==old["votes"]
              and (native["h80"],native["h90"])==(old["p80"] or 0,old["p90"] or 0)
              and (not n or (r["through"]==old["through"] and
              abs(item["abs_sum"]/n-old["mae"])<1e-8 and abs(item["zero_abs"]/n-old["zero_mae"])<1e-8)),
              "STUDY_ISSUER_REFERENCE")
        item.update(trained=r["trained"],slope=r["params"]["slope"] if n else None,
                    beta_log=avg("beta"),beta_match_log=avg("matched_beta"),
                    native80=native["h80"],native90=native["h90"],native_n=native["n"])
    else:
        check(type(r["refit"]) is bool and r["issued"]==n+r["missing"] and count(r["missing"])
              and r["reason"] in (None,"SOURCE_TRUNCATED","HALT_OR_UNKNOWN","SHORT_SESSION_EXCLUDED",
                                  "NO_ARCHIVE") and (r["reason"] not in ("SHORT_SESSION_EXCLUDED",
                                  "NO_ARCHIVE") or r["issued"]==0),"STUDY_PRICE_REFERENCE")
        item.update(refit=r["refit"],issued=r["issued"],gap=r["reason"])
    return item


def overlay(page,manifest,same,cross,issuer):
    from .replay_projection import _snapshot
    value = _snapshot(page,manifest["projection_sha256"],has_risk=True)
    check(manifest["schema"]==value["schema"] and manifest["day_credit"]==0 and
          not {"tuning","tuned_at","transfer","transfer_at","issuer","issuer_at"}.intersection(value)
          and len(value["early"])==502 and "schedule" in value,"STUDY_DUPLICATE")
    old,tuned_at,rows = _packet(same,"HIST-15")
    check(old["base_run"]==manifest["early_sha256"] and old["base_plan"]==manifest["early_plan_sha256"],
          "STUDY_PARENT")
    prior,transfer_at,other = _packet(cross,"HIST-16")
    transfer_study.scope(prior,old)
    check(prior["predecessor_plan"]==same[3] and other[-1]["day"]<rows[0]["day"],"STUDY_TRANSFER")
    _,issuer_at,later = _packet(issuer,"HIST-17")
    check(len(later)<len(value["daily"]) and rows[-1]["day"]<later[0]["day"],"STUDY_LENGTH")
    value.update(tuned_at=tuned_at,transfer_at=transfer_at,issuer_at=issuer_at,
                 tuning=[_projection(v,"early",d) for v,d in zip(rows,value["early"])],
                 transfer=[_projection(v,"cross") for v in other],
                 issuer=[_projection(v,"issuer",d) for v,d in zip(later,value["daily"])])
    return canonical(value)


def lineage(base,refs):
    current,prior,daily,expected = refs
    keys = ("tuning","transfer","issuer")
    outputs = dict(base,projection_sha256=expected,historical_projection=base["projection_sha256"])
    for name,ref in zip(keys,(current,prior,daily)):
        for label,i in (("",1),("_plan",3),("_receipt",5)):
            outputs[name+label+"_sha256"] = ref[i]
    return outputs
