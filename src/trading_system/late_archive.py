"""A sealed five-year exchange clock. Market archives only, no signal from the file index."""
from __future__ import annotations

from datetime import date,timedelta
from functools import lru_cache
import re

from . import depth_archive, early_archive, intraday_tuning, live_policy, replay_candidate
from . import replay_clock, run_policy, sessions, transfer_study
from .core import ET, canonical, check, decode, digest, instant
from .shadow_exchange import private_dir, private_read, timestamp


CLOSED = ("2022-01-17 2022-02-21 2022-04-15 2022-05-30 2022-06-20 2022-07-04 "
          "2022-09-05 2022-11-24 2022-12-26").split()
SHORT = ["2022-11-25"]


def dates():
    start = date(2022,1,1)
    return [d.isoformat() for k in range(365) if (d:=start+timedelta(days=k)).weekday()<5
            and d.isoformat() not in CLOSED]


def middle(plan):
    days = dates()
    check(plan["calendar"]==dict(all=days,closed=CLOSED,short=SHORT) and len(days)==251
          and plan["clock_refs"]==[early_archive.REFS[1]],"LATE_CALENDAR")
    edges = ["2021-12-31",*days,"2023-01-03"]
    result = []
    for n,d in enumerate(days):
        half = d in SHORT
        result.append(dict(session_date=d, previous_session=edges[n], next_session=edges[n+2],
            session_type="early_close" if half else "regular", exchange="NYSE", time_zone=ET.key,
            open_at=replay_clock.et(d,"09:30"),close_at=replay_clock.et(d,"13:00" if half else "16:00"),
            calendar_version="nyse-2022.1",available_at=plan["registered_at"],
            calendar_source_ref="milestones/M6/late-session.md#nyse"))
    check(sessions.trading_days(result,plan["registered_at"])==tuple(days)
          and instant(result[-1]["close_at"])<instant(plan["registered_at"])<=instant(timestamp()),"LATE_CLOCK")
    return result


def combine(first,bridge,last):
    rows = first+bridge+last
    expected = transfer_study.dates()+dates()+early_archive.dates()
    check(len(rows)==len(expected)==1258 and [s["session_date"] for s in rows]==expected
          and all(a["next_session"]==b["session_date"] and b["previous_session"]==a["session_date"]
                  and instant(a["close_at"])<instant(b["open_at"]) for a,b in zip(rows,rows[1:])),
          "LATE_ADJACENCY")
    return rows


def policy_matches(plan,method):
    """Ordinary dict equality accepts 0 as False, including inside nested policy blocks."""
    config = run_policy.overlay()
    expected = dict(method=method,basis=intraday_tuning.TUNE_POLICY,base=depth_archive.POLICY,
                    rule=live_policy.live_settings()["R02"],orders=False,production=False,
                    independent=False,eligible=False,day_credit=0,approved_articles=0,
                    settings={k:config[k] for k in ("S22","T09","T14")})
    return canonical({k:plan.get(k) for k in expected})==canonical(expected)


def validate(plan,method,prior,later):
    check(plan["schema"]=="HIST-18" and policy_matches(plan,method)
          and plan["dates"]==digest(canonical(transfer_study.dates()+dates()+early_archive.dates()))
          and [plan[k] for k in ("prior_days","extra","continuation")]==[505,251,502]
          and plan["has_read_2022_prices"] is False
          and re.fullmatch("[a-f0-9]{40}",plan["source_sha"]),"LATE_REGISTRATION")
    check(plan["sources"]==early_archive.SOURCE,"LATE_SOURCE")
    for old in (prior,later):
        check(instant(old["registered_at"])<=instant(plan["registered_at"]) and
              all(canonical(old[k])==canonical(plan[k])
                  for k in ("docs","rule","settings","commit","sources","predecessor_raw")),
              "LATE_PREDECESSOR")


def verify_inventory(folder,pins,calendar,planned):
    """A zero exit from a downloader (or a counts-only report) never proves an acquisition."""
    days = {s["session_date"] for s in calendar if s["session_type"]=="regular"}
    check(planned==sorted(days-{"2022-06-15","2022-07-08"}) and len(planned)==248,"LATE_INVENTORY")
    names = {d+".parquet"+suffix for d in planned for suffix in ("",".json")}
    check(set(pins)==names=={p.name for p in private_dir(folder).iterdir()} and
          all(isinstance(v,str) and re.fullmatch("[a-f0-9]{64}",v) for v in pins.values()),
          "LATE_ARCHIVES")


def prepare(*,protocol,pin,first,last,bridge,index,index_pin,method):
    plan = replay_candidate.read_locked(protocol,pin)
    check(plan["previous_plans"]==[first["pin"],first["predecessor_pin"],last["pin"]],"LATE_PARENT")
    p = replay_candidate.read_locked(first["protocol"],first["pin"])
    q = replay_candidate.read_locked(last["protocol"],last["pin"])
    validate(plan,method,p,q)
    clocks = combine(transfer_study.calendar(p),middle(plan),early_archive.calendar(q))
    dirs = [private_dir(d).resolve() for d in (first["earlier"],bridge,last["earlier"])]
    check(len(set(dirs))==3,"LATE_DIRECTORY")

    @lru_cache(maxsize=3)
    def reader(group):
        if group==0:
            origin,scope,read = transfer_study.prepare(**first)
            check(origin==p and scope==clocks[:505],"LATE_BEGIN")
        elif group==1:
            verify_inventory(bridge,decode(private_read(index,index_pin)),clocks[505:756],plan["download_only"])
            _,_,read = early_archive._readers(plan,clocks[505:756],first["original"],
                first["original_index"],bridge,index,index_pin,SHORT,248)
        else:
            origin,scope,read = early_archive.prepare(**last)
            check(origin==q and scope==clocks[756:],"LATE_END")
        return read

    def get(n):
        check(type(n) is int and 0<=n<len(clocks),"LATE_CURSOR")
        return reader(0 if n<505 else 1 if n<756 else 2)(clocks[n]["session_date"])

    return plan,clocks,get
