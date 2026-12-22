"""Allow-listed, anonymous local projection of two independently pinned replays."""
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


def project(daily_folder, daily_pin, minute_folder, minute_pin):
    """Use local pinned files only. Exclude prices, IDs, accounts and forecasts."""
    daily, trial = _files(daily_folder, daily_pin), _files(minute_folder, minute_pin)
    return canonical(dict(schema="HIST-03", run_at=daily["as_of"], eligible=False, day_credit=0,
                          daily=_prepare(daily_folder, daily), minute=_minutes(minute_folder, trial)))
