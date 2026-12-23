"""Calibrate historical issuer forecasts on the pre-authorized development prefix only."""
from fractions import Fraction
from math import fsum, isclose, isfinite, sqrt
from statistics import fmean

from . import replay_prefix, depth_pair, midquote_fit, replay_candidate, replay_session, run_policy
from . import scheduled_risk, training, intraday_tuning as engine
from .core import canonical, check, decode, digest, instant
from .shadow_exchange import private_dir, private_read, timestamp

DAILY_FAMILY = dict(
    joint_vs_base=("joint","base"),joint_vs_zero=("joint","zero"),
    joint_vs_beta=("joint","beta"),joint_vs_matched=("joint","matched"),
    joint_vs_matched_beta=("joint","matched_beta"),mean_vs_base=("mean","base"),
    scale_vs_base=("scale","base"),joint_vs_fixed=("joint","fixed"),
    short_vs_base=("short","base"),long_vs_base=("long","base"))
DAILY_METHOD = dict(schema="HIST-17",horizon="raw daily log bps",length=414,
    first="2025-01-02",last="2026-08-27",development="2025",second="2026",
    primary="joint_vs_base",tests=DAILY_FAMILY,rule="ten paired daily equal means BY each year; report Bartlett(5)",
    minimum=30,window=60,sensitivities=[40,120],prior_n=30,slope=.25,
    mean="mean raw factor slope through origin across issuer-normalized predictions and outcomes. clip [0,1] before shrinking to .25 with 30-day prior",
    risk="issuer mean normalized squared move with cross-sectional partial pooling w=n/(n+30), second shrink to 1 with same w, multiply sigma by clip(sqrt, .7, 1.5)",
    lag=2,controls="old same-scale beta and zero; candidate same-scale zero and beta; no traded price, no forward filled values",
    fallback="less than 30 complete days use exact base; carry state from 2025; daily T-2 updates; no forward transfer",
    candidates="mean adapt only; scale risk only; joint primary; same risk fixed slope .25; joint 40 and 120 day sensitivity",
    calibration="120 same-name directional residuals scaled by issued sigma; current and joint. Separately report old native ACI. Never refit on a protected date.",
    hindsight="previously examined historical development only, no returns optimised after looking, no fresh test claim",
    eligible=False,orders=False,day_credit=0)

ARMS = ("base","zero","beta","scale","mean","fixed","joint","matched","matched_beta","short","long")
TRACKED = ("base","joint")


def adjustment(history, names, width):
    """A single pooled slope, daily and cross-issuer means, one ridge prior."""
    opts = DAILY_METHOD
    check(width in [opts["window"],*opts["sensitivities"]],"DAILY_WIDTH")
    rows = [r for r in history[-width:] if r["values"]]
    n = len(rows)
    calendar = [r["day"] for r in history[-width:]]
    check(calendar==sorted(set(calendar)) and all(set(r["values"])==set(names) for r in rows),"DAILY_FIT_GRID")
    check(names and len(set(names))==len(names) and all(
        engine._numeric(v[key]) for r in rows for v in r["values"].values()
        for key in ("prediction","actual")),"DAILY_NUMBER")
    if n<opts["minimum"]:
        return dict(n=n,width=width,slope=1.,weights={s:1. for s in names},active=False)
    def values():
        for r in rows:
            for s in names:
                yield r["values"][s]
    xx = fsum(v["prediction"]**2 for v in values())
    xy = fsum(v["prediction"]*v["actual"] for v in values())
    w = n/(n+opts["prior_n"])
    slope = min(1.,max(0.,xy/xx)) if xx else opts["slope"]
    slope = slope*w + (1-w)*opts["slope"]
    moment = {s:fmean(r["values"][s]["actual"]**2 for r in rows) for s in names}
    pool = fmean(moment.values())
    weights = {s:min(1.5,max(.7,sqrt(1-w+w*(w*v+(1-w)*pool)))) for s,v in moment.items()}
    check(0<slope<=1 and all(isfinite(v) for v in weights.values()),"DAILY_PARAMETER")
    return dict(n=n,width=width,slope=slope,weights=weights,active=True)


