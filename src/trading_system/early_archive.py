"""Earlier historical market stress window. No forecast path reads a later study."""
from __future__ import annotations

import csv
import re
from dataclasses import asdict
from datetime import date, timedelta

from . import depth_archive, live_policy, midquote_archive, replay_candidate, replay_clock
from . import run_policy, scheduled_risk, sessions, trading_clock
from .core import ET, canonical, check, decode, instant
from .shadow_exchange import private_dir, private_read, timestamp

# Historical NYSE releases and advance announcements only. See milestones/M6/early-market.md.
CLOSED = """
2023-01-02 2023-01-16 2023-02-20 2023-04-07 2023-05-29 2023-06-19 2023-07-04 2023-09-04 2023-11-23 2023-12-25
2024-01-01 2024-01-15 2024-02-19 2024-03-29 2024-05-27 2024-06-19 2024-07-04 2024-09-02 2024-11-28 2024-12-25
""".split()
SHORT = "2023-07-03 2023-11-24 2024-07-03 2024-11-29 2024-12-24".split()
EVENTS = """
2023-02-01 2023-03-22 2023-05-03 2023-06-14 2023-07-26 2023-09-20 2023-11-01 2023-12-13
2024-01-31 2024-03-20 2024-05-01 2024-06-12 2024-07-31 2024-09-18 2024-11-07 2024-12-18
""".split()
REFS = [
    "https://ir.theice.com/press/news-details/2022/NYSE-Group-Announces-2023-2024-and-2025-Holiday-and-Early-Closings-Calendar/default.aspx",
    "https://ir.theice.com/press/news-details/2021/NYSE-Group-Announces-2022-2023-and-2024-Holiday-and-Early-Closings-Calendar/default.aspx",
    "https://www.federalreserve.gov/newsevents/pressreleases/monetary20220624a.htm",
    "https://www.federalreserve.gov/newsevents/pressreleases/monetary20230623a.htm",
    "https://www.federalreserve.gov/newsevents/pressreleases/monetary20130313a.htm",
    "https://www.federalreserve.gov/mediacenter/files/FOMCpresconf20180613.pdf",
]
SOURCE = "https://huggingface.co/datasets/voigtstefan/sp500"
POLICY = dict(train_sessions=252, minimum=60, lag=2, shadow_min=10, basis="US-market-only-midpoint-5s",
              primary="2024 six scheduled slots log score vs original scale; fewer than ten days descriptive",
              risk=scheduled_risk.POLICY, preprice=depth_archive.POLICY,
              calibration="two independent normalized ACI streams and full price-only scaled and absolute controls",
              no_transfer=True, shrink="20 regular sessions, EMA HL10 Fourier then equal weight log variance",
              grading_year=2024, warmup_year=2023,
              news="historical schedule only; missing contemporaneous news no text or event directions",
              holdout="no dates outside 2023 and 2024")


def dates():
    start = date(2023, 1, 1)
    return [d.isoformat() for k in range((date(2025, 1, 1)-start).days)
            if (d:=start+timedelta(days=k)).weekday() < 5 and d.isoformat() not in CLOSED]


def calendar(plan):
    days = dates()
    check(plan["calendar"] == dict(all=days, closed=CLOSED, short=SHORT)
          and plan["clock_refs"] == REFS and plan["events"] == EVENTS
          and len(days) == 502 and days[250] == "2024-01-02"
          and set(EVENTS) <= set(days)-set(SHORT), "EARLY_DATES")
    result = []
    links = ["2022-12-30", *days, "2025-01-02"]
    for i, day in enumerate(days):
        early = day in SHORT
        result.append(dict(session_date=day, exchange="NYSE", time_zone=ET.key,
                           session_type="early_close" if early else "regular",
                           open_at=replay_clock.et(day, "09:30"),
                           close_at=replay_clock.et(day, "13:00" if early else "16:00"),
                           previous_session=links[i], next_session=links[i+2],
                           calendar_version="historical-nyse-2023-24.1", available_at=plan["registered_at"],
                           calendar_source_ref="milestones/M6/early-market.md#nyse"))
    check(sessions.trading_days(result, plan["registered_at"]) == tuple(days)
          and instant(result[-1]["close_at"]) < instant(plan["registered_at"]) <= instant(timestamp()),
          "EARLY_CLOCK")
    return result


def timeline(rows):
    """Same checkpoints and three-week cycle as replay_clock, within this isolated calendar."""
    days = [s["session_date"] for s in rows]
    check(days == dates(), "EARLY_ORDER")
    yield from _timeline(rows,days)


