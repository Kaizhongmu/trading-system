"""Allow-listed, anonymous local projection of independently pinned replays."""
from __future__ import annotations

from trading_system.core import canonical, check, decode, digest, instant
from trading_system.shadow_exchange import private_dir, private_read, timestamp


def _blank(day, phase, update=None):
    return dict(day=day, phase=phase, version=None, updated=update[:12] if update else None,
                through=None, issued=0, scored=0, unavailable=0, hits=0, votes=0, pre=None,
                high=None, p80=None, p90=None, gain=None, mae=None, rmse=None,
                zero_mae=None, zero_rmse=None)


def _row(r):
    metrics = r["metrics"]
    m, b = metrics["model"], metrics["zero"]
    result = _blank(r["day"], r["phase"], r.get("updated", r.get("updated_version")))
    result.update(version=r["version"][:12] if r["version"] else None, through=r["through"],
                  issued=r["issued"], scored=r["scored"], votes=m["direction_total"],
                  hits=m["direction_hits"], gain=metrics["mean_daily_log_gain_nats"],
                  mae=m["mae_bps"], rmse=m["rmse_bps"],
                  zero_mae=b["mae_bps"], zero_rmse=b["rmse_bps"],
                  unavailable=r.get("unavailable", r.get("gap_slots")))
    result.update({k: r.get(k) for k in ("p80", "p90", "pre", "high")})
    return result


def _files(folder, pin):
    private_dir(folder)
    check(type(pin) is str and len(pin) == 64, "REPLAY_SUMMARY_PIN")
    doc = decode(private_read(folder/"summary.json", pin))
    check(doc["eligible"] is doc["released"] is doc["point_in_time"] is False
          and type(doc["day_credit"]) is int and doc["day_credit"] == 0, "REPLAY_ISOLATION")
    return doc


def _verify(folder, row):
    review = decode(private_read(folder/(row["day"]+".review.json"), row["review_sha256"]))
    check({k: review[k] for k in row if k != "review_sha256"} ==
          {k: v for k, v in row.items() if k != "review_sha256"}, "REPLAY_DAY")
    if row["phase"] != "missing":
        private_read(folder/(row["day"]+".forecast.json"), row["forecast_sha256"])
    return review


def _prepare(folder, daily):
    check(daily["schema"] == "HIST-03" and daily["production_changed"] is False
          and instant(daily["as_of"]) <= instant(timestamp()), "REPLAY_DAILY")
    state = decode(private_read(folder/"training-state.json", daily["state_sha256"]))
    check(state["version"] == daily["final_version"] and state["eligible"] is False
          and state["source_pin"] == digest(private_read(folder/"protocol.json"))
          and state["orders"] is False and state["day_credit"] == 0, "REPLAY_STATE")
    rows = daily["days"]
    check([r["day"] for r in rows] == sorted({r["day"] for r in rows})
          and [r["phase"] for r in rows] == ["warmup"]*23 + ["development"]*(len(rows)-85)
          + ["embargo"] + ["frozen"]*60 + ["missing"]
          and state["through"] == rows[-63]["day"] and daily["last_complete"] == rows[-1]["day"],
          "REPLAY_DAILY_BOUNDARY")
    for r in rows:
        _verify(folder, r)
    return [_row(r) for r in rows]


def _minutes(folder, trial):
    check(trial["schema"] == "MINUTE-REPLAY-1" and trial["scope"] == "SAMPLE_ONLY"
          and trial["effective_sessions"] == 0, "REPLAY_MINUTES")
    private_read(folder/"protocol.json", trial["protocol_sha256"])
    warm = decode(private_read(folder/"initial.json", trial["initial_sha256"]))
    prep = decode(private_read(folder/"preparation.json", trial["preparation_sha256"]))
    check([d["day"] for d in warm["warmup"]] == trial["warmup_days"]
          and warm["state"]["version"] == trial["initial_version"]
          and prep["day"] == trial["embargo_days"][0], "REPLAY_MINUTE_BOUNDARY")
    rows = [_blank(day, "warmup") for day in trial["warmup_days"]]
    rows[-1]["updated"] = trial["initial_version"][:12]
    rows.append(_blank(prep["day"], "embargo", prep["state"]["version"] if prep["added_rows"] else None))
    for item in trial["days"]:
        _verify(folder, item)
        rows.append(_row(item))
    rows.append(_blank(trial["embargo_days"][1], "embargo"))
    for item in trial["frozen_evaluation"]["days"]:
        check(item["version"] == trial["final_version"] and item["updated_version"] is None,
              "REPLAY_MINUTE_FREEZE")
        _verify(folder, item)
        rows.append(_row(item))
    check([r["day"] for r in rows] == sorted({r["day"] for r in rows}) and len(rows) == 127,
          "REPLAY_MINUTE_DATES")
    return rows


