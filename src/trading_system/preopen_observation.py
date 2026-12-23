"""One separate, local open-to-close research question. No live publication or retraining."""
from datetime import date

from . import daily_benchmark, daily_capture, depth_pair, forward_session, late_state, live_book
from . import observations, preopen_replay as replay, preopen_signal as signal, trading_clock
from .core import ET, canonical, check, decode, digest, instant
from .shadow_exchange import private_dir, private_read, store_new, timestamp

LIMITS = dict(replay.LIMITS, mode="prospective_research_only", release=False,
              historical_replay=False, independent_test=False, benchmark_market=None)


def _record(book, seals, receipt, anchor, kind):
    rows = live_book.read(book, anchor=anchor)
    row = forward_session.verified_seal(seals,confirmation=receipt,book=book)
    check(row["kind"]==kind and receipt["in_time"] is True and
          type(row["seq"]) is int and 1<=row["seq"]<=len(rows), "PROBE_RECEIPT")
    replay._equal(row, rows[row["seq"]-1])
    return row


def _feature(prices, row, confirmation, at):
    data, frozen = row["data"], row["data"]["frozen"]
    check(data["frozen_sha256"]==replay._pin(frozen) and data["screening"]["status"]=="screened"
          and not data["screening"]["issues"] and confirmation["before"]==frozen["open_at"]
          and instant(frozen["as_of"])<=instant(frozen["finished_at"])<=instant(row["recorded_at"])
          <=instant(confirmation["synced_at"])<=instant(at)<instant(frozen["open_at"]),
          "PROBE_INPUT_TIME")
    plan = daily_capture._plan(frozen["codes"],frozen["exchange"],frozen["target"],
                               frozen["market"],frozen["calendar_available_at"],frozen["as_of"])
    check(set(frozen)==set(plan)|{"finished_at","market_issue","entries"}
          and set(frozen["entries"])==set(plan["codes"])
          and len(frozen["entries"])==signal.METHOD["members"],"PROBE_FREEZE")
    replay._equal(plan,{k:frozen[k] for k in plan})
    proxy, problem = daily_capture._proxy(prices,plan)
    check(plan["market"]=="SPY" and problem is frozen["market_issue"] is None,"PROBE_PROXY")
    features, refs = {}, {}
    for symbol,entry in frozen["entries"].items():
        check(entry["day_key"] in data["changed_keys"] and entry["status"]=="ok"
              and entry["reason"] is None,"PROBE_ANCHOR")
        receipt = daily_capture._load(prices,symbol,plan["as_of"])
        result = daily_benchmark.freeze_daily(receipt,symbol=symbol,as_of=plan["as_of"],
            target=plan["target"],exchange=plan["exchange"][symbol],
            calendar_available_at=plan["calendar_available_at"],market=proxy)
        replay._equal(entry,daily_capture._entry(plan,symbol,None,result))
        bar = receipt["bars"][-1]
        check(result["previous_session"]==bar["date"] and result["previous_bar_digest"]==replay._pin(bar)
              and result["previous_close"]==bar["close"],"PROBE_LAG")
        features[symbol] = observations.log_bps(bar["open"],bar["close"])
        refs[symbol] = result["source"]["receipt_digest"]
    replay._equal(data["changed_keys"],[frozen["entries"][s]["day_key"] for s in plan["codes"]])
    return plan,features,refs


def _predict(state, plan, features):
    model = state["model"]
    dates = [r["session_date"] for r in trading_clock.calendar_rows(
        date.fromisoformat(model["through"]),date.fromisoformat(plan["target"]),
        available_at=plan["calendar_available_at"]) if r["open_at"]]
    check(len(dates)==replay.LAGS["delay"]+1 and dates[0]==model["through"]==state["as_of"]
          and dates[-1]==plan["target"], "PROBE_TRANSFER_AGE")
    points = signal.predict(model,features)
    bank = late_state._decode(state["matured"])
    check(set(bank)==set(replay.LAGS) and bank["delay"].keys()==points.keys() and
          all(len(v["errors"])==120 for v in bank["delay"].values()),"PROBE_ACI")
    bands = replay.intervals(bank,"delay",points,replay._settings())
    return dict(lag_session=dates[-2],parameter_date=dates[0],age=len(dates)-1,
                version=replay._pin(model),points=points,bands=bands)


def _build(*, history, summary_pin, book, seals, prices, anchor, confirmation, at):
    # Restore the approved dated prefix before opening any files in the live feed.
    state = replay.restore(summary_pin=summary_pin,**history)
    row = _record(book,seals,confirmation,anchor,"daily_anchor")
    plan,features,refs = _feature(prices,row,confirmation,at)
    check(instant(at).astimezone(ET).date().isoformat()==plan["target"],"PROBE_DATE")
    result = _predict(state,plan,features)
    return dict(schema="HIST-26/observation-1",at=at,target=plan["target"],open_at=plan["open_at"],
                close_at=plan["close_at"],history=summary_pin,model_state=replay._pin(state),
                freeze=confirmation["anchor"]["head"],frozen=row["data"]["frozen_sha256"],
                sources=refs,feature=features,**result,**LIMITS)


