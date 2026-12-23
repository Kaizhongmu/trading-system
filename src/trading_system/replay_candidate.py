"""One presealed research idea, paired with the original development-only replay.

Caller supplies independently verified pins. No historical receipt clock, formal
Learning message, production change, live shadow credit or holdout inference.
"""
from __future__ import annotations

from math import fsum, sqrt
import os
from pathlib import Path
import stat

from . import history_fit as fit, learning, minute_replay as minute, replay_factors, training
from .core import _validator, canonical, check, decode, digest, instant
from .observations import log_bps
from .shadow_exchange import private_dir, private_read, store_new, timestamp
from .slots import MINUTE

_SCHEMA = "NIGHT-CANDIDATE-1"
_NAME = "wick_balance_2_bps"
_FORMULA = "log_bps(L,min(O,C))-log_bps(max(O,C),H)"


def _learning(card):
    """Validate the existing card branch without manufacturing the required envelope pins."""
    schema = _validator("predictions.candidates")
    check(schema.evolve(schema=schema.schema["$defs"]["candidate"]).is_valid(card)
          and card["candidate_id"] == _NAME and card["formula"] == _FORMULA
          and card["thresholds"]["status"] == "NOT_APPLICABLE", "IDEA_CARD")
    learning._thresholds("new_factors", card["thresholds"], False)
    return learning._rule_key(card)


def read_locked(path, pin):
    private_dir(path.parent)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(fd)
        check(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1
              and stat.S_IMODE(st.st_mode) == 0o400 and st.st_size <= 65536, "IDEA_PRIVATE")
        raw = stream.read(65537)
    check(digest(raw) == pin and len(raw) == st.st_size, "IDEA_PIN")
    return decode(raw)


def _read_protocol(path, pin):
    doc = read_locked(path, pin)
    check(doc["schema"] == _SCHEMA and doc["source"] == "MINUTE-REPLAY-1"
          and doc["eligible"] is False and doc["day_credit"] == 0 and doc["scope"] == "SAMPLE_ONLY"
          and doc["development"] == [62,100] and doc["warmup"] == fit._MIN_DAYS == 60
          and doc["blocked"] == [101,127] and doc["ridge"] == fit._RIDGE
          and doc["shadow_min"] == 10 and doc["s34_min"] == 60
          and instant(doc["registered_at"]) <= instant(timestamp()), "IDEA_PROTOCOL")
    _learning(doc["candidate"])
    return doc


def _wick(bars, t):
    """t closed one-minute bars. No minute beyond t is inspected."""
    first, last = bars[t-2], bars[t-1]
    check(instant(first["end_at"]) == instant(last["start_at"]), "IDEA_GAP")
    low, high = min(first["low"],last["low"]), max(first["high"],last["high"])
    a, b = sorted((first["open"],last["close"]))
    check(low <= a <= b <= high, "IDEA_OHLC")
    return log_bps(low,a)-log_bps(b,high)


def _add(session, tapes, records):
    values = {}
    for r in records:
        if r["status"] != "issued":
            continue
        i, end = r["member"], r["slot_end"]
        t = (instant(end)-instant(session["open_at"]))//MINUTE
        bars = tapes[i]["bars"]
        check(t >= 30 and t%2 == 0 and bars[t-1]["end_at"] == end and (i,end) not in values,
              "IDEA_PREFIX")
        values[i,end] = _wick(bars,t)
    return values


def _fit(rows, extra):
    """Existing four-column estimator is fixed-width. Use its solver for the fifth column."""
    base = fit._fit(rows)
    x = [extra[d][i,t] for d,t,i,_,_ in rows]
    return add_column(rows, base, x, _NAME, binary=False)


def add_column(rows, base, x, name, *, binary):
    """Use the original four-feature fit and the same training rows. Never z-score flags."""
    return _extend(rows, base, x, name, binary=binary, terms=None)


def _extend(rows, base, x, name, *, binary, terms):
    check(type(binary) is bool and len(rows) == len(x), "IDEA_COLUMN")
    m = fit._mean(x)
    check(min(x) != max(x), "IDEA_SCALE")
    s = 1.0 if binary else sqrt(fit._mean([(v-m)**2 for v in x]))
    check(s > 0, "IDEA_SCALE")
    means, scales = base["means"]+[m], base["scales"]+[s]
    points = [r[3]+(v,) for r,v in zip(rows,x)]
    center = base["intercept_bps"]
    if terms is None:
        columns = [[(p[j]-mu)/sd for p in points] for j,(mu,sd) in enumerate(zip(means,scales))]
        gram, rhs = fit._normal(columns, [r[4]-center for r in rows])
    else:
        j = len(base["means"])
        gram, rhs = fit._extend_normal(rows, base, terms, [(p[j]-m)/s for p in points])
    model = dict(features=base["features"]+[name], means=means, scales=scales, ridge=fit._RIDGE,
                 intercept_bps=center, weights_bps=fit._solve(gram,rhs))
    model["sigma_bps"] = fit._sigma(model, rows, points)
    check(model["sigma_bps"] > 0, "IDEA_SIGMA")
    return base, model


