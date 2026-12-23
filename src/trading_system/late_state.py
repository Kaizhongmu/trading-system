"""Optional re-derivation of intraday logs and quick load from an independently replayed receipt."""
from __future__ import annotations

from fractions import Fraction

from . import depth_pair, early_archive, late_archive, late_factor, replay_candidate, replay_session, slots
from .core import canonical, check, decode, digest, instant
from .shadow_exchange import private_read, timestamp


class Prices:
    """Write compact price forecasts and results to a separate history. Never read a later result."""

    def __init__(self,root,pin,*,verify=False):
        self.save,self.verify = replay_session._pinned(root,verify)
        self.order = []
        self.cursor = None
        self.head = self.save("origin.json",dict(pin=pin,mode="history",eligible=False,day_credit=0))
        self.count = self.n = 0

    def issue(self,day,proof,version,original,points):
        check(self.cursor is None and (not self.order or day>self.order[-1][0])
              and len(original)==len(points),"LATE_BASE_ORDER")
        rows = []
        for base,point in zip(original,points):
            step = base["step"]
            check(step==point["step"]==384+24*len(rows) and step<=late_factor.END and
                  instant(base["horizon_end"])==instant(base["slot_end"])+slots.HORIZON and
                  base["slot_end"][:10]==day and version is not None,"LATE_BASE_POINT")
            side = point["sides"]
            rows.append([step,base["slot_end"],base["horizon_end"],side["joint"],side["current"],
                         side["zero"],point["bands"]["joint"]])
        pin = self.save(day+".issue.json",dict(day=day,previous=self.head,bound_issue=proof,version=version,
            fields=["step","start","end","joint","current","zero","joint_aci"],rows=rows))
        self.cursor = (day,pin,[str(r[0]) for r in rows])
        self.count += len(rows)

    def close(self,day,proof,labels,graded):
        check(self.cursor and self.cursor[0]==day==labels["day"],"LATE_BASE_CLOSE")
        _,pin,keys = self.cursor
        left,right = labels["scores"],labels["base"]
        absent = list(map(str,labels["missing"]))
        check(not left.keys() & right.keys() and len(keys)==len(left)+len(right)+len(absent)
              and set(keys)==set(left)|set(right)|set(absent) and len(left)+len(right)==graded["n"],
              "LATE_BASE_KEYS")
        actual = [(left.get(k) or right.get(k))["without"]["actual_bps"] if k not in absent else None
                  for k in keys]
        self.head = self.save(day+".close.json",dict(day=day,issue=pin,bound_close=proof,
            actual_bps=actual,scored=graded["n"],missing=labels["missing"],base_metrics=graded))
        self.order.append([day,pin,self.head])
        self.n += graded["n"]
        self.cursor = None

    def finish(self,result):
        check(self.cursor is None and self.count==result["all"]["base_issued"] and
              self.n==result["all"]["base_n"] and len(self.order)==result["all"]["sessions"],"LATE_BASE_TOTAL")
        self.save("summary.json",dict(pin=result["pin"],history=digest(canonical(result)),
            head=self.head,days=self.order,issued=self.count,scored=self.n,missing=self.count-self.n,
            replay_only=True,day_credit=0,orders=False))
        self.verify()


def _decode(bank):
    restored = {}
    for name,group in bank.items():
        dest = restored[name] = {}
        for key,item in group.items():
            row = dict(item)
            row["rates"] = {int(k):Fraction(v) for k,v in item["rates"].items()}
            row["clipped"] = {int(k):v for k,v in item["clipped"].items()}
            check(set(row["rates"])==set(row["clipped"])=={80,90} and
                  all(0<x<1 for x in row["rates"].values()) and
                  all(type(x) is int and x>=0 for x in row["clipped"].values()) and
                  len(row["errors"])<=120 and all(late_factor.finite(e) and e>=0 for e in row["errors"]),
                  "LATE_ACI")
            dest[key] = row
    check(depth_pair.serial(restored)==bank,"LATE_ACI_ROUNDTRIP")
    return restored


def validated(state,report,plan):
    return _validated(state,report,plan,early_archive.dates(),late_factor,"HIST-18")


def no_credit(item):
    return type(item.get("day_credit")) is int and item["day_credit"]==0


def _validated(state,report,plan,days,study,schema):
    check(state["pin"]==report["pin"] and state["as_of"]==days[-1] and state["through"]==days[-3]
          and state["head"]==report["head"] and report["schema"]==schema
          and report["production_changed"] is report["eligible"] is report["orders"] is report["independent"] is False
          and state["eligible"] is state["orders"] is state["production"] is False
          and all(no_credit(obj) for obj in (state,report,state["base"]))
          and state["requires_verified_history"] is state["base"]["requires_verified_history"] is True
          and state["base"]["orders"] is False
          and canonical(plan["method"])==canonical(study.METHOD),"LATE_SCOPE")
    history = state["history"]
    model = state["base"]["models"]
    check([r["day"] for r in history]==days[-study.METHOD["lookback"]-2:-2] and canonical(study.fit(history))==canonical(state["fitted"])
          and state["fitted"]["active"] is True and model["version"]==digest(canonical(model["models"]))
          and model["through"]<=state["through"] and state["base"]["eligible"] is False,
          "LATE_VERSION")
    for queue in (state["queue"],state["base"]["pending"],state["risk_queue"],state["joint_queue"]):
        check(sorted(queue)==days[-2:],"LATE_PENDING")
    return state


def load(source,*,protocol,plan_pin,summary_pin,review,review_pin):
    """No price refit, market access or network. Caller independently holds the completed replay pin."""
    plan = replay_candidate.read_locked(protocol,plan_pin)
    check(plan["schema"]=="HIST-18" and plan["has_read_2022_prices"] is False
          and late_archive.policy_matches(plan,late_factor.METHOD),"LATE_LOAD_SCOPE")
    witness = decode(private_read(review,review_pin))
    report = decode(private_read(source/"summary.json",summary_pin))
    check(witness["audit"]=="HIST-18_FULL_REPLAY" and witness["passed"] is True
          and witness["eligible"] is witness["orders"] is False and no_credit(witness)
          and witness["plan"]==report["pin"]==plan_pin and witness["summary"]==summary_pin
          and witness["state"]==report["state"] and witness["head"]==report["head"]
          and instant(plan["registered_at"])<=instant(witness["checked"])<=instant(timestamp()),"LATE_AUDIT")
    state = validated(decode(private_read(source/"state.json",report["state"])),report,plan)
    return _unpack(state)


def _unpack(state):
    state["base"]["calibration"] = _decode(state["base"]["calibration"])
    state["base"]["flags"] = [{int(k):v for k,v in flags.items()} for flags in state["base"]["flags"]]
    for name in ("calibration","joint","risk_calibration"):
        state[name] = _decode(state[name])
    return state
