"""HIST-21. One chronological pass inside the existing read-only daily replay."""
from datetime import date
import re

from . import daily_pool as pool, daily_tuning as daily, depth_pair, late_state
from . import replay_candidate, replay_session, replay_terminal, trading_clock
from .core import canonical, check, decode, digest, instant
from .shadow_exchange import private_dir, private_read, timestamp

LIMITS = dict(orders=False,production=False,eligible=False,independent=False,
              holdout_access=False,day_credit=0)


def _pin(value):
    check(type(value) is str and re.fullmatch("[0-9a-f]{64}",value),"POOL_PIN")
    return value


def _check_equal(a,b):
    check(canonical(a)==canonical(b),"POOL_EVIDENCE")


def _dates():
    m = pool.METHOD
    rows = trading_clock.calendar_rows(date.fromisoformat(m["first"]),date.fromisoformat(m["end"]),
                                      available_at=timestamp())
    dates = [r["session_date"] for r in rows if r["open_at"]]
    check(len(dates)==m["length"] and dates[m["split"]]=="2026-01-02","POOL_CALENDAR")
    return dates


def _bind(plan,pin,parent,receipt,output):
    for key in ("raw","records","control","calendar","output"):
        root = private_dir(parent[key])
        check(output!=root and output not in root.parents and root not in output.parents,"POOL_OUTPUT")
    for path in (plan,receipt,parent["protocol"]):
        check(output not in path.parents,"POOL_OUTPUT")
    p = replay_candidate.read_locked(plan,_pin(pin))
    spec,_,_ = daily.context(parent["protocol"],_pin(parent["pin"]),parent["calendar"])
    dates = spec["dates"]
    check(_dates()==dates,"POOL_DATES")
    expected = dict(schema="HIST-21",registered_at=p["registered_at"],method=pool.METHOD,
                    plan=parent["pin"],summary=_pin(p["summary"]),receipt=_pin(p["receipt"]),
                    scope=spec["scope"],time=spec["time"],dates=digest(canonical(dates)),**LIMITS)
    _check_equal(p,expected)
    proof = decode(private_read(receipt,p["receipt"]))
    _check_equal(proof,dict(checked=proof["checked"],plan=p["plan"],summary=p["summary"],
                  head=_pin(proof["head"]),scope=p["scope"],prefix=p["time"],inputs=2438,
                  outputs=851,through=dates[-3],eligible=False,day_credit=0,verified=True,
                  gate="only dated files in scope, no mixed outcome or dates"))
    check(instant(spec["registered_at"])<=instant(proof["checked"])<=instant(p["registered_at"])
          <=instant(timestamp()),"POOL_TIME")
    return p,spec,proof["head"]


def _result(pin,origin,head,state,months,rows):
    active = [r for r in rows if r["trained"]]
    check(len(rows)==pool.METHOD["length"] and len(months)==20,"POOL_COUNT")
    return dict(schema="HIST-21",origin=origin,head=head,state=state,months=months,pin=pin,
                days=len(rows),updates=len(active),scored=sum(r["n"] for r in rows),
                changes=sum(a["version"]!=b["version"] for a,b in zip(active,active[1:])),
                primary=pool.METHOD["primary"],promoted=False,**pool.family(rows),**LIMITS)


class _Study:
    def __init__(self,p,settings,dates,save,origin,notify):
        self.p,self.settings,self.dates,self.save,self.notify = p,settings,dates,save,notify
        self.head = origin
        self.streams = {"mix":{}}
        self.past,self.pending,self.months,self.part,self.rows = [],{},{},[],[]
        self.opened = None

    def issue(self,day,cap,ticket,held):
        i = len(self.rows)
        lag = pool.METHOD["lag"]
        check(self.opened is None and self.dates[i]==day
              and sorted(self.pending)==self.dates[max(0,i-lag):i]
              and (self.dates[i-lag] if i>=lag else None)==cap,"POOL_SEQUENCE")
        if cap is not None:
            ready = self.pending.pop(cap)
            pool.release(cap,ready,self.streams,self.settings)
            self.past.append({k:ready[k] for k in ("day","z","gains")})
            self.past = self.past[-pool.METHOD["lookback"]:]
        issued = pool.freeze(day,cap,held,self.past,self.streams,self.settings)
        key = digest(canonical(issued))
        issue = self.save(day+".issue.json",dict(previous=self.head,parent=ticket,
                          forecast=issued,seal=key,**LIMITS))
        self.opened = issued,key,issue

    def close(self,day,receipt,actual,original):
        check(self.opened is not None and self.opened[0]["day"]==day,"POOL_CLOSE")
        issued,key,issue = self.opened
        scored,today = pool.settle(issued,key,actual,original)
        self.pending[day] = today
        r = dict(scored,issue=issue,parent=receipt,through=issued["through"],params=issued["params"],
                 trained=issued["params"]["active"],version=issued["version"],
                 feedback=digest(canonical(today)),**LIMITS)
        self.head = self.save(day+".close.json",r)
        self.opened = None
        row = dict(r,receipt=self.head)
        self.rows.append(row)
        self.part.append(row)
        i = len(self.rows)
        m = day[:7]
        if i==len(self.dates) or self.dates[i][:7]!=m:
            self.months[m] = self.save(m+".month.json",dict(month=m,rows=self.part,
                                       metrics=pool.aggregate(self.part),head=self.head))
            self.part = []
            if self.notify is not None:
                self.notify(m,self.months[m],i)