def _predictions(records, values, model):
    pairs = []
    for r in records:
        if r["status"] != "issued":
            continue
        x = values[r["member"],r["slot_end"]]
        pairs.append(dict(member=r["member"],slot_end=r["slot_end"],wick_balance_2_bps=x,
                          with_factor=(fit._predict(model,r["features"]+(x,)),model["sigma_bps"]),
                          without_factor=(r["mean_bps"],r["sigma_bps"]),
                          zero=(r["zero_bps"],r["zero_sigma_bps"])))
    return pairs


def _score(pairs, results):
    check(len(pairs) == len(results), "IDEA_PAIR_COUNT")
    scores = []
    for pair,result in zip(pairs,results):
        check(all(pair[k] == result[k] for k in ("member","slot_end")), "IDEA_MISALIGNMENT")
        if "actual_bps" not in result:
            check(result.get("reason") == "MISSING_SIX_MINUTES", "IDEA_MISSING")
            continue
        y = result["actual_bps"]
        controls = dict(zero_prediction=pair["zero"],market_beta=None,ofi_only=None,g_equal_one=None,
                        without_factor=pair["without_factor"])
        delta = training.score_deltas(y,pair["with_factor"],controls,ofi_mode="MISSING")
        scores.append(dict(member=pair["member"],slot_end=pair["slot_end"],actual_bps=y,
                           with_abs=abs(y-pair["with_factor"][0]),without_abs=abs(y-pair["without_factor"][0]),
                           delta=delta["without_factor"],zero_delta=delta["zero_prediction"]))
    return scores


def _night(history, card, previous):
    return nightly(history, _NAME, _learning(card), previous)


def nightly(history, name, rule_key, previous):
    """Research review only. One preregistered contrast on paired dates."""
    report = training.day_test({d:(v["gain"],) for d,v in history.items()},
                               aggregation="mean",alternative="greater")
    zero = training.day_test({d:(v["zero"],) for d,v in history.items()},
                             aggregation="mean",alternative="greater")
    family = training.family_tests([name], {name:report})
    q = family["q_adjusted"].get(name)
    count = report["paired_sessions"]
    observations = sum(v["n"] for v in history.values())
    screen = q is not None and training.factor_screen(count,report["t"],q)
    deterioration = training.shadow_deterioration([(d,v["gain"]) for d,v in history.items()])
    action = ("REVIEW_DETERIORATION" if deterioration["shadow_alert"] else
              "NEED_MORE_PAIRS" if count < 10 else
              "NO_POSITIVE_GAIN" if report["mean"] <= 0 else "RESEARCH_REVIEW_ONLY")
    blockers = list(replay_factors._BLOCKERS)
    if count < 10:
        blockers.append("REPLAY_FEWER_THAN_10")
    if count < 60:
        blockers.append("S34_FEWER_THAN_60")
    if not screen:
        blockers.append("FACTOR_SCREEN_NOT_PASSED")
    def mae(key):
        return fsum(v[key] for v in history.values())/observations if observations else None
    return dict(paired_sessions=count,observations=observations,mean_log_gain_nats=report["mean"],
                with_mae_bps=mae("with_sum"),without_mae_bps=mae("without_sum"),
                t=report.get("t"),p_raw=report.get("p_raw"),q_adjusted=q,family=family,
                test=report,zero_reference=zero,diagnostic=deterioration,replay_ten_days=count>=10,
                s34_shortfall=max(0,60-count),factor_screen=screen,blockers=blockers,
                learning=dict(rule_key=rule_key,previous_review_sha256=previous,review_flag=action,
                              inspect_learning="NOT_RUN",formal_proposal=False,part1_receipt=False,
                              missing=["signed_manifest","rule_version","verified_evidence","rejection_history",
                                       "part1_receipt","historical_receipt_clock"],changes_applied=False),
                eligible=False,day_credit=0,effective_sessions=0,production_changed=False,released=False)


