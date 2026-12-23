"""Shared S76 report boundary. Semantic checks supplement the external witness."""
from . import late_state
from .core import canonical, check, digest


def limits(record,policy):
    check(type(record) is dict and canonical({k:record.get(k) for k in policy})==canonical(policy),
          "HISTORY_FLAGS")


def terminal(state,policy,rows,lag,keys,window):
    """Bind pending feedback to the individual closing receipts and validate ACI shape."""
    limits(state,policy)
    check(state.get("requires_verified_history") is True and len(rows)>lag>0
          and state.get("as_of")==rows[-1]["day"] and state.get("through",state.get("cap"))==rows[-lag-1]["day"]
          and type(state.get("queue")) is dict and sorted(state["queue"])==[r["day"] for r in rows[-lag:]],
          "HISTORY_TIME")
    for r in rows[-lag:]:
        check(digest(canonical(state["queue"][r["day"]]))==r["feedback"],"HISTORY_WAITING")
    raw = state.get("streams")
    check(type(raw) is dict and set(raw)==set(keys) and keys and
          all(expected and type(raw[k]) is dict and set(raw[k])==set(expected) for k,expected in keys.items()),
          "HISTORY_BANKS")
    banks = late_state._decode(raw)
    for group in banks.values():
        for bank in group.values():
            check(set(bank)=={"rates","clipped","errors"} and len(bank["errors"])==window,
                  "HISTORY_ERRORS")
    return banks
