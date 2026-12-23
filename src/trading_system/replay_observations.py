"""Archival observation side study. This module has no production or forecast writer."""
from datetime import datetime, timedelta, timezone
from math import isclose, isfinite
from urllib.parse import urlsplit

from . import replay_candidate, replay_clock, replay_news, system_replay
from .core import canonical, check, digest, instant


def entity_audit(entities, search):
    """Do not confuse matching strings with typed values or economic roles."""
    terms = set(search)
    check(terms and len(terms)==len(search) and all(type(t) is str and t.strip() for t in terms),
          "OBS_TERM_SET")
    matches = {e["name"] for e in entities}
    numbers = {e["name"] for e in entities if e["type"]=="NUMBER"}
    check(terms<=matches,"OBS_NOT_FOUND")
    return dict(numeric_strings_checked=len(terms),tagged_numbers=len(terms & numbers),
                tag_failures=sorted(terms-numbers))


def check_observation(item, days, calendar):
    index = days.index(item["day"])
    key = item["index"]
    window = item["window"]
    pub = instant(item["publisher_minute_label"])
    archive = datetime.strptime(item["reprint"],"%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    observed = instant(item["observed"])
    cutoff = instant(item["calendar_cutoff"])
    pre = calendar[index]["session"]
    check(type(item["label"]) is int and item["label"]>=0 and type(key) is int and key>=0 and len(window)==11 and window==days[index+1:index+12]
          and pre["session_type"]=="regular" and pub.second==pub.microsecond==0
          and instant(pre["close_at"])<=pub<pub+timedelta(minutes=1)<=archive<=observed<=cutoff
          and item["calendar_cutoff"]==replay_clock.et(days[index],"23:59")
          and any(x["cutoff_at"]==item["calendar_cutoff"] and x["version"]=="v1"
                  for x in calendar[index+1]["checkpoints"]), "OBS_CLOCK")
    check(all(item[f] is None for f in ("receipt","first_downloadable","historical_edition"))
          and all(item[f] is False for f in ("eligible","official","press_time_historical_proof"))
          and all(urlsplit(item[f]).scheme=="https" and urlsplit(item[f]).hostname
                  for f in ("primary_url","reprint_url"))
          and urlsplit(item["primary_url"]).hostname!=urlsplit(item["reprint_url"]).hostname,
          "OBS_NOT_FORMAL")
    return key


def raw_magnitudes(overnight, intraday, total):
    check(all(type(n) in (float,int) and isfinite(n) and isfinite(n*n)
              for n in (overnight,intraday,total))
          and isclose(overnight+intraday,total,rel_tol=0,abs_tol=1e-8), "OBS_LOG_PARTS")
    return {name:dict(absolute_bps=abs(x),squared_bps=x*x)
            for name,x in (("bridge",overnight),("intraday",intraday),("close",total))}


def review_label(event, day, k, sources, source_pin, *, known_action=False):
    """One historical close only. Both unadjusted legs or no measurement."""
    check(type(k) is int and 0<=k<=10 and event["window"][k]==day and sources["day"]==day
          and sources["phase"]=="development", "OBS_PRICE_BOUNDARY")
    legs = ("raw_on","intraday","actual_bps")
    values = tuple(sources.get(k) for k in legs)
    gap = "CORPORATE_ACTION" if known_action else "MISSING" if None in values else None
    return dict(key=event["index"],day=day,age=k,source=source_pin,
                adjustment="UNCERTIFIED",adjusted=None,causal_claim=False,
                spans_pre_event=k==0,fully_following_close=k>0,
                raw=None if gap else raw_magnitudes(*values),gap=gap,
                eligible=False,day_credit=0)


def execute(plan, calendar, close_reader, *, blocked_days=()):
    """Simulate the same pre-open stages. Observe research metadata on a separate clock only."""
    items = plan["selected"]
    days = [i["session"]["session_date"] for i in calendar]
    check(plan["schema"]=="HIST-14A" and days and days==sorted(set(days)) and days[-1]==plan["allowed_through"]
          and all(item["mode"]=="simulated" and item["day_credit"]==0 for item in calendar)
          and all(a["session"]["next_session"]==b and c["session"]["previous_session"]==d
                  for a,b,c,d in zip(calendar,days[1:],calendar[1:],days))
          and plan["production"] is plan["orders"] is plan["official"] is False
          and plan["approved_events"]==plan["day_credit"]==0 and items,"OBS_SCOPE")
    ids = [check_observation(e,days,calendar) for e in items]
    check(len(set(ids))==len({e["label"] for e in items})==len({e["reprint_url"] for e in items})==len(ids)
          and len({e["primary_url"] for e in items})==len(ids),"OBS_DUPLICATE")
    news = replay_news.Index((),(),())
    previous = replay_clock.et(calendar[0]["agent12"][0][:10],"00:00")
    probes, labels, registered = [], [], {}
    for day, session in zip(days,calendar):
        for action in system_replay._timeline(session,news,None,None,previous):
            data = action["data"]
            cycle = action["type"]=="cycle"
            intake = data["intake" if cycle else "agent3"]
            check(not intake["observations"] and not intake["approved_events"]
                  and not data.get("formal_scores") and not (data.get("prior") or {}).get("issued"),
                  "OBS_LEAK")
            at = action["at"]
            first, last = instant(intake["start"]), instant(at)
            seen = [e["index"] for e in items if first<=instant(e["publisher_minute_label"])
                    and instant(e["observed"])<=last]
            if not cycle:
                for key in seen:
                    registered.setdefault(key,(day,at))
            probes.append(dict(day=day,at=at,start=intake["start"],stage="cycle" if cycle else data["version"],
                          visible=seen,formal_count=0,eligible=False))
        previous = session["session"]["close_at"]
        for event in items:
            if day in event["window"]:
                check(registered.get(event["index"])==(event["window"][0],event["calendar_cutoff"]),
                      "OBS_FIRST_ENTRY")
                raw, ref = close_reader(event["label"],day)
                labels.append(review_label(event,day,event["window"].index(day),raw,ref,
                                          known_action=day in blocked_days))
    check(len(labels)==len(items)*11 and set(registered)==set(ids),"OBS_INCOMPLETE")
    return dict(schema="HIST-14A",plan=digest(canonical(plan)),clock=digest(canonical(calendar)),
                probes=probes,labels=labels,source_credit=plan["archive_credit"],state=system_replay.cold_status([]),
                adjusted=0,official=False,orders=False,production=False,day_credit=0)


def audited(path, pin, calendar, clock_pin, parent_pin, close_reader, *, blocked_days=()):
    """The caller pins the source archive and verifies each returned daily receipt."""
    plan = replay_candidate.read_locked(path,pin)
    check(digest(canonical(calendar))==clock_pin and plan["prices_parent"]==parent_pin
          and plan["policy"]["rows"]==11 and plan["policy"]["D0"]=="next_session"
          and plan["policy"]["T"]=="after_close","OBS_BINDING")
    return execute(plan,calendar,close_reader,blocked_days=blocked_days)
