"""Run the existing Training diagnostics on a sealed, development-only price track."""
from __future__ import annotations

from collections import Counter, deque
from copy import deepcopy
from fractions import Fraction

from . import depth_archive, depth_pair, live_policy, replay_candidate, replay_session
from . import slot_scale as scale, training
from .core import canonical, check, decode, digest, instant
from .shadow_exchange import private_dir, private_read, timestamp

POLICY = dict(source="HIST-07", scope="four_price_same_market_midquote", outcome="six_minute_log_bps",
              slot=2, forecast=["PAIRED", "WITHOUT_ONLY"], min_slot_step=384, exclude_from="2026-08-28",
              phase_count=13, fitted_buckets=list(range(1,13)), half_hour="right_closed", calendar_lag=2,
              regular_days=20, require_all=True, ewma_half_life=10, smoothing="first_harmonic_log_of_weighted_bucket_MSE",
              shrink_to_forecast_variance=.5, missing_history="unchanged_scale",
              estimation="mean_squared_out_of_sample_errors_per_regular_bucket_177_expected",
              feedback="complete_days_only", calibration=list(scale.BANDS), warmup=120, aci_gamma=.005,
              iv_off=1.1, aci_scope="per_step_common_labels_and_issued_bands",
              zero_comparison="unchanged_original_and_same_new_scale", family=list(scale.SIDES[1:]),
              measure="paired_daily_mean_log_score_gain", aggregation="day_test_greater_BY_active_only",
              scope_other="descriptive_months_all_fallback_clean_only", metrics="day_equal_log_slot_equal_others",
              promotion=False, orders=False, day_credit=0)


def _inputs(protocol, pin, source, previous_plan, sessions):
    plan = replay_candidate.read_locked(protocol, pin)
    previous = replay_candidate.read_locked(previous_plan, plan["prior_plan"])
    depth_archive._scope(previous, sessions)
    params = previous["settings"]
    check(plan["schema"] == "HIST-10" and canonical(plan["policy"]) == canonical(POLICY)
          and plan["dates"] == previous["dates"] and plan["calendar"] == previous["calendar"]
          and plan["rule"] == live_policy.live_settings()["R02"] and plan["settings"] == params
          and (params["T14"]["aci_gamma"],params["S22"]["window_sessions"],params["T09"]["iv_off_width"])
          == (.005,120,1.1) and instant(previous["registered_at"]) <= instant(plan["created_at"]) <= instant(timestamp())
          and plan["eligibility"] is plan["independent_test"] is plan["orders"] is plan["new_data"] is False
          and plan["day_credit"] == 0 and plan["forecasts_reused"] is True, "SCALE_PLAN")
    check(type(plan["source_review"]) is str and len(plan["source_review"]) == 64, "SCALE_SOURCE_PIN")
    old = decode(private_read(source/"summary.json", plan["source_review"]))
    binding = decode(private_read(source/"bindings.json", old["protocol"]))
    check(old["schema"] == POLICY["source"] and old["day_credit"] == 0
          and old["point_in_time"] is old["eligible"] is False
          and binding["protocol"] == plan["prior_plan"] and binding["calendar"] == plan["calendar"]
          and old["through"] == plan["dates"][-1] < POLICY["exclude_from"]
          and set(old["months"]) == {d[:7] for d in plan["dates"]}, "SCALE_SOURCE")
    return plan, old


