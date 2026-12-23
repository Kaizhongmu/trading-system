"""HIST-19. Previously sealed historical regular sessions. Read only the registered market files."""
from __future__ import annotations

from datetime import date, timedelta
import re

from . import depth_archive, early_archive, flow_signal, intraday_tuning, live_policy
from . import replay_candidate, replay_clock, run_policy, sessions
from .core import ET, canonical, check, decode, digest, instant
from .shadow_exchange import private_dir, private_read, timestamp


CLOSED = """
2017-01-02 2017-01-16 2017-02-20 2017-04-14 2017-05-29 2017-07-04 2017-09-04 2017-11-23 2017-12-25
2018-01-01 2018-01-15 2018-02-19 2018-03-30 2018-05-28 2018-07-04 2018-09-03 2018-11-22 2018-12-05 2018-12-25
2019-01-01 2019-01-21 2019-02-18 2019-04-19 2019-05-27 2019-07-04 2019-09-02 2019-11-28 2019-12-25
""".split()
SHORT = "2017-07-03 2017-11-24 2018-07-03 2018-11-23 2018-12-24 2019-07-03 2019-11-29 2019-12-24".split()
REFS = ["https://ir.theice.com/press/news-details/2016/NYSE-Group-announces-2018-and-2019-holiday-and-early-closings-calendar/default.aspx",
        "https://ir.theice.com/press/news-details/2018/New-York-Stock-Exchange-to-Honor-President-George-H-W-Bush/default.aspx"]
DATA = ("signed_volume", "trading_volume", "midpoint_volume", "n_trades")
SUPPLEMENT = ("72 end records not 24. Zero net with some signed trades retained as false, count ties. "
              "All unsigned or no execution window unavailable. Null sign only when n_trades=0 and gross=0.")


def dates():
    first = date(2017, 1, 1)
    return [d.isoformat() for k in range((date(2020, 1, 1)-first).days)
            if (d := first+timedelta(days=k)).weekday() < 5 and d.isoformat() not in CLOSED]


def calendar(plan):
    days = dates()
    at = plan["registered_at"]
    check(len(days)==754 and plan["calendar"]==dict(all=days,closed=CLOSED,short=SHORT)
          and plan["dates"]==digest(canonical(days)) and plan["clock_refs"]==REFS
          and plan["download_only"]==[d for d in days if d not in SHORT]
          and plan["manifest_gaps"]==[], "FLOW_DATES")
    edges = ["2016-12-30",*days,"2020-01-02"]
    result = []
    for n,d in enumerate(days):
        half = d in SHORT
        result.append(dict(session_date=d, previous_session=edges[n], next_session=edges[n+2],
            session_type="early_close" if half else "regular", exchange="NYSE", time_zone=ET.key,
            open_at=replay_clock.et(d,"09:30"),close_at=replay_clock.et(d,"13:00" if half else "16:00"),
            calendar_version="nyse-2017-19.1",available_at=at,
            calendar_source_ref="milestones/M6/flow-study.md#nyse"))
    check(sessions.trading_days(result,at)==tuple(days)
          and instant(result[-1]["close_at"])<instant(at)<=instant(timestamp()),"FLOW_CLOCK")
    return result


def validate(plan, method):
    config = run_policy.overlay()
    check(plan["schema"]=="HIST-19" and canonical(plan["method"])==canonical(method)
          and plan["rule"]==live_policy.live_settings()["R02"]
          and plan["settings"]=={k:config[k] for k in ("S22","T09","T14")}
          and plan["base"]==depth_archive.POLICY and plan["basis"]==intraday_tuning.TUNE_POLICY
          and plan["sources"]==early_archive.SOURCE
          and all(type(plan[k]) is int and plan[k]==0 for k in ("approved_articles","day_credit"))
          and all(plan[k] is False for k in ("production","eligible","independent","has_read_prices","orders"))
          and re.fullmatch("[a-f0-9]{40}",plan["source_sha"])
          and re.fullmatch("[a-f0-9]{40}",plan["commit"]), "FLOW_PLAN")
    return calendar(plan)


def _decode(blob,record,session):
    from pyarrow import BufferReader
    import pyarrow.parquet as pq

    file = pq.ParquetFile(BufferReader(blob))
    check(file.metadata.num_rows==int(record["rows"])==4680,"FLOW_ROWS")
    tape = file.read(columns=list(depth_archive._COLUMNS+DATA),use_threads=False)
    quote = depth_archive._extract(tape,record,session)
    if all(k in tape.column_names for k in DATA):
        raw = tape.select(list(DATA)).slice(0,min(len(quote["mid"]),flow_signal.SLOTS[-1])).to_pylist()
    else:
        raw = []
    flags,diagnostics = flow_signal.signal(raw,quote["mid"])
    return dict(quote,flow=flags,diagnostics=diagnostics)


def prepare(*,protocol,pin,index,index_pin,original,original_index,earlier,supplement,supplement_pin,method):
    plan = replay_candidate.read_locked(protocol,pin)
    market = validate(plan,method)
    note = decode(private_read(supplement,supplement_pin))
    check(note["rule"]==SUPPLEMENT and note["plan"]==pin and note["no_reads"] is True
          and instant(plan["registered_at"])<=instant(note["registered"])<=instant(timestamp()),
          "FLOW_SUPPLEMENT")
    check(private_dir(original)!=private_dir(earlier),"FLOW_ROOT")
    # The pre-download clarification is binding for every file, including the first one.
    stricter = dict(plan,registered_at=note["registered"])
    _,_,load = early_archive._readers(stricter,market,original,original_index,earlier,index,index_pin,
                                      SHORT,746,decoder=_decode)

    def read(i):
        check(type(i) is int and 0<=i<len(market),"FLOW_CURSOR")
        return load(market[i]["session_date"])

    return plan,market,read
