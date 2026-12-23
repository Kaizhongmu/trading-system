"""HIST-26. Observe the S68 daily replay at issue and close; never read protected reports."""
from collections import deque

from . import daily_pool_replay as pool, daily_tuning, depth_pair, intraday_tuning, late_state
from . import preopen_metrics, preopen_signal as signal, replay_candidate, replay_session
from . import replay_terminal, run_policy, scheduled_risk
from .core import canonical, check, decode, digest, instant
from .shadow_exchange import private_dir, private_read, timestamp

LAGS = preopen_metrics.LAGS
LIMITS = dict(pool.LIMITS, signed_as_prior=False, price_adjusted=False,
              point_in_time=False, verified_delivery=False)
METHOD = dict(schema="HIST-26", model=signal.METHOD, lags=LAGS, previous_lag=1,
              warmup=23, primary="delay_signal_vs_zero", reference="R04 alpha_id_bps always T-2",
              family="eight one-sided day-paired log scores, BY, HAC(5) descriptive",
              calibration="signal normalized errors only, same cut as fitted parameters",
              conditional=True)


def _pin(value):
    return digest(canonical(value))


def _equal(actual, expected):
    check(canonical(actual)==canonical(expected), "PREOPEN_EVIDENCE")


def _settings():
    rules = run_policy.overlay()
    return {k:rules[k] for k in ("S22","T09","T14")}


def _plan(p, dates):
    expected = dict(schema="HIST-26", registered_at=p["registered_at"], method=METHOD,
                    hypothesis=pool._pin(p["hypothesis"]), parent=pool._pin(p["parent"]),
                    scope=pool._pin(p["scope"]), summary=pool._pin(p["summary"]),
                    time=pool._pin(p["time"]), dates=_pin(dates), settings=_settings(), **LIMITS)
    _equal(p, expected)
    check(instant(p["registered_at"])<=instant(timestamp()), "PREOPEN_PLAN_CLOCK")
    return p


def _bind(plan, pin, previous, parent, receipt, output):
    check(output not in plan.parents, "PREOPEN_NESTED")
    p = _plan(replay_candidate.read_locked(plan, pool._pin(pin)),pool._dates())
    prev,spec,head = pool._bind(previous,p["parent"],parent,receipt,output)
    for k in ("scope","summary","time","dates"):
        _equal(p[k], prev[k])
    _equal(p["settings"],spec["settings"])
    check(instant(prev["registered_at"])<=instant(p["registered_at"]), "PREOPEN_PARENT_TIME")
    return p,spec["dates"],head


def _advance(streams, mode, feedback, settings):
    for name,item in feedback.items():
        replay_session._feedback(depth_pair._stream(streams, mode, name),
                                 item["hits"],item,settings)


def intervals(streams, mode, points, settings):
    """Normalize errors with the actual sigma at issue, then reuse S22 and IV-off."""
    return {name:scheduled_risk._interval(streams,mode,name,*v["signal"],settings)
            for name,v in points.items()}


def _grade(issued, actual):
    if issued is None:
        return None, {}
    points, bands, model = (issued[k] for k in ("points","bands","model"))
    scores = signal.grade(points, actual)
    check(set(scores)==set(signal.ARMS), "PREOPEN_ARMS")
    feedback, counts = {}, intraday_tuning._coverage()
    for name, obs in actual.items():
        mu,sigma = points[name]["signal"]
        hits = None
        if bands[name] is not None:
            hits = {}
            counts["n"] += 1
            for q in ("80","90"):
                low,high = bands[name][q]
                hits[q] = low<=obs<=high
                counts["h"+q] += int(hits[q])
                counts["w"+q] += high-low
        feedback[name] = dict(error_bps=(obs-mu)/sigma,hits=hits)
    check(counts["n"] in (0,len(points)), "PREOPEN_COVERAGE")
    scored = dict(n=len(points),through=model["through"],version=_pin(model),
                  slope=model["slope"]["signal"],side=scores,aci=counts)
    return scored, feedback