def _source(source, meta, day, active, prior, dates, index):
    """Admit only sealed forecasts and checkpoints. Read their labels in a later step."""
    check(meta["day"] == day and meta["previous"] == prior and meta["day_credit"] == 0, "SCALE_LINK")
    if meta["refit"]:
        model = decode(private_read(source/(day+".fit.json"), meta["model_pin"]))
        check(index >= 2 and model["first_use"] == day and model["embargo"] == dates[index-1]
              and model["through"] <= dates[index-2] and model["fit_days"] >= 60
              and model["parent"] == (active["version"] if active else None)
              and digest(canonical(model["models"])) == model["version"], "SCALE_FIT")
        active = model
    elif meta["version"] is None:
        active = None
    f = decode(private_read(source/(day+".forecast.json"), meta["forecast"]))
    check(f["day"] == day and f["research_only"] is True and f["checkpoint"] == meta["model_pin"]
          and f["version"] == meta["version"] == (active["version"] if active else None)
          and meta["through"] == (active["through"] if active else None), "SCALE_VERSION")
    if active:
        check(index >= 2 and active["through"] <= dates[index-2], "SCALE_FUTURE_FIT")
    return active, f["records"]


def _after(source, meta, day, issued):
    labels = decode(private_read(source/(day+".results.json"), meta["results"]))
    audit = decode(private_read(source/(day+".review.json"), meta["receipt"]))
    check(labels["forecast"] == meta["forecast"] and labels["day"] == day
          and labels["clean"] is meta["complete"] and labels["source"] == meta["source"]
          and labels["reason"] == meta["reason"] and labels["clean"] == (labels["reason"] is None)
          and canonical(audit["summary"]) == canonical({k:v for k,v in meta.items() if k != "receipt"}),
          "SCALE_LABEL_LINK")
    check(len(issued) == meta["status"].get("PAIRED",0)+meta["status"].get("WITHOUT_ONLY",0)
          and len(labels["scores"]) == meta["scored"] and len(labels["base"]) == meta["base_only"]["n"],
          "SCALE_ORIGINAL_COUNT")
    return scale.close(issued, labels)


def _tests(rows):
    tests = {}
    for k in POLICY["family"]:
        groups = {r["day"]: (r["daily"]["delta"][k],) if r["daily"] else () for r in rows if r["active"]}
        tests[k] = training.day_test(groups, aggregation="mean", alternative="greater")
    return dict(tests=tests, family=training.family_tests(POLICY["family"], tests))


def _roll(sessions, index, pending, history, streams, settings):
    if index < 2:
        return
    origin, prev = sessions[index-2], sessions[index-1]
    training._check_fit(instant(origin["close_at"]), instant(sessions[index]["open_at"]))
    check(sorted(pending) == [origin["session_date"], prev["session_date"]], "SCALE_DELAY")
    record = pending.pop(origin["session_date"])
    check(record["day"] == origin["session_date"], "SCALE_DATE")
    if origin["session_type"] == "regular":
        scale.advance(streams, record, settings)
        history.append(dict(day=record["day"], mse=record["mse"]))
    else:
        check(not record["feedback"] and not record["mse"], "SCALE_HALF_DAY")


def _validate_totals(rows):
    for r in rows:
        check(r["issued"] == r["missing"]+(r["daily"]["n"] if r["daily"] else 0), "SCALE_MISSING_COUNT")
        if r["daily"] and not r["active"]:
            check(r["daily"]["delta"]["old"] == 0., "SCALE_FALLBACK")


