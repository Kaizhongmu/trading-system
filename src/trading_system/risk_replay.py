"""Replay the locked price-only calibration over continuous exchange days. Never a live provider."""
from __future__ import annotations

from . import calibration_archive as archive, late_replay, late_state, replay_candidate, risk_bands
from .core import canonical, check, decode, digest, instant
from .shadow_exchange import private_read, timestamp


def run(*,output,price_logs,verify=False,on_month=None,**inputs):
    check(price_logs is not None and type(verify) is bool,"BAND_LOGS")
    output = late_replay._outputs(output,price_logs,archive.sources(inputs))
    plan,market,read = archive.prepare(**inputs,method=risk_bands.METHOD,refs=risk_bands.REFS)
    pins = [v for k,v in sorted(plan["dependencies"].items())]
    return late_replay._walk(output,verify,on_month,price_logs,plan,market,read,inputs["pin"],pins,risk_bands)


def validated(state,report,plan,dates):
    archive.bind(plan,risk_bands.METHOD,risk_bands.REFS)
    check(digest(canonical(dates))==plan["dates"] and len(dates)==plan["count"]==2426
          and dates==sorted(set(dates)) and dates[0]==risk_bands.METHOD["first"]
          and dates[-1]==risk_bands.METHOD["end"],"BAND_SESSION")
    return late_state._validated(state,report,plan,dates,risk_bands,"HIST-20")


def restore(*,summary_pin,price_pin,dates,**inputs):
    root = inputs["output"]
    original = private_read(root/"summary.json",summary_pin)
    price = decode(private_read(inputs["price_logs"]/"summary.json",price_pin))
    check(price["history"]==summary_pin and price["replay_only"] is True
          and price["orders"] is False and late_state.no_credit(price),"BAND_PAIR_PIN")
    report = run(**inputs,verify=True)
    check(canonical(report)==original,"BAND_REPLAY")
    plan = replay_candidate.read_locked(inputs["protocol"],inputs["pin"])
    return validated(decode(private_read(root/"state.json",report["state"])),report,plan,dates)


def load(*,source,protocol,plan_pin,summary_pin,price_pin,dates,review,review_pin):
    plan = replay_candidate.read_locked(protocol,plan_pin)
    witness = decode(private_read(review,review_pin))
    report = decode(private_read(source/"summary.json",summary_pin))
    check(witness["audit"]=="HIST-20_FULL_REPLAY" and witness["passed"] is True
          and witness["eligible"] is witness["orders"] is False and late_state.no_credit(witness)
          and witness["plan"]==report["pin"]==plan_pin and witness["summary"]==summary_pin
          and witness["state"]==report["state"] and witness["head"]==report["head"]
          and witness["price"]==price_pin and witness["verified_prices"] is True
          and instant(plan["registered_at"])<=instant(witness["checked"])<=instant(timestamp()),"BAND_AUDIT")
    state = decode(private_read(source/"state.json",report["state"]))
    return late_state._unpack(validated(state,report,plan,dates))
