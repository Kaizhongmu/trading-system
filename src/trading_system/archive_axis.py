"""Read bar-start timestamps only. No numeric decoding, price comparison or training."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re

from . import split_sample as sample, trading_clock
from .core import ET, check, digest, instant
from .history_sample import _read_private
from .slots import slot_schedule

ROLES = ("equity","sector","market")


def axis(payload, interval, received):
    """Opaque suffix. Only the header and ASCII timestamp before the first comma are examined."""
    rows = payload.split(b"\n")
    check(interval in (1,5) and rows[0].removesuffix(b"\r")==b"timestamp,open,high,low,close,volume",
          "AXIS_HEADER")
    if not rows[-1]:
        rows.pop()
    times = []
    for row in rows[1:]:
        check(row.find(b",")==19, "AXIS_FIELD")
        value = row[:19].decode("ascii")
        check(sample._STAMP.fullmatch(value), "AXIS_WIDTH")
        stamp = datetime.fromisoformat(value).replace(tzinfo=ET)
        check(stamp.utcoffset()==stamp.replace(fold=1).utcoffset() and stamp.minute%interval==0
              and (not times or times[-1]<stamp) and
              stamp.astimezone(timezone.utc)+timedelta(minutes=interval)<=received, "AXIS_TIME")
        times.append(stamp)
    check(times, "AXIS_NO_DATA")
    return tuple(times)


def read_axes(root, ticker, pin, kind, *, locked_at, observed_at):
    check(type(ticker) is str and re.fullmatch("[A-Z]{1,5}", ticker), "AXIS_NAME")
    meta = sample._receipt(_read_private(root/(ticker+".json"),pin),ticker)
    check(meta["kind"]==kind and instant(locked_at)<=instant(meta["started_at"])
          and instant(meta["stored_at"])<=instant(observed_at), "AXIS_ID")
    parts = sample._contents(_read_private(root/(ticker+".zip"),meta["sha256"]),ticker)
    return {i:axis(parts[f"{ticker}_{i}min_sample.csv"],i,instant(meta["received_at"])) for i in (1,5)}

def _mask(starts, books):
    return [sum((1<<n) for n,role in enumerate(ROLES) if t not in books[role]) for t in starts]


def _day(row, books):
    day = row["session_date"]
    opening = instant(row["open_at"]).astimezone(ET)
    end = instant(row["close_at"]).astimezone(ET)
    masks = {}
    for period in (1,5):
        expected = (end-opening)//timedelta(minutes=period)
        starts = (opening+timedelta(minutes=period*i) for i in range(expected))
        masks[str(period)] = _mask(starts,{role:books[role][period] for role in ROLES})
    minutes = masks["1"]
    checks = []
    for slot in slot_schedule(row,slot_minutes=2,as_of=row["available_at"]):
        i = (instant(slot)-opening)//timedelta(minutes=1)
        check(2 <= i <= len(minutes)-6 and i%2==0, "AXIS_BOUNDARY")
        # Eligibility is a timestamp check for the previous pair of bars only.
        ready = not any(minutes[i-2:i])
        after = not any(minutes[i:i+6])
        checks.append(dict(slot=slot,input_times=ready,outcome_times=after))
    return dict(day=day,kind=row["session_type"],masks=masks,slots=checks,
                counts=dict(regular=len(minutes),all_three=minutes.count(0),
                            missing=[sum(bool(m & (1<<n)) for m in minutes) for n in range(3)],
                            five=masks["5"].count(0),expected=len(checks),
                            two=sum(x["input_times"] for x in checks),
                            six=sum(x["outcome_times"] for x in checks),
                            both=sum(x["input_times"] and x["outcome_times"] for x in checks)))


def coverage(clocks, observed_at):
    check(set(clocks)==set(ROLES) and all(set(c)=={1,5} and all(c.values()) for c in clocks.values()),
          "AXIS_ROLES")
    books = {role:{k:set(v) for k,v in source.items()} for role,source in clocks.items()}
    calendar_days = {t.date() for c in clocks.values() for v in c.values() for t in v}
    check(0 <= (max(calendar_days)-min(calendar_days)).days <= 21,"AXIS_SPAN")
    sessions = trading_clock.calendar_rows(min(calendar_days),max(calendar_days),available_at=observed_at)
    rows = [_day(r,books) for r in sessions if r["open_at"]]
    check(rows and all(instant(r["close_at"])<=instant(observed_at) for r in sessions if r["open_at"]),
          "AXIS_PENDING_DAY")
    regular = {k:sum(row["counts"][k] for row in rows)
               for k in ("regular","all_three","five","expected","two","six","both")}
    regular["complete_sessions"] = sum(r["counts"]["all_three"]==r["counts"]["regular"] for r in rows)
    regular["missing"] = [sum(row["counts"]["missing"][i] for row in rows) for i in range(3)]
    bounds = {k:{str(period):dict(first=v[0].isoformat(),last=v[-1].isoformat(),count=len(v))
                 for period,v in b.items()} for k,b in clocks.items()}
    return dict(rows=rows,counts=regular,bounds=bounds,
                closed_dates=[r["session_date"] for r in sessions if not r["open_at"]],
                price_fields_decoded=False,halts="UNKNOWN",minute_comparability="UNVERIFIED",
                eligible=False,orders=False,day_credit=0,training_inputs=0,prior_inputs=0)


def audit(*, protocol, pin, receipts, source, observed_at):
    """Audit a fresh private directory with no connection to the old out-of-sample path."""
    from . import replay_candidate
    from .shadow_exchange import timestamp
    plan = replay_candidate.read_locked(protocol,pin)
    check(plan["study"]=="HIST-13" and plan["orders"] is plan["eligible"] is False
          and plan["day_credit"]==0 and len(plan["links"])==len(receipts)==3
          and instant(plan["locked_at"])<=instant(observed_at)<=instant(timestamp()),"AXIS_PLAN")
    by_role = {}
    names = set()
    for role,entry,ref in zip(ROLES,plan["links"],receipts):
        name = entry["ticker"]
        kind = "stock" if role=="equity" else "etf"
        check(name not in names and entry["kind"]==kind and type(name) is str
              and re.fullmatch("[A-Z]{1,5}",name),"AXIS_DISTINCT")
        names.add(name)
        meta = sample._receipt(_read_private(source/(name+".json"),ref),name)
        check({k:v for k,v in meta.items() if k not in ("sha256","started_at","received_at","stored_at")}
              ==entry,"AXIS_CONTRACT")
        by_role[role] = read_axes(source,name,ref,kind,locked_at=plan["locked_at"],observed_at=observed_at)
    check({p.name for p in source.iterdir()}=={k+ext for k in names for ext in (".zip",".json")},"AXIS_FILES")
    return dict(plan=pin,receipts=receipts,as_of=observed_at,schema="HIST-13",**coverage(by_role,observed_at))
