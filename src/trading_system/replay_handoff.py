"""Read-only replay acceptance and research restart. No publication or trade path."""
from __future__ import annotations

from fractions import Fraction
from statistics import fmean

from . import close_receipts, forward_session, holdout_custody, live_book, minute_replay
from . import replay_session, training
from .core import canonical, check, decode, digest, instant
from .monitoring import adjusted_q
from .shadow_exchange import private_read


def _paired(rows):
    """Day clusters, never count overlapping six-minute slots as independent trials."""
    valid = [r for r in rows if r["scored"]]
    changes = [(r["day"], r["metrics"]["mean_daily_log_gain_nats"]) for r in rows]
    test = training.day_test({d: (v,) for d, v in changes}, aggregation="mean",
                             alternative="greater")
    windows = []
    for i in range(len(changes)):
        result = training.shadow_deterioration(changes[:i+1])
        if result["shadow_alert"]:
            windows.append(changes[i][0])
    return dict(daily_log_score_comparison=test, s39_review_days=windows,
                mean_of_daily_rmse_bps={side: fmean(r["metrics"][side]["rmse_bps"] for r in valid)
                                         for side in ("model", "zero")} if valid else None)


def _diagnostics(daily, minute):
    tracks = dict(daily_train=[r for r in daily["days"] if r["phase"] == "development"],
                  daily_frozen=[r for r in daily["days"] if r["phase"] == "frozen"],
                  minute_train=minute["days"], minute_frozen=minute["frozen_evaluation"]["days"])
    results = {k: _paired(rows) for k, rows in tracks.items()}
    if all(v["daily_log_score_comparison"]["status"] == "MEASURED" for v in results.values()):
        ps = {k: r["daily_log_score_comparison"]["p_raw"] for k, r in results.items()}
        q = adjusted_q(list(results), ps, method="BY")
        for key, value in q.items():
            results[key]["q_by_four_exploratory"] = value
    return results


def _close(args, plan, seals, confirmation, close_path):
    signed = forward_session.verified_seal(seals, confirmation=confirmation, book=args["book"])
    check(confirmation["anchor"] == plan["anchor"] and confirmation["in_time"] is True
          and confirmation["kind"] == "close_receipt"
          and instant(confirmation["synced_at"]) <= instant(plan["as_of"]), "REPLAY_CLOSE_SEAL")
    audit = signed["data"]["audit"]
    original = close_receipts.audit_close(
        close_path, pin=audit["plan_pin"], calendar_available_at=audit["calendar_available_at"],
        observed_at=audit["observed_at"])
    check(canonical(original) == canonical(audit), "REPLAY_CLOSE_ORIGIN")
    return audit


def _minute_boundary(plan, minute, minute_output):
    warm = minute["warmup_days"]
    dev = minute["days"]
    gap = minute["embargo_days"]
    frozen = minute["frozen_evaluation"]["days"]
    check([len(warm), 1, len(dev), 1, len(frozen)] == plan["minute_days"]
          and len(gap) == 2 and minute["frozen_days"] == [r["day"] for r in frozen]
          and warm[-1] < gap[0] < dev[0]["day"] <= dev[-1]["day"] < gap[1] < frozen[0]["day"]
          and all(r["version"] == minute["final_version"] and r["updated_version"] is None
                  and r["added_rows"] == 0 for r in frozen), "REPLAY_MINUTE_FENCE")
    protocol = decode(private_read(minute_output/"protocol.json", minute["protocol_sha256"]))
    check(protocol["archive_pin"] == plan["archive_pin"] and protocol["slot_minutes"] == 2
          and protocol["target"] == "return_6min_bps", "REPLAY_MINUTE_INPUT")
    tail = decode(private_read(minute_output/(dev[-1]["day"]+".review.json"), dev[-1]["review_sha256"]))
    last = tail["update"]
    check(last["version"] == minute["final_version"] == digest(canonical(last["model"]))
          and last["through"] == dev[-1]["day"], "REPLAY_MINUTE_MODEL")
    return last


