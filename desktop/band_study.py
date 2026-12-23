"""Read the verified calibration chronologically. No raw tape is opened by the app."""
from collections import deque

from trading_system import late_reports, late_state, replay_candidate, risk_bands, risk_replay, risk_reports
from trading_system.core import canonical, check, decode
from trading_system.shadow_exchange import private_read

from . import paired_projection as evidence, paired_studies
from .replay_projection import _snapshot


def _parent(page,manifest):
    value = _snapshot(page,manifest["projection_sha256"],has_risk=True)
    check(manifest["schema"]==value["schema"] and late_state.no_credit(value) and late_state.no_credit(manifest)
          and {"flow","late","flow_at","late_at"} <= value.keys()
          and not {"bands","bands_at"}.intersection(value), "BAND_PARENT")
    return value


def _step(i,row,issue,feedback,graded,days,short,history,pending,last):
    day = row["day"]
    check(day==days[i] and row["regular"] is (day not in short) and row["slope"] is None
          and (row["market_gap"]=="SHORT_SESSION_EXCLUDED") == (day in short), "BAND_DISPLAY_DAY")
    if i>=2:
        pending_day=days[i-2]
        history.append(dict(day=pending_day,pair=pending.pop(pending_day)))
    model = risk_bands.fit(history)
    evidence._eq(issue["model"],model,"BAND_DISPLAY_FIT")
    refit = model["active"] and (not last or last["version"]!=model["version"])
    change = bool(refit and last and last["active"] and last["multipliers"]!=model["multipliers"])
    expected = risk_bands.reason(dict(session_type="regular" if row["regular"] else "early_close"),
                     dict(complete=row["market_gap"] is None,reason=row["market_gap"]),issue["version"],model)
    evidence._eq([row[k] for k in ("version","train_days","refit","change","multipliers","exposure","reason")],
                 [model["version"],model["n"],refit,change,model["multipliers"],model["exposure"],expected],
                 "BAND_DISPLAY_CHANGE")
    pending[day] = feedback["pair"]
    item = paired_studies._project(row,issue,graded)
    item.update(multipliers=row["multipliers"],groups=row["groups"])
    return model,item


def _records(ref,prices,manifest):
    source,summary,protocol,plan_pin,review,review_pin = ref
    price_root,price_pin = prices
    days,short = risk_reports._calendar()
    plan = replay_candidate.read_locked(protocol,plan_pin)
    deps = plan["dependencies"]
    check(all(deps[a]==manifest[b+"_plan_sha256"] for a,b in
          (("flow","flow"),("late","late"),("old","tuning"),("first","transfer"),("last","early"))),
          "BAND_PARENTS")
    stamp = decode(private_read(review,review_pin))["checked"]
    state = risk_replay.load(source=source,protocol=protocol,plan_pin=plan_pin,summary_pin=summary,
                             price_pin=price_pin,dates=days,review=review,review_pin=review_pin)
    run,packs = late_reports._verified(source,summary,days,risk_bands,"HIST-20",risk_reports._GAPS)
    links = [r["receipt"] for m in sorted(packs) for r in packs[m]["rows"]]
    rows = evidence.verified_days(source=source,price_root=price_root,report_pin=summary,price_pin=price_pin,
                                  market=days,schema="HIST-20")
    history = deque(maxlen=risk_bands.METHOD["lookback"])
    pending,items,last = {},[],None
    for i,(row,issue,outcome,graded) in enumerate(rows):
        check(links[i]==row["receipt"], "BAND_DAY_REF")
        last,item = _step(i,row,issue,outcome["feedback"],graded,days,short,history,pending,last)
        items.append(item)
    check(len(items)==len(days)==len(links) and run["head"]==links[-1],"BAND_DAY_COUNT")
    evidence._eq([last,list(history),pending],[state["fitted"],state["history"],
                 {d:v["pair"] for d,v in state["queue"].items()}],"BAND_END")
    return stamp,items


def overlay(page,manifest,ref,prices):
    value = _parent(page,manifest)
    value["bands_at"],value["bands"] = _records(ref,prices,manifest)
    return canonical(value)


def lineage(base,refs):
    ref,prices,expected = refs
    return dict(base,paired_projection=base["projection_sha256"],projection_sha256=expected,
                bands_sha256=ref[1],bands_plan_sha256=ref[3],bands_receipt_sha256=ref[5],
                bands_price_sha256=prices[1])
