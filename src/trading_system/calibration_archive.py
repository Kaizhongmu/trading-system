"""A continuous history with three disjoint, pinned readers. The caller supplies no calendar rows."""
from __future__ import annotations

from . import depth_archive, flow_archive, flow_factor, late_archive, late_factor
from . import replay_candidate, replay_prefix
from .core import canonical, check, digest, instant
from .shadow_exchange import timestamp


def sources(inputs):
    first,middle,end = (inputs[k] for k in ("first","middle","end"))
    paths = [inputs["protocol"],inputs["prefix"][0],inputs["prefix"][1],
             first["supplement"],middle["bridge"],middle["protocol"],middle["index"],
             middle["first"]["predecessor"]]
    for args in (first,middle["first"],middle["last"],end):
        paths.extend(args[k] for k in ("earlier","original","protocol","original_index"))
        paths.append(args["new_index"] if args is end else args["index"])
    return paths


def _pins(first,middle,end,prefix,raw):
    a,b = middle["first"],middle["last"]
    return dict(pre=raw,flow=first["pin"],flow_index=first["index_pin"],flow_note=first["supplement_pin"],
                late=middle["pin"],middle=middle["index_pin"],first=a["pin"],first_index=a["index_pin"],
                old=a["predecessor_pin"],last=b["pin"],last_index=b["index_pin"],
                prefix=prefix[2],end=end["pin"],end_index=end["new_pin"])


def bind(plan,method,refs):
    check(plan["schema"]=="HIST-20" and plan["clock"]=="America/New_York"
          and plan["refs"]==refs and late_archive.policy_matches(plan,method)
          and plan["holdout_access"] is False and instant(plan["registered_at"])<=instant(timestamp()),
          "RISK_SCOPE")


def aligned(parts,plan):
    # Each calendar vintage is verified by its own reader. Do not relabel the vintages.
    check([len(p) for p in parts]==[754,1258,414],"RISK_PARTS")
    market = [s for part in parts for s in part]
    days = [s["session_date"] for s in market]
    method = plan["method"]
    check(days==sorted(set(days)) and len(days)==plan["count"]==2426
          and digest(canonical(days))==plan["dates"] and days[0]==method["first"]
          and days[-1]==method["end"] and market[-1]["next_session"]==method["exclude_from"]
          and all(s["exchange"]=="NYSE" and s["time_zone"]==plan["clock"] for s in market)
          and all(a["next_session"]==b["session_date"] and b["previous_session"]==a["session_date"]
                  and instant(a["close_at"])<instant(b["open_at"]) for a,b in zip(market,market[1:])),
          "RISK_CLOCK")
    return market


def prepare(*,protocol,pin,first,middle,end,prefix,method,refs):
    plan = replay_candidate.read_locked(protocol,pin)
    bind(plan,method,refs)
    prior = replay_candidate.read_locked(prefix[1],prefix[2])
    required = _pins(first,middle,end,prefix,plan["dependencies"]["pre"])
    required.update(calendar=prior["time"])
    check(required==plan["dependencies"],"RISK_ORIGINS")
    _,grid = replay_prefix.read(prefix[0],prior)
    tail = [r["session"] for r in grid]
    last,read_end = depth_archive.prepare(sessions=tail,**end)
    replay_prefix.news(prefix,last,tail)
    start,opening,read_open = flow_archive.prepare(method=flow_factor.METHOD,**first)
    bridge,center,read_center = late_archive.prepare(method=late_factor.METHOD,**middle)
    for p in (start,bridge,last):
        check(p["predecessor_raw"]==required["pre"] and p["sources"]==plan["sources"]
              and p["commit"]==plan["commit"] and instant(p["registered_at"])<=instant(plan["registered_at"]),
              "RISK_SOURCE")
    market = aligned([opening,center,tail],plan)

    def read(n):
        check(type(n) is int and 0<=n<len(market),"RISK_CURSOR")
        if n<len(opening):
            # Only historical midpoint and price feature fields can reach the model.
            point = read_open(n)
            return {k:point[k] for k in ("mid","flags","reason","complete","source_pin")}
        if n<len(opening)+len(center):
            return read_center(n-len(opening))
        return read_end(market[n]["session_date"])

    return plan,market,read