def _midpoint(folder, pin, plan_path, plan_pin):
    """Allow only the repaired research version. Never promote the original run."""
    plan = decode(private_read(plan_path, plan_pin))
    trial = _files(folder, pin)
    source = decode(private_read(folder/"protocol.json", trial["protocol"]))
    check(source["plan"] == plan_pin and plan["study"] == "HIST-06" and plan["revision"] == 2
          and plan["policy"] == trial["quality_revision"] == "S57"
          and trial["scope"] == "MARKET_MIDQUOTE_ONLY" and trial["effective_sessions"] == 0
          and trial["original_quarantined"] == plan["previous_run"]
          and plan["independent_test"] is trial["independent_test"] is False
          and instant(plan["locked_at"]) <= instant(timestamp()), "REPLAY_QUOTE_SCOPE")
    rows = trial["days"]
    check([r["day"] for r in rows] == plan["dates"] == sorted({r["day"] for r in rows})
          and [r["phase"] for r in rows] == ["warmup"]*60+["embargo"]+["development"]*103
          + ["embargo"]+["frozen"]*60, "REPLAY_QUOTE_BOUNDARY")
    points = []
    previous = None
    for n, r in enumerate(rows):
        review = _verify(folder, r)
        doc = decode(private_read(folder/(r["day"]+".forecast.json"), r["forecast_sha256"]))
        check(doc["day"] == r["day"] and doc["previous_review_sha256"] == previous
              and doc["version"] == r["version"] and len(review["results"]) == r["issued"]
              and r["scored"] == r["metrics"]["observations"]
              and r["scored"] + r["missing_labels"] == r["issued"], "REPLAY_QUOTE_LINEAGE")
        previous = r["review_sha256"]
        if r["updated"]:
            checkpoint = decode(private_read(folder/(r["day"]+".checkpoint.json"), r["checkpoint_sha256"]))
            check(n < 164 and r["complete"] and r["updated"] == checkpoint["state"]["version"]
                  == digest(canonical(checkpoint["state"]["model"]))
                  and checkpoint["forecast_sha256"] == r["forecast_sha256"], "REPLAY_QUOTE_UPDATE")
        if r["phase"] == "development":
            private_read(folder/(r["day"]+".factors.json"), r["factors_sha256"])
        if r["phase"] == "frozen":
            check(r["version"] == trial["final_version"] and not r["updated"]
                  and r["through"] == rows[165]["through"], "REPLAY_QUOTE_FREEZE")
        if r["issued"]:
            check(r["version"] and 0 < r["issued"] <= 177 and n >= 61
                  and r["through"] <= rows[n-2]["day"], "REPLAY_QUOTE_CLOCK")
        metrics = r["metrics"]
        gain = metrics["differences"]["zero"]["mean_daily_log_gain_nats"]
        bands = {"p"+k: metrics["model"]["covered_"+k] if r["scored"] else None
                 for k in ("80","90")}
        points.append(_row(dict(r, metrics=dict(metrics, mean_daily_log_gain_nats=gain), **bands)))
    return dict(midpoint=points, midpoint_quality=trial["quality_revision"], midpoint_at=plan["locked_at"])