def _run(sample, sessions, old, root, save, card):
    days = [s["session_date"] for s in sessions]
    check(len(days)==127 and old["warmup_days"]==days[:60] and old["embargo_days"]==[days[60],days[100]]
          and [d["day"] for d in old["days"]]==days[61:100], "IDEA_SCOPE")
    batches, extra, history, reports = {}, {}, {}, []
    previous = None
    for n,session in enumerate(sessions[:100]):
        day = days[n]
        if n < 61:
            tapes,records = minute._freeze(sample,session,None)
            extra[day] = _add(session,tapes,records)
            batches[day],_,_ = minute._reveal(session,tapes,records,train=True,score=False)
            continue
        prior = old["days"][n-61]
        rows = replay_factors._window(sessions,n,batches)
        base,model = _fit(rows,extra)
        identity = dict(day=day,phase="development",version=digest(canonical(base)),
                        through=rows[-1][0],fit_rows=len(rows))
        tapes,records = minute._freeze(sample,session,dict(identity,model=base))
        check(private_read(root/(day+".forecast.json"),prior["forecast_sha256"]) ==
              canonical(dict(identity,records=records)), "IDEA_ORIGINAL_FORECAST")
        extra[day] = _add(session,tapes,records)
        pairs = _predictions(records,extra[day],model)
        identity["candidate_version"] = digest(canonical(model))
        forecast = save(day+".forecast.json",dict(identity,model=model,pairs=pairs,
                        original_sha256=prior["forecast_sha256"],previous_review_sha256=previous))
        batches[day],results,_ = minute._reveal(session,tapes,records,train=True,score=True)
        original = decode(private_read(root/(day+".review.json"),prior["review_sha256"]))
        check(original["forecast_sha256"]==prior["forecast_sha256"] and
              canonical(original["results"])==canonical(results), "IDEA_ORIGINAL_LABELS")
        scored = _score(pairs,results)
        def mean(key):
            return sum(training._daily_number(v[key]) for v in scored)/len(scored) if scored else None
        values = history[day] = dict(n=len(scored),gain=mean("delta"),zero=mean("zero_delta"),
                                    with_sum=fsum(v["with_abs"] for v in scored),
                                    without_sum=fsum(v["without_abs"] for v in scored))
        stats = _night(history,card,previous)
        review = dict(identity,**stats,forecast_sha256=forecast,source_review_sha256=prior["review_sha256"],
                      issued=len(pairs),scored=len(scored),missing_labels=len(pairs)-len(scored),
                      daily_gain_nats=float(values["gain"]) if scored else None,
                      daily_with_mae_bps=values["with_sum"]/len(scored) if scored else None,
                      daily_without_mae_bps=values["without_sum"]/len(scored) if scored else None)
        previous = save(day+".review.json",dict(review,results=scored))
        reports.append(dict(review,review_sha256=previous))
    return dict(stats,days=reports,scope="SAMPLE_ONLY",schema=_SCHEMA,point_in_time=False,
                frozen_evaluated=False,candidate_id=_NAME,positive_days=sum(
                    r["scored"]>0 and r["daily_gain_nats"]>0 for r in reports))


def replay(path: Path, pin: str, output: Path, *, minute_root: Path, summary_pin: str,
           protocol: Path, protocol_pin: str, verify=False):
    """Recompute the predeclared test. The original replay and 0400 design are read-only."""
    path,root,output = Path(path),private_dir(Path(minute_root)),private_dir(Path(output))
    private_dir(path.parent)
    check(type(verify) is bool and output not in (path.parent,root) and root not in output.parents
          and path.parent not in output.parents, "IDEA_DIRECTORY")
    design = _read_protocol(Path(protocol),protocol_pin)
    old = decode(private_read(root/"summary.json",summary_pin))
    source = decode(private_read(root/"protocol.json",old["protocol_sha256"]))
    check(old["schema"]==source["schema"]==design["source"] and old["scope"]=="SAMPLE_ONLY"
          and old["eligible"] is False and old["day_credit"]==0 and source["archive_pin"]==pin
          and source["target"]=="return_6min_bps" and source["slot_minutes"]==2,"IDEA_SOURCE")
    remaining,checked = {p.name for p in output.iterdir()},{}
    def save(name,data):
        raw = canonical(data)
        key = digest(raw)
        if name in remaining:
            check(private_read(output/name,key)==raw,"IDEA_CHANGED")
            remaining.remove(name)
        else:
            check(not verify and not remaining,"IDEA_MISSING_OR_EXTRA")
            store_new(output/name,raw)
        checked[name]=key
        return key
    binding = save("binding.json",dict(design_sha256=protocol_pin,archive_pin=pin,
                   minute_summary_sha256=summary_pin,candidate=design["candidate"],
                   research_only=True,rule_key=_learning(design["candidate"])))
    sample = minute.load_sample(path,pin)
    sessions = [s for s in minute.evaluation_sessions(available_at=timestamp()) if s["open_at"]]
    result = dict(_run(sample,sessions,old,root,save,design["candidate"]),binding_sha256=binding)
    save("summary.json",result)
    check(not remaining and {p.name for p in output.iterdir()}==checked.keys(),"IDEA_CONTENTS")
    for key,sha in checked.items():
        private_read(output/key,sha)
    return result
