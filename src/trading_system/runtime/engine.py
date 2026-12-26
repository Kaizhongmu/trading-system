"""The application controller, also run unchanged against an isolated virtual clock."""
from __future__ import annotations

from datetime import datetime, timedelta
from time import monotonic

from ..core import ET, canonical, check, decode, digest, instant
from ..slots import HORIZON
from . import outcomes
from .clock import Task, calendar, date_at, day_tasks, et
from .inputs import Feed, names, utc
from .outcomes import bind
from .signal_kernel import stopped


class Engine:
    def __init__(self, book, first, last, *, intake=None, clock=None):
        self.b = book
        self.feed = Feed(book)
        self.first, self.last = first,last
        self.calendar = calendar(first,last)
        self.dates = {s["session_date"]:s for s in self.calendar}
        self.intake, self.clock = intake, clock
        check(first in self.dates and last in self.dates and first <= last, "RUN_RANGE")
        check((book.mode == "local") == (clock is not None), "CLOCK_MODE")
        self.b.conn.executescript("""
        CREATE TABLE IF NOT EXISTS pending(id TEXT PRIMARY KEY,day TEXT,symbol TEXT,
          start TEXT,base REAL,due TEXT);
        CREATE INDEX IF NOT EXISTS due ON pending(due);
        """)
        self._frozen = {}

    def tasks(self, day, settings):
        state = self.b.read("daily",day)
        width = (state["settings"] if state else settings)["minutes"]
        return day_tasks(day,self.dates,width,deploy=day==self.first and self.b.mode != "local")

    def run(self, *, through=None, stop=None):
        check(self.b.mode in ("fixture","replay"), "NOT_REPLAY")
        end = through or et(self.last,"23:59:59").isoformat()
        check(self.first <= date_at(end) <= self.last, "END")
        for day in self.dates:
            if day < self.first or day > date_at(end):
                continue
            settings = self.b.latest("selection",et(day,"00:00").isoformat())
            check(settings, "NO_SELECTION")
            for task in self.tasks(day,settings):
                if task.when > instant(end) or (stop and stop()):
                    return
                self.execute(task)

    def execute(self, task):
        if self.b.has(task.key):
            return False
        actual = self.clock() if self.clock else task.when
        check(actual >= task.when, "TASK_NOT_DUE")
        at = actual.astimezone(ET).isoformat()
        limits = {"prepare":60,"activate":1800,"slot":2,"intake":540}
        late = (actual-task.when).total_seconds() >= limits.get(task.name,86400)
        if not late and task.name == "intake" and self.intake:
            self.intake(self.feed,self.b.latest("selection",at),at)
            at = self.clock().astimezone(ET).isoformat()
        def job():
            settings = self.b.latest("selection",at)
            check(settings, "NO_SELECTION")
            t0 = monotonic()
            if late:
                result = dict(status="MISSED",reason="DEADLINE",planned=task.when.isoformat())
            elif task.name == "prepare":
                cutoff = task.when.isoformat()
                result = self.prepare(task,self.b.latest("selection",cutoff),cutoff)
            elif task.name == "activate":
                result = self.activate(task,settings,at)
            elif task.name == "slot":
                result = self.slot(task,settings,at)
            elif task.name == "settle":
                result = dict(matured=outcomes.settle_minutes(self.b,self.feed,at,day=task.target))
            elif task.name == "calendar":
                result = dict(session=self.dates[task.target]["session_type"])
            else:
                result = self.settle(at)
                if task.name == "review":
                    result["review"] = self.review(task.target,at)
            result.update(task=task.name,at=at,part=task.part,target=task.target,mode=self.b.mode,
                          production=False,orders=False,day_credit=0)
            self.b.send("task",task.key,result)
            self.b.send("timing",task.key,dict(task=task.name,seconds=monotonic()-t0))
        return self.b.once(task.key,at,job)

    def settle(self, at):
        return dict(minutes=outcomes.settle_minutes(self.b,self.feed,at),
                    daily=outcomes.settle_daily(self.b,self.feed,self.dates,at),
                    events=outcomes.settle_events(self.b,self.feed,self.dates,at))

    def _errors(self, settings, at):
        errors = dict(on=[],id=[],close=[],sigma=[])
        for _,row,label in self.b.rows("daily",at,labeled=True):
            if row["settings"] != settings:
                continue
            card = row["card"]
            for k, forecast in (("on",card["mu_on"]),("id",card["mu_id"]),
                                ("close",card["mu_id"]+card["mu_on"])):
                if label[k] is not None:
                    bands = card["bands"].get(k)
                    hits = {key:lo<=label[k]<=hi for key,(lo,hi) in bands.items()} if bands else None
                    errors[k].append(dict(day=row["day"],available_at=label["available_at"],
                                          error=label[k]-forecast,hits=hits,rv_basis=card["rv_basis"]))
            errors["sigma"].append(dict(day=row["day"],sigma_day=card["sigma_day"],
                                        rv_basis=card.get("rv_basis"),available_at=row["at"]))
        return errors

    def _samples(self, settings, at):
        samples, cards = [], {}
        for _,item,label in self.b.rows("slot",at,labeled=True):
            if item["selection"] != bind(settings):
                continue
            day = item["day"]
            if day not in cards:
                cards[day] = self.b.read("daily",day)["card"]
            samples.append(dict(day=day,slot=item["slot"],features=item["features"],card=cards[day],
                                actual_bps=label["actual_bps"],cost_bps=item["features"]["cost_bps"],
                                matured_at=label["available_at"],prediction=item["prediction"]))
        return samples

    def _remember(self, topic, record):
        key = bind(record)
        if not self.b.read(topic,key):
            self.b.send(topic,key,record)
        return key

    def prepare(self, task, settings, at):
        from . import daily, research, signal
        b, target = self.b, task.target
        scope = bind(settings)
        state = b.latest("memory/"+scope,at) or {}
        status = self.settle(at)
        panel = self.feed.panel(settings,at,target)
        old = b.read("research",state["research"]) if state else None
        common = dict(settings=settings,calendar=self.calendar,at=at,target=target,panel=panel)
        records = self.feed.records("news",at)
        findings = research.analyze(**common,records=records,previous=old)
        check(findings["review"]["status"] in ("ready","degraded","blocked"), "RESEARCH_STATUS")
        article_ref = self._remember("research",findings)
        b.send("agent3_review",task.key,dict(research=article_ref,review=findings["review"],
               quality=findings["quality"],at=at,records=len(records),target=target))
        if findings["review"]["allow_prior"]:
            outcomes.register_events(b,self.feed,settings,self.dates,findings["events"],at)
        common["research"] = findings
        previous = b.read("baseline",state["baseline"]) if state.get("baseline") else None
        weekly = task.part == "friday"
        fitted = weekly or not previous
        attempt = None
        if fitted:
            labels = [label for _,_,label in b.rows("event_window",at,labeled=True)
                      if label["symbol"] in (settings["symbol"],*settings["peers"])]
            attempt = daily.fit(**common,labels=labels,previous=previous)
            baseline_ref = self._remember("baseline",attempt)
            b.send("fit_review",task.key,dict(baseline=baseline_ref,review=attempt.get("review"),
                   status=attempt["status"],gaps=attempt["gaps"],n_labels=len(labels)))
        accepted = fitted and attempt["status"] != "blocked"
        baseline = attempt if accepted else previous
        source = baseline or attempt
        errors = self._errors(settings,at)
        card = daily.prior(**common,baseline=source,errors=errors)
        usable = card.get("sigma_day") is not None
        old_model = b.read("model",state["model"]) if state.get("model") else None
        model = old_model
        if task.part in ("v1","friday","initialization") or old_model is None:
            sources = self.feed.records("learning",at)
            candidates = signal.propose(settings=settings,at=at,calendar=self.calendar,
                                        previous=old_model,sources=sources)
            b.send("learning",task.key,dict(target=target,at=at,prior=card["version"],cards=candidates,
                   evidence=len(sources),reason=None if candidates else "NO_ELIGIBLE_NEW_EVIDENCE"))
            samples = self._samples(settings,at)
            model = signal.train(settings=settings,at=at,samples=samples,previous=old_model,
                                 weekly=weekly,candidates=candidates,calendar=self.calendar,mode=b.mode)
            b.send("training",task.key,dict(target=target,at=at,weekly=weekly,
                   model_version=model["version"],samples=len(samples),gaps=model["gaps"],
                   decisions=model.get("candidate_decisions",[]),review=model.get("training",{}),
                   active=bool(model.get("active")),shadow=bool(model.get("shadow"))))
        model_ref = self._remember("model",model)
        ref = self._remember("prior",card)
        fixed = state.get("initial")
        current = self._remember("baseline",baseline) if baseline else None
        if usable and not fixed:
            fixed = dict(baseline=current,model=model_ref,errors=errors,at=at)
        frozen_ref = None
        if fixed:
            frozen = daily.prior(**common,baseline=b.read("baseline",fixed["baseline"]),
                                 errors=fixed["errors"])
            frozen_ref = self._remember("prior",frozen)
        memory = dict(target=target,revision=task.part,at=at,settings=settings,research=article_ref,
                      baseline=current,card=ref,model=model_ref,initial=fixed,frozen_card=frozen_ref,
                      eligible=usable,prior_gaps=card["gaps"],matured_errors=len(errors["id"]))
        b.send("memory/"+scope,task.key,memory)
        b.send("checkpoint",task.key,memory)
        return dict(status="ESTIMATED" if usable else "NO_PRIOR",card=ref,model=model_ref,
                    research=article_ref,fit=fitted,gaps=card["gaps"],settled=status)

    def activate(self, task, settings, at):
        day = task.target
        scope = bind(settings)
        candidates = [x for x in self.b.history("memory/"+scope,at,12) if x["target"] == day]
        by = {x["revision"]:x for x in reversed(candidates)}
        # v2 is a revision only. Never let an unavailable revision replace a usable v1.
        choice = by.get("v1") or by.get("initialization")
        if "v1" in by and by["v1"]["eligible"] and by.get("v2",{}).get("eligible"):
            revision = self.b.read("prior",by["v2"]["card"])
            if not any(gap.endswith("_PRE") for gap in revision["gaps"]):
                choice = by["v2"]
        issued = bool(choice and choice["eligible"])
        card = self.b.read("prior",choice["card"]) if choice else None
        frozen = self.b.read("prior",choice["frozen_card"]) if choice and choice["frozen_card"] else None
        row = dict(day=day,settings=settings,at=at,symbol=settings["symbol"],issued=issued,
                   revision=choice["revision"] if choice else None,checkpoint=choice,
                   card=card,frozen=frozen,gaps=card["gaps"] if card else ["NO_CHECKPOINT"])
        self.b.send("daily",day,row)
        return dict(status="RESEARCH" if issued else "NO_PRIOR",gaps=row["gaps"],revision=row["revision"])

    def _load(self, day):
        if day not in self._frozen:
            row = self.b.read("daily",day)
            self._frozen = {day:(row,None,None)}
            if row and row["issued"]:
                cp = row["checkpoint"]
                self._frozen[day] = (row,self.b.read("model",cp["model"]),
                                     self.b.read("model",cp["initial"]["model"]))
        return self._frozen[day]

    def slot(self, task, settings, at):
        from . import signal
        day,slot = task.target,int(task.part)
        session = self.dates[day]
        end = task.when-timedelta(seconds=8)
        row,model,fixed = self._load(day)
        if row:
            settings = row["settings"]
        matured = outcomes.settle_minutes(self.b,self.feed,at,day=day)
        minutes = self.feed.minutes(settings,at,day,end.isoformat())
        def predict(card, model):
            context = dict(settings=settings,at=at,session=session,card=card,model=model)
            features = signal.features(**context,minutes=minutes)
            gaps = list(features["gaps"])
            if not card or not card.get("sigma_day"):
                gaps.append("NO_USABLE_PRIOR")
            if gaps:
                return features,stopped(*gaps)
            event = self.b.latest("event_flag/"+settings["symbol"],end.isoformat())
            return features,signal.predict(**context,slot=slot,features=features,event=event)
        features, prediction = predict(row["card"] if row else None,model)
        frozen = None
        if fixed and row["frozen"] and row["frozen"].get("sigma_day"):
            frozen = (prediction if row["frozen"] == row["card"] and fixed == model else
                      predict(row["frozen"],fixed)[1])
        if self.clock and (self.clock()-end).total_seconds() > 10:
            prediction,frozen = stopped("LATE_COMPUTE"),None
        key = day+"/"+str(slot)
        rec = dict(day=day,at=at,symbol=settings["symbol"],selection=bind(settings),slot=slot,
                   end=end.isoformat(),features=features,prediction=prediction,frozen=frozen)
        self.b.send("slot",key,rec)
        if not features["gaps"] and features.get("close"):
            due = utc((end+HORIZON).isoformat())
            self.b.conn.execute("INSERT INTO pending VALUES (?,?,?,?,?,?)",
                (key,day,settings["symbol"],end.isoformat(),features["close"],due))
        return dict(status=prediction["status"],matured=matured,gaps=prediction["gaps"])

    def review(self, day, at):
        from .metrics import report
        from .daily import review
        result = report(self.b,day,day,at)
        result["part1_review"] = review(report=result)
        self.b.send("review",day,result)
        return dict(day=day,slots=result["six_minutes"]["model"]["n"],
                    daily=result["intraday"]["model"]["n"])

    def finish(self, as_of):
        """Only label existing issues after the evaluation window. No fitting or inference."""
        check(self.b.mode != "local" and instant(as_of) >= et(self.last,"23:59:45"), "EARLY_FINAL")
        job = "outcome/"+utc(as_of)
        self.b.once(job,as_of,lambda:self.b.send("settlement",job,self.settle(as_of)))