def _depth(folder, pin, plan_path, plan_pin):
    from trading_system.depth_restore import restore

    restored = restore(folder, pin, plan_path, plan_pin)
    points = []
    for r in restored["rows"]:
        version = r["version"]
        status = r["status"]
        phase = "development" if version else "warmup"
        x = _blank(r["day"], phase, version if r["refit"] else None)
        x.update(version=version[:12] if version else None, through=r["through"],
                 issued=r["paired"], scored=r["scored"], unavailable=status.get("NO_QUOTE",0),
                 intervals=0, depth_gain=None, base_only=status.get("WITHOUT_ONLY",0),
                 train_days=r["train_days"], short=bool(status.get("SHORT_SESSION_EXCLUDED")))
        if r["daily"]:
            sides = r["daily"]["sides"]
            m, b = sides["model"], sides["zero"]
            diffs = r["daily"]["differences"]
            x.update(hits=m["correct"], votes=m["votes"], mae=m["mae_bps"], rmse=m["rmse_bps"],
                     zero_mae=b["mae_bps"], zero_rmse=b["rmse_bps"], intervals=m["interval_count"],
                     gain=diffs["zero"]["log_score"], depth_gain=diffs["without"]["log_score"])
            if x["intervals"]:
                x.update(p80=m["covered_80"], p90=m["covered_90"])
        points.append(x)
    return dict(depth=points, depth_at=restored["registered_at"])


def _filings(daily, packet_path, packet_pin, result_path, result_pin, calendar_path, calendar_pin):
    from datetime import datetime

    from trading_system.core import ET
    from trading_system.replay_filings import run

    # Recreate all counts from the signed-off private inputs. Never project
    # names, archive IDs, publication text, scores or per-company facts.
    snapshot = private_read(result_path, result_pin)
    sealed = decode(snapshot)
    n = len(sealed["days"])
    dates = decode(private_read(calendar_path, calendar_pin))["sessions"][-n:]
    result = run(private_read(packet_path, packet_pin), packet_pin=packet_pin, days=dates,
                 calendar_pin=sealed["calendar"], as_of=datetime.now(ET).isoformat())
    check(canonical(result) == snapshot and [r["day"] for r in result["days"]]
          == [r["day"] for r in daily[-n:]], "FILING_REPLAY_MISMATCH")
    total, rows = 0, []
    for row in result["days"]:
        clocks = [a["data"]["agent3"] for a in row["actions"] if a["type"] == "intake"]
        cycles = [a["data"] for a in row["actions"] if a["type"] == "cycle"]
        check(clocks and len(cycles) <= 1, "FILING_OVERLAY_CLOCK")
        first = sum(len(x["first_matches"]) for x in clocks)
        total += first
        rows.append(dict(day=row["day"], checks=len(clocks),
                         with_evidence=sum(bool(x["matches"]) for x in clocks),
                         new_facts=first, total_facts=total,
                         cycle_at=cycles[0]["at"] if cycles else None,
                         components=sum(v is not None for v in cycles[0]["t01_only"].values())
                         if cycles else None))
    check(total == result["unique_matches"], "FILING_OVERLAY_COUNT")
    return rows


def _snapshot(page, expected, *, has_risk=False):
    """Recover the exact, already approved anonymous UI data, never a mixed raw archive."""
    from html import unescape
    marker = b'<template id="replay-data">'
    check(page.count(marker) == 1, "REPLAY_TEMPLATE")
    payload, stop, _ = page.partition(marker)[2].partition(b"</template>")
    raw = unescape(payload.decode("utf8")).encode("utf8")
    check(stop and digest(raw) == expected, "REPLAY_TEMPLATE_HASH")
    value = decode(raw)
    check(canonical(value) == raw and value["schema"] == "HIST-03" and value["eligible"] is False
          and value["day_credit"] == 0 and ("risk" in value) is has_risk, "RISK_BASE")
    return value


def _risk_row(row, old):
    x, version = row["daily"], row["scale_version"]
    n = x["n"] if x else 0
    check(row["day"] == old["day"] and row["issued"] == old["issued"]+old["base_only"]
          and row["issued"] == n+row["missing"] and old["scored"] <= n <= old["scored"]+old["base_only"]
          and row["active"] == bool(version) and not (old["short"] and (version or n))
          and row["day_credit"] == 0 and row["eligible"] is False, "RISK_DAY")
    data = dict(day=row["day"], active=row["active"], issued=row["issued"], n=n,
                version=version[:12] if version else None, band_n=x["calibrated"] if x else 0)
    for key, title in (("old","old"), ("zero","zero"), ("matched_zero","same")):
        data["gain_"+title] = x["delta"][key] if x else None
    for method, key in (("absolute","abs"), ("scaled_at_issue","norm")):
        for q in ("80","90"):
            data[key+q] = x["intervals"][method][q]["hits"] if x else 0
        check(0 <= data[key+"80"] <= data[key+"90"] <= data["band_n"] <= n, "RISK_HITS")
    check(not n or row["active"] or data["gain_old"] == 0, "RISK_FALLBACK")
    return data