def run(*,plan,pin,parent,receipt,output,verify=False,on_month=None):
    folder = private_dir(output)
    p,spec,end = _bind(plan,pin,parent,receipt,folder)
    dates = spec["dates"]
    save,finish = replay_session._pinned(folder,verify)
    origin = save("bindings.json",dict(pin=pin,plan=p,**LIMITS))
    study = _Study(p,spec["settings"],dates,save,origin,on_month)
    # The parent compares its original prediction bytes before each label read.
    verified = daily._walk(**parent,verify=True,study=study)
    check(digest(canonical(verified))==p["summary"] and verified["head"]==end
          and sorted(study.pending)==dates[-2:] and study.opened is None,"POOL_END")
    state = save("state.json",dict(parent=verified["state"],pin=pin,head=study.head,as_of=dates[-1],
                 through=dates[-3],active=study.rows[-1]["params"],streams=depth_pair.serial(study.streams),
                 queue=study.pending,past=study.past,requires_verified_history=True,**LIMITS))
    final = _result(pin,origin,study.head,state,study.months,study.rows)
    save("summary.json",final)
    finish()
    return decode(canonical(final))


def restore(*,summary_pin,**args):
    seal = private_read(args["output"]/"summary.json",_pin(summary_pin))
    report = run(**args,verify=True)
    check(canonical(report)==seal,"POOL_RELOAD")
    state = decode(private_read(args["output"]/"state.json",report["state"]))
    state["streams"] = late_state._decode(state["streams"])
    _check_equal(pool.fit(state["past"]),state["active"])
    return state


def _validate_state(state,rows,issuers):
    _pin(state["parent"])
    lag = pool.METHOD["lag"]
    window = pool.METHOD["lookback"]
    check(len(issuers)==pool.METHOD["issuers"],"POOL_UNIVERSE")
    replay_terminal.terminal(state,LIMITS,rows,lag,{"mix":issuers},120)
    actual = state["past"]
    source = rows[-lag-window:-lag]
    check([r["day"] for r in actual]==[r["day"] for r in source],"POOL_HISTORY")
    for record,original in zip(actual,source):
        n = original["n"]
        side = original["side"]
        gains = {k:(side[k]["log_sum"]-side["matched"]["log_sum"])/n
                 for k in pool.COMPONENTS} if n else None
        _check_equal(record,dict(day=original["day"],gains=gains,z=record["z"]))
    _check_equal(state["active"],rows[-1]["params"])
    _check_equal(pool.fit(actual),state["active"])


def read_results(source,summary_pin):
    """Follow pins from a trusted final receipt. No mixed history or protected daily file."""
    names = {p.name for p in private_dir(source).iterdir()}
    def read(name,pin):
        check(name in names,"POOL_FILE")
        names.remove(name)
        return decode(private_read(source/name,_pin(pin)))
    doc = read("summary.json",summary_pin)
    link = read("bindings.json",doc["origin"])
    _check_equal(link,dict(pin=doc["pin"],plan=link["plan"],**LIMITS))
    check(digest(canonical(link["plan"]))==doc["pin"],"POOL_REGISTRATION")
    _check_equal(link["plan"]["method"],pool.METHOD)
    replay_terminal.limits(link["plan"],LIMITS)
    check(link["plan"]["schema"]=="HIST-21","POOL_METHOD")
    for k in ("plan","summary","receipt","scope","time"):
        _pin(link["plan"][k])
    dates = _dates()
    check(digest(canonical(dates))==link["plan"]["dates"],"POOL_DATES")
    prev,rows,issuers = doc["origin"],[],set()
    for month in sorted({d[:7] for d in dates}):
        block = read(month+".month.json",doc["months"][month])
        part = block["rows"]
        check([r["day"] for r in part]==[d for d in dates if d[:7]==month],"POOL_MONTH")
        for r in part:
            day = r["day"]
            cap = dates[len(rows)-2] if len(rows)>=2 else None
            a = read(day+".issue.json",r["issue"])
            b = read(day+".close.json",r["receipt"])
            _check_equal(r,dict(b,receipt=r["receipt"]))
            f = a["forecast"]
            check(a["previous"]==prev and f["day"]==day and f["through"]==cap==r["through"]
                  and a["seal"]==digest(canonical(f)) and len(f["forecasts"])==r["n"]
                  and r["version"]==f["version"]==digest(canonical(r["params"]))
                  and r["trained"] is r["params"]["active"],"POOL_CHAIN")
            _check_equal(f["params"],r["params"])
            if f["forecasts"]:
                issuers.update(f["forecasts"])
                check(len(f["forecasts"])==len(issuers)==pool.METHOD["issuers"],"POOL_UNIVERSE")
            for item in (a,b):
                replay_terminal.limits(item,LIMITS)
                _pin(item["parent"])
            prev = r["receipt"]
            rows.append(r)
        _check_equal(block,dict(month=month,rows=part,metrics=pool.aggregate(part),head=prev))
    state = read("state.json",doc["state"])
    check(not names and state["head"]==prev and state["pin"]==doc["pin"]
          and state["as_of"]==dates[-1] and state["through"]==dates[-3]
          and sorted(state["queue"])==dates[-2:],"POOL_TAIL")
    _validate_state(state,rows,issuers)
    _check_equal(doc,_result(doc["pin"],doc["origin"],prev,doc["state"],doc["months"],rows))
    return doc,rows