def combinations(values,fits,name):
    check(set(values)=={"model","zero","market_beta"} and values["zero"]["mean_bps"]==0
          and all(engine._numeric(v[k]) for v in values.values() for k in ("mean_bps","sigma_bps"))
          and len({v["sigma_bps"] for v in values.values()})==1,"DAILY_CONTROLS")
    mu,sig = [values["model"][k] for k in ("mean_bps","sigma_bps")]
    beta = values["market_beta"]["mean_bps"]
    check(all(engine._numeric(x) for x in (mu,sig,beta)) and sig>0,"DAILY_PARAMS")
    base = fits[60]
    weight = base["weights"][name]
    var = sig*weight
    mean = base["slope"]*mu
    fixed = DAILY_METHOD["slope"]*mu if base["active"] else mu
    def candidate(width):
        f = fits[width]
        return [f["slope"]*mu,sig*f["weights"][name]]
    return dict(base=[mu,sig],zero=[0.,sig],beta=[beta,sig],scale=[mu,var],mean=[mean,sig],
                fixed=[fixed,var],joint=[mean,var],matched=[0.,var],matched_beta=[beta,var],
                short=candidate(40),long=candidate(120))


def freeze(day, forecasts, past, streams, settings):
    if not forecasts:
        return dict(day=day,models={},forecasts={},until=None,trained=False)
    names = sorted(forecasts)
    check(len(names)==4 and all(p["day"]<day for p in past),"DAILY_NAMES")
    fits = {k:adjustment(past,names,k) for k in [40,60,120]}
    output = {}
    for name in names:
        sides = combinations(forecasts[name],fits,name)
        bands = {key:scheduled_risk._interval(streams,key,name,*sides[key],settings) for key in TRACKED}
        check(bool(bands["joint"])==bool(bands["base"]),"DAILY_BAND_MATCH")
        output[name] = dict(sides=sides,bands=bands,native=forecasts[name]["model"]["intervals"])
    return dict(day=day,models={str(k):f for k,f in fits.items()},forecasts=output,
                until=past[-1]["day"] if past else None,trained=fits[60]["active"])


def release(day,row,streams,settings):
    check(row["day"]==day,"DAILY_LAG")
    for s,d in row["values"].items():
        for k in TRACKED:
            f = d["feedback"][k]
            replay_session._feedback(depth_pair._stream(streams,k,s),f["hits"],f,settings)


def _score(y,point,score):
    mu,_ = point
    z = midquote_fit._side(y,point)
    score["log_sum"] += z["log_score"]
    score["square_sum"] += (y-mu)**2
    score["abs_sum"] += abs(y-mu)
    if mu and y:
        score["votes"] += 1
        score["hits"] += int(y*mu>0)
    return z


def settle(issued,labels,marks):
    points = issued["forecasts"]
    check(set(points)==set(labels)==set(marks),"DAILY_MATCH")
    side = {k:dict(log_sum=0.,abs_sum=0.,square_sum=0.,votes=0,hits=0) for k in ARMS}
    bands = {k:engine._coverage() for k in (*TRACKED,"native")}
    observations = {}
    for name,b in points.items():
        y = labels[name]["actual_bps"]
        check(engine._numeric(y),"DAILY_REALIZED")
        mu,sig = b["sides"]["base"]
        moments = {}
        for k,point in b["sides"].items():
            z = _score(y,point,side[k])
            if k in ("base","zero","beta"):
                source = marks[name][{"base":"model","zero":"zero","beta":"market_beta"}[k]]
                check(z["log_score"]==source["log_score"] and z["error_bps"]==source["error_bps"],
                      "DAILY_PAIR")
        for k,interval in dict(b["bands"],native=b["native"]).items():
            hits = None
            if interval is not None:
                hits = {}
                bands[k]["n"] += 1
                for q in ("80","90"):
                    lo,hi = interval[q]
                    hits[q] = lo<=y<=hi
                    bands[k]["h"+q] += int(hits[q])
                    bands[k]["w"+q] += hi-lo
            if k=="native":
                check(hits==labels[name]["hits"],"DAILY_NATIVE")
            else:
                m,s = b["sides"][k]
                moments[k] = dict(error_bps=(y-m)/s,hits=hits)
        observations[name] = dict(prediction=mu/sig,actual=y/sig,feedback=moments)
    return dict(day=issued["day"],n=len(observations),side=side,bands=bands),dict(day=issued["day"],values=observations)