def risk_overlay(page, manifest, folder, pin, protocol, plan_pin):
    """Projection only. The caller first restores and independently pins the HIST-10 run."""
    from trading_system import replay_candidate, scale_replay, slot_scale

    value = _snapshot(page, manifest["projection_sha256"])
    plan = replay_candidate.read_locked(protocol, plan_pin)
    check(type(pin) is str and len(pin) == 64, "RISK_PIN")
    run = decode(private_read(folder/"summary.json", pin))
    check(plan["schema"] == run["schema"] == "HIST-10" and run["protocol"] == plan_pin
          and run["source"] == plan["source_review"] == manifest["depth_sha256"]
          and plan["prior_plan"] == manifest["depth_plan_sha256"]
          and canonical(plan["policy"]) == canonical(scale_replay.POLICY)
          and plan["dates"] == [r["day"] for r in value["depth"]]
          and run["eligible"] is run["orders"] is run["production_changed"] is False
          and run["day_credit"] == run["live_days"] == 0
          and set(run["months"]) == {d[:7] for d in plan["dates"]}, "RISK_BINDING")
    rows = []
    for m, proof in sorted(run["months"].items()):
        report = decode(private_read(folder/(m+".month.json"), proof))
        check(report["month"] == m and [r["day"] for r in report["rows"]]
              == [d for d in plan["dates"] if d[:7] == m], "RISK_MONTH")
        rows.extend(report["rows"])
    check(canonical(slot_scale.summary(rows)) == canonical(run["totals"]), "RISK_TOTAL")
    value["risk"] = [_risk_row(r,old) for r,old in zip(rows, value["depth"])]
    return canonical(value)


def _calendar_row(row):
    """Keep dates and anonymous paired differences only, including zero-denominator days."""
    from math import isfinite
    from statistics import fmean

    special = row["meeting"]
    issued = row["risk_issued"] if "risk_issued" in row else row["issued"]
    marks = row["grades"]
    check(type(issued) is int and type(special) is bool and len(marks) <= issued <= 6,
          "DESK_SCHEDULE_COUNT")
    def gain(part):
        return fmean(r["delta"] for r in part) if part else None
    check(all(type(r["lead"]) is int and r["lead"] in (0,2,4)
              and type(r["delta"]) in (int,float) and isfinite(r["delta"]) and (special or r["delta"]==0)
              for r in marks), "DESK_SCHEDULE_VALUE")
    before = [r for r in marks if r["lead"]]
    edge = [r for r in marks if not r["lead"]]
    check(all(sum(g["lead"]==m for g in marks)<=2 for m in (0,2,4)), "DESK_EVENT_SPLIT")
    return dict(day=row["day"],meeting=special,issued=issued,n=len(marks),gain=gain(marks),
                advance_n=len(before),advance_gain=gain(before),boundary_n=len(edge),boundary_gain=gain(edge))


def _earlier_row(row):
    from math import isfinite
    base = dict(day=row["day"],issued=row["routes"].get("PAIRED",0),
                base_only=row["routes"].get("WITHOUT_ONLY",0),scored=row["paired"],
                short=row["source_gap"]=="SHORT_SESSION_EXCLUDED")
    r = _risk_row(row,base)
    a = row["daily"]
    p = a["sides"]["model"] if a else {}
    offered = p.get("votes",0)
    hits = p.get("hits",0)
    abs_sum = p.get("abs_sum",0)
    zero = a["sides"]["zero"]["abs_sum"] if a else 0
    schedule = _calendar_row(row)
    check(type(hits) is type(offered) is int and 0<=hits<=offered<=r["n"]
          and all(type(x) in (int,float) and isfinite(x) and x>=0 for x in (abs_sum,zero))
          and (a is None or (r["n"]>0 and isfinite(p["log_score"])))
          and schedule["n"]<=r["n"] and schedule["issued"]<=r["issued"]
          and schedule["issued"]-schedule["n"]<=row["missing"]
          and not (row["source_gap"]=="NO_ARCHIVE" and r["issued"])
          and row["source_gap"] in (None,"NO_ARCHIVE","SHORT_SESSION_EXCLUDED","SOURCE_TRUNCATED")
          and type(row["train_days"]) is int and 0<=row["train_days"]<=252,
          "DESK_EARLY_SCOPE")
    return dict(day=row["day"],role=row["role"],model=row["model"][:12] if row["model"] else None,
                model_through=row["model_through"],refit=row["refit"],train_days=row["train_days"],
                source_gap=row["source_gap"],paired=row["paired"],risk=r,schedule=schedule,
                hits=hits,votes=offered,abs_sum=abs_sum,zero_abs_sum=zero,log_score=p.get("log_score"))