def _window(item,confirmation,now):
    check(instant(item["at"])<=instant(confirmation["write_at"])<=instant(confirmation["durable_at"])
          <=instant(confirmation["witnessed_at"])<=instant(now) and
          instant(confirmation["witnessed_at"])<instant(item["open_at"]),
          "PROBE_LATE")


def capture(folder, **inputs):
    """Single attempt in an empty private folder. A late or partial seal stays unusable."""
    private_dir(folder)
    check(not any(folder.iterdir()),"PROBE_OCCUPIED")
    at = timestamp()
    item = _build(**inputs,at=at)
    write_at = timestamp()
    check(instant(at)<=instant(write_at)<instant(item["open_at"]),"PROBE_LATE")
    frozen = store_new(folder/"question.json", canonical(item))
    live_book._sync(folder)
    durable = timestamp()
    check(instant(write_at)<=instant(durable)<instant(item["open_at"]),"PROBE_LATE")
    receipt = dict(frozen=frozen,write_at=write_at,durable_at=durable)
    seal_pin = store_new(folder/"witness.json",canonical(receipt))
    live_book._sync(folder)
    witness = dict(**receipt,witnessed_at=timestamp(),seal_pin=seal_pin)
    final_at = timestamp()
    _window(item,witness,final_at)
    check(instant(final_at)<instant(item["open_at"]),"PROBE_LATE")
    return witness


def verify(folder, *, witness, **inputs):
    """Witness must come from a separately retained, trusted receipt."""
    receipt = decode(private_read(folder/"witness.json",witness["seal_pin"]))
    replay._equal(witness,dict(frozen=receipt["frozen"],write_at=receipt["write_at"],durable_at=receipt["durable_at"],
                              witnessed_at=witness["witnessed_at"],seal_pin=witness["seal_pin"]))
    replay._equal(receipt,dict(frozen=witness["frozen"],write_at=witness["write_at"],durable_at=witness["durable_at"]))
    item = decode(private_read(folder/"question.json",witness["frozen"]))
    _window(item,witness,timestamp())
    replay._equal(item,_build(**inputs,at=item["at"]))
    return item


def _outcomes(prices, prior, result, item):
    """Re-read the exact final bars and compare both endpoint legs to the original record."""
    data = result["data"]
    outcome,plan = data["outcome"],prior["data"]["frozen"]
    check(data["freeze_ref"]==item["freeze"] and outcome["frozen_sha256"]==item["frozen"]
          and outcome["target"]==plan["target"]==item["target"]
          and instant(item["close_at"])<=instant(outcome["as_of"])<=instant(outcome["finished_at"])
          <=instant(result["recorded_at"])<=instant(timestamp())
          and set(outcome["entries"])==set(plan["entries"]),"PROBE_OUTCOME")
    replay._equal(data["mature_keys"],sorted(prior["data"]["changed_keys"]))
    labels = {}
    for s,entry in plan["entries"].items():
        stamp = outcome["as_of"]
        src = daily_capture._load(prices,s,stamp)
        observed = daily_benchmark.reconcile_daily(entry["result"],src,as_of=stamp,
                                frozen_sha256=replay._pin(entry["result"]))
        check(observed["mature"] is True and instant(src["observed_at"])>=instant(item["close_at"]),
              "PROBE_MISSING")
        replay._equal(outcome["entries"][s],daily_capture._entry(plan,s,None,observed))
        bar, = [bar for bar in src["bars"] if bar["date"]==item["target"]]
        labels[s] = observations.log_bps(bar["open"],bar["close"])
    return labels


def settle(folder, *, witness, outcome_confirmation, **inputs):
    """Read only. A partial batch is not a complete matched observation."""
    item = verify(folder,witness=witness,**inputs)
    check(instant(timestamp())>=instant(item["close_at"]),"PROBE_PREMATURE")
    book,seals,anchor = (inputs[k] for k in ("book","seals","anchor"))
    prior = _record(book,seals,inputs["confirmation"],anchor,"daily_anchor")
    result = _record(book,seals,outcome_confirmation,anchor,"daily_outcome")
    labels = _outcomes(inputs["prices"],prior,result,item)
    scores = signal.grade(item["points"],labels)
    hits = {s:{q:bounds[0]<=labels[s]<=bounds[1] for q,bounds in band.items()}
            for s,band in item["bands"].items()}
    return dict(question=witness["frozen"],outcome=outcome_confirmation["anchor"]["head"],
                target=item["target"],n=len(labels),scores=scores,aci=hits,**LIMITS)