class _Study:
    """One model per training cutoff, shared by both lags. Separate ACI streams."""
    intraday_segments = True

    def __init__(self, plan, dates, save, notify=None):
        self.plan, self.settings, self.dates = plan, plan["settings"], dates
        self.save, self.notify = save, notify
        self.origin = self.head = save("bindings.json", plan)
        self.streams = {m:{} for m in LAGS}
        self.pending = {m:{} for m in LAGS}
        self.rows, self.months, self.opened = [], {}, None
        self.labels = deque(maxlen=signal.METHOD["window"]+1)
        self.models, self.refs, self.fits = {}, {}, 0

    def issue(self, day, cap, ticket, alpha):
        i = len(self.rows)
        check(self.opened is None and day==self.dates[i]
              and cap==(self.dates[i-2] if i>=2 else None), "PREOPEN_ORDER")
        check(type(alpha) is dict and bool(alpha)==(i>=METHOD["warmup"]), "PREOPEN_PHASE")
        if alpha:
            signal._members(alpha, self.labels[-1]["values"].keys() if self.labels else None)
        if self.labels:
            check(self.labels[-1]["day"]==self.dates[i-1], "PREOPEN_FEATURE_DAY")
        modes = {}
        for mode,lag in LAGS.items():
            queue = self.pending[mode]
            check(list(queue)==self.dates[max(0,i-lag):i], "PREOPEN_QUEUE")
            model = None
            if i>=lag:
                through = self.dates[i-lag]
                _advance(self.streams,mode,queue.pop(through),self.settings)
                model = self.models[through]
            if model is None:
                modes[mode] = None
                continue
            check(model["through"]==self.dates[i-lag] and model["through"]<self.labels[-1]["day"],
                  "PREOPEN_MATURITY")
            points = signal.predict(model, self.labels[-1]["values"], alpha)
            modes[mode] = dict(model=model,points=points,
                               bands=intervals(self.streams,mode,points,self.settings))
        issued = dict(day=day, previous=self.head, parent=pool._pin(ticket), alpha=alpha,
                      feature=self.labels[-1] if self.labels else None, modes=modes, **LIMITS)
        self.opened = (issued, self.save(day+".issue.json",issued))

    def close(self, day, receipt, actual, original):
        check(self.opened is not None and self.opened[0]["day"]==day, "PREOPEN_NO_ISSUE")
        issued,issue = self.opened
        check(type(actual) is dict and actual.keys()==issued["alpha"].keys(), "PREOPEN_LABELS")
        modes = {}
        for mode,saved in issued["modes"].items():
            modes[mode], self.pending[mode][day] = _grade(saved,actual)
        # Post-close update. It cannot enter an earlier issue or the current grade.
        if actual:
            self.labels.append(dict(day=day,values=actual))
        model = signal.fit(list(self.labels)) if actual else None
        self.models[day] = model
        self.fits += int(model is not None)
        i = len(self.rows)
        if i>=max(LAGS.values()):
            del self.models[self.dates[i-max(LAGS.values())]]
        self.refs[day] = pool._pin(original)
        row = dict(day=day, modes=modes, updated=_pin(model) if model else None)
        close = dict(row, issue=issue, parent=pool._pin(receipt), actual=actual,
                     ref=original, **LIMITS)
        self.head = self.save(day+".close.json",close)
        self.rows.append(row)
        self.opened = None
        if i+1==len(self.dates) or day[:7]!=self.dates[i+1][:7]:
            month = day[:7]
            monthly = [r for r in self.rows if r["day"][:7]==month]
            self.months[month] = self.save(month+".month.json",
                                            dict(month=month,rows=monthly,head=self.head,**LIMITS))
            if self.notify:
                self.notify(month, self.months[month], i+1)

    def finish(self):
        check(self.opened is None and self.dates==list(self.refs) and
              self.plan["scope"]==_pin(self.refs) and len(self.months)==20,"PREOPEN_END")
        last = self.dates[-1]
        check(self.models[last]["through"]==last,"PREOPEN_FINAL")
        # Keep the issued-day banks and queues unchanged. A strictly later reference
        # day can consume the terminal bank only once all queued outcomes mature.
        streams = depth_pair.serial(self.streams)
        state = dict(as_of=last, pin=self.origin, head=self.head, requires_verified_history=True,
                     model=self.models[last], frame=list(self.labels), streams=streams,
                     queue=self.pending, **LIMITS)
        state["matured"] = {}
        for mode,lag in LAGS.items():
            check(list(self.pending[mode])==self.dates[-lag:], "PREOPEN_FINAL_QUEUE")
            bank = late_state._decode(decode(canonical({mode:streams[mode]})))
            for obs in self.pending[mode].values():
                _advance(bank,mode,obs,self.settings)
            state["matured"][mode] = depth_pair.serial(bank)[mode]
        state_pin = self.save("state.json",state)
        result = dict(schema="HIST-26",origin=self.origin,head=self.head,months=self.months,
                      state=state_pin,fits=self.fits,days=len(self.dates),as_of=last,
                      **preopen_metrics.aggregate(self.rows),**LIMITS)
        self.save("summary.json",result)
        return result


def run(*, plan, pin, previous, parent, receipt, output, verify=False, on_month=None):
    """A read-only observer in the locked S68 replay. No separate market feed."""
    output = private_dir(output)
    p,days,head = _bind(plan,pin,previous,parent,receipt,output)
    save,finish = replay_session._pinned(output,verify)
    study = _Study(p,days,save,on_month)
    reviewed = daily_tuning._walk(**parent,verify=True,study=study)
    check(_pin(reviewed)==p["summary"] and reviewed["head"]==head and
          study.origin==pin,"PREOPEN_PARENT")
    result = study.finish()
    finish()
    return result


def read_results(source,summary_pin):
    """Verify every issue before opening its label. Refit from the compact transcript.

    This checks the sealed study, not external source provenance. Restore from the
    independent parent before reusing coefficients in any new timed observation.
    """
    source = private_dir(source)
    summary = decode(private_read(source/"summary.json",pool._pin(summary_pin)))
    replay_terminal.limits(summary, LIMITS)
    days = pool._dates()
    p = _plan(decode(private_read(source/"bindings.json",pool._pin(summary["origin"]))),days)
    save,finish = replay_session._pinned(source,True)
    study = _Study(p,days,save)
    for i,day in enumerate(days):
        issued = decode(private_read(source/(day+".issue.json")))
        study.issue(day,days[i-2] if i>=2 else None,issued["parent"],issued["alpha"])
        close = decode(private_read(source/(day+".close.json")))
        study.close(day,close["parent"],close["actual"],close["ref"])
    final = study.finish()
    finish()
    check(_pin(final)==summary_pin,"PREOPEN_REBUILT")
    return summary,study.rows


def restore(*,summary_pin,**args):
    """Full read-only replay against the authorized parent; validated delayed state."""
    summary = run(**args,verify=True)
    check(_pin(summary)==pool._pin(summary_pin),"PREOPEN_RESTORE")
    return decode(private_read(args["output"]/"state.json",summary["state"]))