def summary(rows, test=True):
    return _summary(rows,test,ARMS,TRACKED,DAILY_FAMILY)


def _summary(rows,test,arms,tracked,contrasts):
    active = [r for r in rows if r["n"]]
    check([r["day"] for r in rows]==sorted(set(r["day"] for r in rows)),"DAILY_DUPLICATES")
    if not active:
        return None
    n = sum(r["n"] for r in active)
    metrics,bands,reports,diff = {},{},{},{}
    for side in arms:
        def sumk(field):
            return fsum(d["side"][side][field] for d in active)
        hits,votes = int(sumk("hits")),int(sumk("votes"))
        metrics[side] = dict(log_score=fmean(r["side"][side]["log_sum"]/r["n"] for r in active),
                              mae=sumk("abs_sum")/n,rmse=sqrt(sumk("square_sum")/n),
                              hits=hits,votes=votes,accuracy=hits/votes if votes else None)
    for k in (*tracked,"native"):
        total = sum(r["bands"][k]["n"] for r in active)
        bands[k] = dict(n=total,**{x:fsum(r["bands"][k][x] for r in active)/total if total else None
                                   for x in ("h80","h90","w80","w90")})
    for key,(a,b) in contrasts.items():
        series = {r["day"]:[(r["side"][a]["log_sum"]-r["side"][b]["log_sum"])/r["n"]] for r in active}
        dif = [v[0] for v in series.values()]
        mu = fmean(dif)
        check(isclose(mu,metrics[a]["log_score"]-metrics[b]["log_score"],abs_tol=1e-10),"DAILY_DELTA")
        dev = [v-mu for v in dif]
        var = fsum(z*z for z in dev)+2*fsum((1.-l/6)*fsum(a*b for a,b in zip(dev[l:],dev)) for l in range(1,6))
        diff[key] = dict(mean=mu,improved=sum(v>0 for v in dif),
                         nw5=mu*len(dev)/sqrt(var) if len(dev)>5 and var>0 else None)
        if test:
            reports[key] = training.day_test(series,aggregation="mean",alternative="greater")
    family = training.family_tests(list(contrasts),reports) if test else None
    return dict(days=len(rows),graded=len(active),n=n,metrics=metrics,bands=bands,
                differences=diff,reports=reports,family=family,trained=sum(r["trained"] for r in active))


def context(protocol, pin, calendar):
    """Pull only pointers to the registered prefix. No forecast or realized value after the cut."""
    p = replay_candidate.read_locked(protocol,pin)
    dates = p["dates"]
    params = run_policy.overlay()
    contract = DAILY_METHOD
    check(canonical(p["terms"])==canonical(contract) and len(dates)==contract["length"] and
          dates==sorted(set(dates)) and (dates[0],dates[-1])==(contract["first"],contract["last"])
          and dates[249][:4]=="2025" and dates[250][:4]=="2026" and instant(p["registered_at"])<=instant(timestamp())
          and p["settings"]=={k:params[k] for k in ("S22","T09","T14")},"DAILY_PREFIX")
    index,grid = replay_prefix.read(calendar,p)
    return p,index,grid


