"""Pinned calendar and close receipts for the shared, score-free research prefix."""
from datetime import date, timedelta
import re

from . import replay_candidate, replay_clock, replay_session
from .core import canonical, check, decode, digest
from .shadow_exchange import private_dir, private_read


def _days(plan):
    dates = plan["dates"]
    check(plan["terms"]["schema"]=="HIST-17" and len(dates)==414
          and dates==sorted(set(dates)) and dates[0]=="2025-01-02" and dates[-1]=="2026-08-27"
          and all(date.fromisoformat(d).isoformat()==d for d in dates)
          and all(re.fullmatch("[0-9a-f]{64}",plan[k]) for k in ("source","scope","time")),
          "PREFIX_DATES")
    return dates


def prepare(*,protocol,pin,records,calendar_available_at,output,verify=False):
    """Offline export. Hash approved close bytes only. Never open the mixed outcome report."""
    p = replay_candidate.read_locked(protocol,pin)
    days = _days(p)
    records,output = private_dir(records),private_dir(output)
    check(output!=records and records not in output.parents and output not in records.parents
          and output not in protocol.parents,"PREFIX_DESTINATION")
    grid = replay_clock.schedule(days[0],days[-1],as_of=p["registered_at"],
        calendar_available_at=calendar_available_at,
        cycle_anchor=(date.fromisoformat(days[0])-timedelta(days=1)).isoformat())
    check([v["session"]["session_date"] for v in grid]==days and digest(canonical(grid))==p["time"],
          "PREFIX_GRID")
    index = {d:digest(private_read(records/(d+".close.json"))) for d in days}
    check(digest(canonical(index))==p["scope"],"PREFIX_SCOPE")
    save,finish = replay_session._pinned(output,verify)
    save("calendar.prefix.json",dict(sessions=grid))
    save("anchors.prefix.json",index)
    finish()


def read(folder,p):
    """Require both files and the two hashes that were fixed before tuning."""
    days = _days(p)
    root = private_dir(folder)
    check({f.name for f in root.iterdir()}=={"anchors.prefix.json","calendar.prefix.json"},"PREFIX_FILES")
    index = decode(private_read(root/"anchors.prefix.json",p["scope"]))
    check(list(index)==days and all(re.fullmatch("[0-9a-f]{64}",v) for v in index.values()),
          "PREFIX_SCOPE")
    block = decode(private_read(root/"calendar.prefix.json"))
    grid = block["sessions"]
    check(set(block)=={"sessions"} and digest(canonical(grid))==p["time"]
          and [r["session"]["session_date"] for r in grid]==days,"PREFIX_GRID")
    return index,grid


def news(prefix,plan,sessions):
    """HIST-07 and HIST-17 share the exact original parent and development boundary."""
    folder,protocol,pin = prefix
    p = replay_candidate.read_locked(protocol,pin)
    check(p["source"]==plan["news_link"] and _days(p)==plan["dates"],"PREFIX_NEWS")
    index,grid = read(folder,p)
    check(canonical([x["session"] for x in grid])==canonical(sessions),"PREFIX_CALENDAR")
    return dict(days=[dict(day=d,pin=h) for d,h in index.items()])