def _timeline(rows,days):
    """Called only after either period's full exchange calendar has been verified."""
    due = date.fromisoformat(days[0])-timedelta(days=1)
    for n, row in enumerate(rows):
        d = date.fromisoformat(days[n])
        if n:
            points = [asdict(x) for x in trading_clock._plan(
                date.fromisoformat(days[n-1]), d, row["open_at"])]
        else:
            points = [dict(target_session=days[n], version="prehistory_gap",
                           cutoff_at=replay_clock.et(due.isoformat(), "23:59"), open_at=row["open_at"])]
        cycles = []
        while due < d:
            cycles.append(replay_clock.et(due.isoformat(), "23:59"))
            due += timedelta(days=21)
        yield dict(session=row, checkpoints=points, agent12=cycles,
                   prior_days=days[max(0,n-3):n], complete_window=n>=3, day_credit=0)


def _scope(plan):
    params = run_policy.overlay()
    check(plan["schema"] == "HIST-12" and canonical(plan["policy"]) == canonical(POLICY)
          and plan["point_in_time"] is plan["independent_test"] is plan["orders"] is plan["eligible"] is False
          and plan["day_credit"] == 0 and plan["sources"] == SOURCE
          and re.fullmatch("[a-f0-9]{40}", plan["commit"])
          and plan["settings"] == {k:params[k] for k in ("S22","T09","T14")}
          and plan["rule"] == live_policy.live_settings()["R02"], "EARLY_SCOPE")
    p = plan["settings"]
    check((p["T14"]["aci_gamma"], p["S22"]["window_sessions"], p["T09"]["iv_off_width"]) == (.005,120,1.1),
          "EARLY_CALIBRATION")


def _manifest(plan, rows, blob, pins, *, short=SHORT, expected=495):
    allowed = {s["session_date"] for s in rows}
    listing = [r for r in csv.DictReader(blob.decode().splitlines()) if r["date"] in allowed]
    files = {r["date"]:r for r in listing}
    required = sorted(files.keys()-set(short))
    names = {d+".parquet" for d in required}
    check(len(files) == len(listing) and sorted(allowed-files.keys()) == plan["manifest_gaps"]
          and len(required) == expected and required == plan["download_only"]
          and set(pins) == names | {v+".json" for v in names}, "EARLY_MANIFEST")
    for d in required:
        r = files[d]
        check(r["path"] == f"year={d[:4]}/date={d}/part-0.parquet" and r["rows"] == "4680"
              and pins[d+".parquet"] == r["sha256"] and r["truncated"] in ("true","false")
              and (r["truncated"] == "true") == bool(r["data_end"]), "EARLY_IDENTITY")
    return files


def prepare(*, protocol, pin, original, original_index, earlier, index, index_pin):
    """Read two metadata documents only from the later root. Prices stay in the early root."""
    plan = replay_candidate.read_locked(protocol, pin)
    _scope(plan)
    rows = calendar(plan)
    return _readers(plan,rows,original,original_index,earlier,index,index_pin,SHORT,495)


def _readers(plan,rows,original,original_index,earlier,index,index_pin,short,expected,*,decoder=None):
    url = SOURCE+"/resolve/"+plan["commit"]+"/"
    prior = decode(private_read(original_index, plan["predecessor_raw"]))
    pins = decode(private_read(index, index_pin))
    check({p.name for p in private_dir(earlier).iterdir()} == set(pins), "EARLY_DIRECTORY")

    def doc(name, path):
        return midquote_archive._read(private_dir(original), name, plan["docs"][name],
                                      url=url+path, receipt_pin=prior[name+".json"])

    card = doc("reviewed.md", "README.md")
    check(all(v in card for v in (b"license: mit", b"New York time", b"depth0")), "EARLY_SOURCE")
    files = _manifest(plan, rows, doc("reviewed.csv", "manifest.csv"), pins,
                      short=short, expected=expected)
    by_day = {r["session_date"]:r for r in rows}

    def read(day):
        session = by_day[day]
        if session["session_type"] != "regular" or day not in files:
            reason = "SHORT_SESSION_EXCLUDED" if day in short else "NO_ARCHIVE"
            return dict(mid=[], flags={}, reason=reason, complete=False, source_pin=None)
        record, name = files[day], day+".parquet"
        data = midquote_archive._read(earlier, name, pins[name], url=url+record["path"],
                                      receipt_pin=pins[name+".json"])
        rec = decode(private_read(earlier/(name+".json"), pins[name+".json"]))
        check(instant(plan["registered_at"]) <= instant(rec["started_at"])
              and len(data) == int(record["bytes"]), "EARLY_LOCK")
        return (decoder or depth_archive._decode)(data, record, session)

    return plan, rows, read