def read_forecast(day,cap,records,control,raw,phase,*,segments=None):
    payload = private_read(records/(day+".open.json"))
    row = decode(payload)
    check(row["day"]==day and row["phase"]==phase and row["formal"] is False and
          row["point_in_time"] is False and row["day_credit"]==0,"DAILY_SOURCE_PHASE")
    price = decode(private_read(raw/(day+".forecast.json"),row["base"]))
    check(price["day"]==day and price["phase"]==phase and price["version"]==row["version"]
          and (phase=="development")==bool(row["control"]),"DAILY_PRICE_PHASE")
    estimates = {}
    if row["control"]:
        book = decode(private_read(control/(day+".forecast.json"),row["control"]))
        b = book["control"]
        check(book["day"]==day and book["forecast_pin"]==row["base"] and
              b["through"]==price["through"]<=cap and b["eligibility"] is False
              and b["scope"]=="RAW_RESEARCH_ONLY","DAILY_TRAINING_CLOCK")
        estimates = b["estimates"]
        check(len(estimates)==4 and set(estimates)==set(price["model"]["daily"]["estimates"]),
              "DAILY_UNIVERSE")
        for s,info in estimates.items():
            expected = price["model"]["daily"]["estimates"][s]
            check(info["model"]["mean_bps"]==expected["mean_bps"] and
                  info["model"]["sigma_bps"]==expected["sigma_bps"] and
                  info["market_beta"]["mean_bps"]==expected["peer_beta_market"]*b["prediction_market_bps"],
                  "DAILY_MU_CONTROL")
    else:
        check(price["model"] is None,"DAILY_WARMUP")
    if segments is not None and estimates:
        # Price packets already carry the segment fit. Do not reopen a result file here.
        check(price["through"] == cap and price["model"]["segments"].keys() == estimates.keys(),
              "DAILY_SEGMENT_CAP")
        segments.update({s: v["alpha_id_bps"] for s,v in price["model"]["segments"].items()})
    return digest(payload),row,estimates


def read_close(day,records,control,raw,anchor,opened,*,segments=None):
    fingerprint,original,forecasts = opened
    row = decode(private_read(records/(day+".close.json"),anchor))
    check(row["day"]==day and row["prior"]==fingerprint and row["release"] is False and
          row["phase"]==original["phase"] and row["version"]==original["version"] and
          row["day_credit"]==0 and bool(row["score_pin"])==bool(forecasts),"DAILY_RECEIPT")
    daily = decode(private_read(raw/(day+".review.json"),row["close"]))
    check(daily["day"]==day and daily["phase"]==row["phase"]
          and daily["forecast_sha256"]==original["base"],"DAILY_RECEIPT_PRICE")
    marks = {}
    if row["score_pin"]:
        record = decode(private_read(control/(day+".review.json"),row["score_pin"]))
        check(record["day"]==day and record["control_pin"]==original["control"]
              and record["review_pin"]==row["close"],"DAILY_RECEIPT_CONTROL")
        marks = record["matched"]["scores"]
    if segments is not None and forecasts:
        check(daily["segments"].keys() == forecasts.keys(), "DAILY_SEGMENT_MATCH")
        segments.update({s: v["intraday"] for s,v in daily["segments"].items()})
    return daily["labels"],marks


def run(*,protocol,pin,records,control,raw,calendar,output,verify=False):
    return _walk(protocol=protocol,pin=pin,records=records,control=control,raw=raw,calendar=calendar,
                 output=output,verify=verify)