def audit(*, daily_args, daily_pin, minute_archive, minute_output, minute_pin, seals,
          confirmation, close_path, witness, custody_pin):
    """Recompute both experiments and the reserved evidence before exporting state."""
    args = daily_args
    plan = decode(private_read(args["protocol"], args["protocol_pin"]))
    reserve = decode(private_read(args["reservation"], plan["reserve_sha256"]))
    check(all(type(pin) is str and len(pin) == 64 for pin in (daily_pin, minute_pin)),
          "REPLAY_EXPECTED")
    held = (args["reservation"].parent, witness, plan["reserve_sha256"], custody_pin)
    holdout_custody._load(*held, current=True)
    audit_close = _close(args, plan, seals, confirmation, close_path)
    daily = replay_session.replay(**args, verify=True)
    check(digest(canonical(daily)) == daily_pin, "REPLAY_DAILY_OUTPUT")
    state = decode(private_read(args["output"]/"training-state.json", daily["state_sha256"]))
    check(set(audit_close["rows"]) == set(state["frame"]) and
          state["version"] == daily["final_version"] and state["through"] == plan["final_update"]
          and state["effective_from"] == plan["frozen_first"], "REPLAY_DAILY_STATE")
    minute = minute_replay.replay(minute_archive, plan["archive_pin"], minute_output, verify=True)
    check(digest(canonical(minute)) == minute_pin, "REPLAY_MINUTE_OUTPUT")
    last = _minute_boundary(plan, minute, minute_output)
    holdout_custody._load(*held, current=True)
    live_book.read(args["book"], anchor=args["anchor"])
    return dict(schema="HIST-03-HANDOFF", mode="research_only", eligible=False, released=False,
                day_credit=0, orders=False, archive_pin=plan["archive_pin"],
                protocol_sha256=args["protocol_pin"], daily_sha256=daily_pin, minute_sha256=minute_pin,
                daily_state_sha256=daily["state_sha256"], minute_state=last,
                daily_version=state["version"], daily_through=state["through"],
                original_close=plan["anchor"], reserved_through=reserve["awaiting"],
                reserve_sha256=plan["reserve_sha256"], reviewed_as_of=plan["as_of"],
                diagnostic=_diagnostics(daily, minute),
                limits=["RESEARCH_ONLY", "NO_INTRADAY_UNIVERSE_MATCH", "NO_CURRENT_MINUTE_FEED",
                        "EXCLUDE_FROZEN_AND_RESERVED_LABELS", "NO_REALTIME_CREDIT"])


def restore(path, pin, daily_output):
    """Load previously verified private weights and the exact rolling update state.

    The archived intraday weights are restricted to the archive. Never substitute
    a different market, adjusted tape or trading universe at restart.
    """
    check(type(pin) is str and len(pin) == 64, "RESTART_PIN")
    checkpoint = decode(private_read(path, pin))
    check(checkpoint["schema"] == "HIST-03-HANDOFF" and checkpoint["mode"] == "research_only"
          and checkpoint["day_credit"] == 0 and checkpoint["orders"] is checkpoint["eligible"]
          is checkpoint["released"] is False, "RESTART_PURPOSE")
    state = decode(private_read(daily_output/"training-state.json", checkpoint["daily_state_sha256"]))
    minute = checkpoint["minute_state"]
    latest = state["queued"][-1]
    check(digest(canonical(minute["model"])) == minute["version"]
          and digest(canonical(latest["model"])) == latest["version"] == state["version"]
          == checkpoint["daily_version"] and state["through"] == checkpoint["daily_through"]
          and state["queued"][-2]["version"] == latest["parent"]
          and state["eligible"] is state["orders"] is False and state["day_credit"] == 0,
          "RESTART_STATE")
    for v in state["aci"].values():
        v["rates"] = {int(k): Fraction(x) for k, x in v["rates"].items()}
        v["clipped"] = {int(k): x for k, x in v["clipped"].items()}
    return dict(daily=state, minute=minute, reserved_through=checkpoint["reserved_through"],
                eligible=False, orders=False, day_credit=0)