def _event_series(value, manifest, schedule):
    from trading_system import schedule_replay, schedule_reports
    folder, pin, protocol, plan_pin = schedule
    plan = schedule_replay._plan(protocol,plan_pin)
    run, _, rows = schedule_reports._load(private_dir(folder),pin)
    check(run["protocol"]==plan_pin and run["source"]==plan["source"]==manifest["risk_sha256"]
          and plan["previous"]==manifest["risk_plan_sha256"] and plan["earlier"]==manifest["depth_sha256"]
          and len(rows)==len(value["depth"])==len(value["risk"])==414, "DESK_SCHEDULE_PARENT")
    data = []
    for s, d, p in zip(rows,value["depth"],value["risk"]):
        check(p["day"]==d["day"]==s["day"] and (s["model"] or "")[:12]==(d["version"] or "")
              and (s["scale_version"] or "")[:12]==(p["version"] or "")
              and s["issued"]<=p["issued"] and len(s["grades"])<=p["n"]
              and s["issued"]-len(s["grades"])<=p["issued"]-p["n"]
              and d["short"]==(s["source_gap"]=="SHORT_SESSION_EXCLUDED"), "DESK_SCHEDULE_LINK")
        data.append(_calendar_row(s))
    return data


def _earlier_series(earlier):
    from trading_system import early_archive, early_replay, early_reports, replay_candidate
    root, pin, protocol, plan_pin = earlier
    private_dir(root)
    plan = replay_candidate.read_locked(protocol,plan_pin)
    early_archive._scope(plan)
    days = [s["session_date"] for s in early_archive.calendar(plan)]
    report = decode(private_read(root/"summary.json",pin))
    check(report["protocol"]==plan_pin and report["live_days"]==0 and report["production_changed"] is False,
          "DESK_EARLY_PROTOCOL")
    months = early_reports._load(root,pin)
    rows = [r for k in sorted(months) for r in months[k]["rows"]]
    check([r["day"] for r in rows]==days and len(rows)==report["nightly_reviews"]
          and canonical(report["warmup"])==canonical(early_replay._total(rows[:250]))
          and canonical(report["stress"])==canonical(early_replay._total(rows[250:])), "DESK_EARLY_TIME")
    return plan["registered_at"], [_earlier_row(r) for r in rows]


def historical_overlay(page, manifest, schedule, earlier):
    """The input template is an externally verified local release with a sealed scale card."""
    value = _snapshot(page,manifest["projection_sha256"],has_risk=True)
    check(manifest["schema"]==value["schema"] and manifest["day_credit"]==0
          and not {"early","early_at","schedule"}.intersection(value), "DESK_DUPLICATE")
    value["schedule"] = _event_series(value,manifest,schedule)
    value["early_at"],value["early"] = _earlier_series(earlier)
    check(value["early"][-1]["day"]<value["schedule"][0]["day"], "DESK_MIXED")
    return canonical(value)


def project(daily_folder, daily_pin, minute_folder, minute_pin, *, midpoint=None, depth=None,
            filings=None):
    """Use local pinned files only. Exclude prices, IDs, accounts and forecasts."""
    daily, trial = _files(daily_folder, daily_pin), _files(minute_folder, minute_pin)
    extra = {} if midpoint is None else _midpoint(*midpoint)
    if depth is not None:
        extra.update(_depth(*depth))
    track = _prepare(daily_folder, daily)
    if filings is not None:
        check(depth is not None and midpoint is not None, "FILING_OVERLAY_BASE")
        extra["filings"] = _filings(track, *filings)
    return canonical(dict(schema="HIST-03", run_at=daily["as_of"], eligible=False, day_credit=0,
                          daily=track, minute=_minutes(minute_folder, trial),
                          **extra))