def _walk(*,protocol,pin,records,control,raw,calendar,output,verify,study=None):
    check(study is None or verify is True,"DAILY_READ_ONLY")
    output = private_dir(output)
    check(output!=protocol and output not in protocol.parents,"DAILY_DESTINATION")
    for d in (records,control,raw,calendar):
        private_dir(d)
        check(output!=d and d not in output.parents and output not in d.parents,"DAILY_DESTINATION")
    p,idx,grid = context(protocol,pin,calendar)
    dates = p["dates"]
    settings = p["settings"]
    save,finish = replay_session._pinned(output,verify)
    origin = head = save("bindings.json",dict(pin=pin,history=p["source"],scope=p["scope"],
                           eligible=False,orders=False,day_credit=0))
    queue,past,months,panel,part = {},[],{},[],[]
    streams = {k:{} for k in TRACKED}
    codes = None
    for i,day in enumerate(dates):
        if i>=2:
            check(sorted(queue)==dates[i-2:i],"DAILY_PENDING")
            training._check_fit(instant(grid[i-2]["session"]["close_at"]),instant(grid[i]["session"]["open_at"]))
            ready = queue.pop(dates[i-2])
            release(dates[i-2],ready,streams,settings)
            past.append(ready)
            past = past[-120:]
        cap = dates[i-2] if i>=2 else None
        segmented = getattr(study,"intraday_segments",False) is True
        alpha = {} if segmented else None
        opened = read_forecast(day,cap,records,control,raw,"warmup" if i<23 else "development",
                               segments=alpha)
        estimates = opened[2]
        if estimates:
            if codes is None:
                codes = sorted(estimates)
            check(sorted(estimates)==codes,"DAILY_SUBSTITUTION")
        held = freeze(day,estimates,past,streams,settings)
        check(not estimates or held["until"]==cap,"DAILY_FUTURE")
        ticket = save(day+".issue.json",dict(original=opened[0],previous=head,forecast=held,
                      orders=False,eligible=False,day_credit=0))
        if study is not None:
            study.issue(day,cap,ticket,alpha if segmented else held)
        intraday = {} if segmented else None
        actual,marks = read_close(day,records,control,raw,idx[day],opened,segments=intraday)
        scored,today = settle(held,actual,marks)
        queue[day] = today
        params = held["models"].get("60")
        r = dict(scored,issue=ticket,original=idx[day],trained=held["trained"],through=cap,
                 params=params,version=opened[1]["version"],feedback=digest(canonical(today)),
                 eligible=False,day_credit=0)
        head = save(day+".close.json",r)
        if study is not None:
            study.close(day,head,intraday if segmented else actual,idx[day] if segmented else scored)
        full = dict(r,receipt=head)
        panel.append(full)
        part.append(full)
        if i+1==len(dates) or dates[i+1][:7]!=day[:7]:
            m = day[:7]
            months[m] = save(m+".month.json",dict(month=m,rows=part,metrics=summary(part,False),head=head))
            part = []
    check(len(panel)==414 and sorted(queue)==dates[-2:] and len(months)==20,"DAILY_END")
    state = save("state.json",dict(head=head,pin=pin,as_of=dates[-1],through=dates[-3],active=panel[-1]["params"],
                 membership=codes,streams=depth_pair.serial(streams),past=past,queue=queue,day_credit=0,
                 eligible=False,orders=False,requires_verified_history=True))
    final = dict(schema="HIST-17",origin=origin,head=head,state=state,months=months,pin=pin,
                 days=len(dates),updates=sum(x["trained"]for x in panel),
                 scored=sum(x["n"] for x in panel),development=summary(panel[:250]),later=summary(panel[250:]),
                 independent=False,eligible=False,production_changed=False,day_credit=0,orders=False)
    save("summary.json",final)
    finish()
    return decode(canonical(final))


def restore(*,summary_pin,**args):
    proof = private_read(args["output"]/"summary.json",summary_pin)
    result = run(**args,verify=True)
    check(canonical(result)==proof,"DAILY_RESTORE")
    state = decode(private_read(args["output"]/"state.json",result["state"]))
    for streams in state["streams"].values():
        for obj in streams.values():
            obj["rates"] = {int(k):Fraction(v) for k,v in obj["rates"].items()}
            obj["clipped"] = {int(k):n for k,n in obj["clipped"].items()}
    return state
