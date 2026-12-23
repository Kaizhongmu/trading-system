"""HIST-19. Isolated replay, constrained to sequential historical research."""
from __future__ import annotations

from . import flow_archive, flow_factor, late_replay, late_state, replay_candidate
from .core import canonical, check, decode, instant
from .shadow_exchange import private_read, timestamp


def run(*,output,verify=False,on_month=None,price_logs=None,**inputs):
    check(price_logs is not None and type(verify) is bool,"FLOW_LOGS")
    paths = [inputs[k] for k in ("protocol","index","original","original_index","earlier","supplement")]
    output = late_replay._outputs(output,price_logs,paths)
    plan,market,read = flow_archive.prepare(method=flow_factor.METHOD,**inputs)
    sources = [inputs["index_pin"],inputs["supplement_pin"]]
    return late_replay._walk(output,verify,on_month,price_logs,plan,market,read,inputs["pin"],sources,
                             flow_factor,flow_factor.Window(plan["rule"]))


def validated(state,report,plan):
    market = flow_archive.validate(plan,flow_factor.METHOD)
    late_state._validated(state,report,plan,[r["session_date"] for r in market],flow_factor,"HIST-19")
    calendar = [r["session_date"] for r in market if r["session_type"]=="regular"]
    past = state["flow_history"]
    keys = {str(k) for k in flow_factor.SLOTS}
    check([r["day"] for r in past]==calendar[-21:] and
          all(r["flags"].keys()<=keys and all(type(v) is bool for v in r["flags"].values()) for r in past),
          "FLOW_TERMINAL")
    return state


def restore(*,summary_pin,**inputs):
    root = inputs["output"]
    check(inputs.get("price_logs") is not None,"FLOW_LOGS")
    original = decode(private_read(root/"summary.json",summary_pin))
    report = run(**inputs,verify=True)
    check(canonical(report)==canonical(original),"FLOW_REPLAY")
    plan = replay_candidate.read_locked(inputs["protocol"],inputs["pin"])
    return validated(decode(private_read(root/"state.json",report["state"])),report,plan)


def load(source,*,protocol,plan_pin,summary_pin,review,review_pin):
    """Load into research memory. Never resume on a disconnected calendar."""
    plan = replay_candidate.read_locked(protocol,plan_pin)
    witness = decode(private_read(review,review_pin))
    report = decode(private_read(source/"summary.json",summary_pin))
    check(witness["audit"]=="HIST-19_FULL_REPLAY" and witness["passed"] is True
          and witness["eligible"] is witness["orders"] is False and late_state.no_credit(witness)
          and witness["verified_prices"] is True
          and witness["plan"]==report["pin"]==plan_pin and witness["summary"]==summary_pin
          and witness["state"]==report["state"] and witness["head"]==report["head"]
          and instant(plan["registered_at"])<=instant(witness["checked"])<=instant(timestamp()),"FLOW_AUDIT")
    return late_state._unpack(validated(decode(private_read(source/"state.json",report["state"])),report,plan))