def run(*, sessions, protocol, pin, previous_plan, source, output, on_month=None, verify=False):
    """Source is an independently verified HIST-07 root. Output is separate and append-only."""
    private_dir(source)
    check(all(output != root and output not in root.parents for root in
              (source, protocol.parent, previous_plan.parent)) and source not in output.parents, "SCALE_OUTPUT")
    plan, previous = _inputs(protocol, pin, source, previous_plan, sessions)
    save, finish = replay_session._pinned(output, verify)
    head = save("bindings.json", dict(schema="HIST-10", pin=pin, source=plan["source_review"]))
    dates, settings = plan["dates"], plan["settings"]
    streams, history, pending = {k:{} for k in scale.BANDS}, deque(maxlen=20), {}
    active, source_head = None, previous["protocol"]
    rows, months = [], {}
    for m, key in sorted(previous["months"].items()):
        report = decode(private_read(source/(m+".month.json"), key))
        check(report["month"] == m and [r["day"] for r in report["rows"]] == [d for d in dates if d[:7] == m],
              "SCALE_MONTH_ORDER")
        period = []
        for meta in report["rows"]:
            i = len(rows)
            day, session = dates[i], sessions[i]
            _roll(sessions, i, pending, history, streams, settings)
            active, records = _source(source, meta, day, active, source_head, dates, i)
            models = active["models"] if active else None
            sigma = models["without"]["sigma_bps"] if active else None
            fit = scale.scale_fit(history, plan["rule"], sigma)
            if session["session_type"] != "regular":
                fit.update(active=False, scales=None, reason="EXCLUDED_SHORT_DAY")
            version = digest(canonical(dict(fit=fit, model=meta["version"]))) if fit["active"] else None
            issued = scale.freeze(session, records, models, fit, streams, settings)
            frozen = dict(day=day, model=meta["version"], previous=head, source=meta["forecast"],
                          scale_version=version, fit=fit, through=dates[i-2] if i>=2 else None,
                          calibration=digest(canonical(depth_pair.serial(streams))), issued=issued)
            forecast = save(day+".forecast.json", frozen)
            scores, update = _after(source, meta, day, issued)
            pending[day] = update
            source_head = meta["receipt"]
            stats = scale.daily(scores)
            freq = dict(Counter(r["route"] for r in issued))
            entry = dict(day=day, forecast=forecast, source=source_head, model=meta["version"],
                         model_through=meta["through"], scale_version=version, active=fit["active"],
                         through=frozen["through"], reason=fit["reason"], source_gap=meta["reason"],
                         clean=meta["complete"], daily=stats, issued=len(issued), routes=freq,
                         missing=len(issued)-len(scores), updates=len(update["feedback"]),
                         news_checks=meta["news"]["checks"], eligible=False, day_credit=0)
            head = save(day+".review.json", dict(summary=entry, feedback=update, scores=digest(canonical(scores))))
            row = dict(entry, receipt=head)
            rows.append(row)
            period.append(row)
        check(source_head == report["head"], "SCALE_SOURCE_MONTH")
        _validate_totals(period)
        monthly = dict(month=m, rows=period, metrics=scale.summary(period), head=head)
        months[m] = save(m+".month.json", monthly)
        if on_month is not None:
            on_month(m, deepcopy(monthly["metrics"]))
    check(len(rows) == len(dates) and source_head == previous["head"] and active, "SCALE_SOURCE_END")
    state = dict(as_of=dates[-1], cutoff=dates[-3], head=head, pending=pending, history=list(history),
                 errors=depth_pair.serial(streams), parent_model=active["version"], policy=pin, eligible=False,
                 requires_source=True, day_credit=0)
    final = save("final.json", state)
    result = dict(schema="HIST-10", protocol=pin, source=plan["source_review"], head=head, state=final,
                  months=months, totals=scale.summary(rows), **_tests(rows), point_in_time=False,
                  independent_test=False, live_days=0, promotions=0, released=False, day_credit=0,
                  production_changed=False, eligible=False, orders=False)
    save("summary.json", result)
    finish()
    return decode(canonical(result))


def restore(*, result_pin, **args):
    """Recompute the entire chain before returning isolated, reloadable training state."""
    output = args["output"]
    check(type(result_pin) is str and len(result_pin) == 64, "SCALE_RECEIPT")
    sealed = private_read(output/"summary.json", result_pin)
    result = run(**args, verify=True)
    check(sealed == canonical(result), "SCALE_RESTORE")
    state = decode(private_read(output/"final.json", result["state"]))
    for values in state["errors"].values():
        for stream in values.values():
            stream["rates"] = {int(k):Fraction(v) for k,v in stream["rates"].items()}
            stream["clipped"] = {int(k):v for k,v in stream["clipped"].items()}
    return state
