"""Replay a sealed, out-of-time historical experiment, never a business forecast."""
from __future__ import annotations

from datetime import date
from pathlib import Path
import re

from . import closed_training, desk_inputs, holdout_custody, live_book
from .core import SafeParser, canonical, check, decode, digest, instant
from .shadow_exchange import private_read, timestamp
from .trading_clock import calendar_rows


_VERSION = "HIST-01-OOT-1"
_LOCKED = dict(
    version=_VERSION, selection="NO_UPDATE_OR_RETUNE", membership="frozen_at_training",
    research_only=True, delivery=False, eligible=False, release=False, day_credit=0,
    baseline="zero_same_scale", label="raw_log_close_to_close_bps",
    losses=["mean_log_score_minus_zero_nats", "mae_bps", "rmse_bps"],
    weighting="all_frozen_targets_equal", require_full_daily_scope=True,
    raw_label_policy=("first verified same-snapshot pair per symbol after target close; "
                      "stable source and identity; check training boundary close against original; "
                      "freeze first complete panel; missing or disagreement stays unscored; "
                      "corrections versioned"),
    non_use=["production", "backdating", "advice", "shadow_credit", "inference_from_one_day",
             "substitute_benchmark"],
    at_lock="MISSING_PREVIOUS_CLOSE", conflict_policy="REFUSE_IF_REVISED_OR_CONFLICTING")


def _file(path, pin):
    check(isinstance(pin, str) and re.fullmatch(r"[a-f0-9]{64}", pin), "HOLDOUT_PIN")
    return decode(private_read(path, pin))


def _guard_time(lock, witness, seal, report, qa, now):
    rows = calendar_rows(date.fromisoformat(lock["training_through"]),
                         date.fromisoformat(lock["due"]),
                         available_at=lock["calendar_available_at"])
    days = [r for r in rows if r["open_at"]]
    check(canonical(rows) == canonical(lock["calendar"]) and len(days) == 3 and
          [r["session_date"] for r in days] ==
          [lock["training_through"], lock["boundary"], lock["due"]] and
          seal["calendar_start"] == days[1]["close_at"], "HOLDOUT_CALENDAR")
    check(instant(days[0]["close_at"]) <= instant(report["as_of"])
          <= instant(report["protocol"]["locked_at"]) <= instant(qa["checked_at"])
          <= instant(lock["frozen_at"]) <= instant(witness["stored_by"])
          <= instant(seal["witness_verified_at"]) < instant(days[1]["close_at"])
          and instant(seal["witness_verified_at"]) <= instant(now)
          and instant(lock["calendar_available_at"]) <= instant(lock["frozen_at"]),
          "HOLDOUT_TIME")
    return days


def _guard_lock(lock, witness, seal, report, qa):
    check(lock["version"] == witness["version"] == _VERSION
          and seal["status"] == "FROZEN_BEFORE_LABEL"
          and witness["precommit_sha256"] == seal["precommit_sha256"] == digest(canonical(lock))
          and seal["witness_sha256"] == digest(canonical(witness))
          and lock["qa_pin"] == digest(canonical(qa))
          and lock["daily_fit_pin"] == digest(canonical(report))
          and lock["protocol_sha256"] == report["protocol_sha256"]
          and lock["frozen_at"] == witness["locked_at"]
          and lock["training_through"] == seal["frozen_fit"] == report["latest_fit"]["through"]
          and lock["due"] == seal["awaiting"], "HOLDOUT_BINDING")
    check(qa["technical_go"] == "INTERNAL_RESEARCH_ONLY" and qa["approved_for_signals"] is False
          and qa["release"] == lock["tag"]
          and qa["reviewed_sha"] == lock["reviewed_sha"] == witness["reviewed"]
          and qa["merged"] == lock["merge_sha"] == witness["merged"]
          and all(re.fullmatch(r"[0-9a-f]{40}", qa[k]) for k in ("merged", "reviewed_sha")),
          "HOLDOUT_QA")
    check(all(obj["day_credit"] == 0 for obj in (witness, qa, report, seal))
          and seal["release"] is seal["eligible"] is report["eligible"] is report["released"] is False
          and canonical({k: lock[k] for k in _LOCKED}) == canonical(_LOCKED), "HOLDOUT_PURPOSE")
    model = report["latest_fit"]
    check(digest(canonical(model)) == lock["latest_fit_sha256"]
          and canonical(model) == canonical(lock["model"])
          and set(model["estimates"]) == set(report["protocol"]["classes"]), "HOLDOUT_MODEL")
    baseline = {s: dict(mean_bps=0., sigma_bps=m["sigma_bps"])
                for s, m in model["estimates"].items()}
    check(canonical(baseline) == canonical(lock["baseline_parameters"]), "HOLDOUT_ZERO")


def _prefix(rows, lock, protocol):
    """Bind both historical prefixes to one authenticated, current chain."""
    bound = lock["live_book_anchor"]
    n = bound["count"]
    check(type(n) is int and protocol["anchor"]["count"] <= n <= len(rows)
          and bound["head"] == digest(canonical(rows[n-1]))
          and instant(rows[n-1]["recorded_at"]) <= instant(lock["frozen_at"]),
          "HOLDOUT_PREFIX")
    source = closed_training._source(rows, protocol)
    check(not any(r["kind"] == "source_run" for r in rows[protocol["anchor"]["count"]:n]),
          "HOLDOUT_SOURCE_CHANGED")
    return source


def _evaluate(lock, prices, days, as_of):
    check(prices["boundary"] == lock["boundary"] and prices["target"] == lock["due"]
          and prices["training_end"] == lock["training_through"]
          and prices["as_of"] == as_of and prices["day_credit"] == 0
          and prices["eligible"] is False, "HOLDOUT_PRICES")
    keys = ("training_through", "boundary", "due")
    targets = set(lock["model"]["estimates"])
    universe = set(prices["rows"])
    check(targets and targets <= universe, "HOLDOUT_SCOPE")
    status = prices["status"]
    check(status in ("READY", "GAP", "CONFLICT")
          and prices["ready"] is (status == "READY"), "HOLDOUT_PRICE_STATUS")
    if status != "READY":
        check(prices["closes"] == {}, "HOLDOUT_PARTIAL")
        return dict(status=status, observations=0, metrics=None, labels={})
    check(instant(days[-1]["close_at"]) <= instant(as_of), "HOLDOUT_IMMATURE")
    closes = prices["closes"]
    check(set(closes) == universe and
          all(set(x) == {lock[k] for k in keys} for x in closes.values()), "HOLDOUT_MISSING")
    score = closed_training._score(lock["model"], closes, lock["boundary"], lock["due"])
    summary = dict(candidate=score["candidate"], zero=score["baseline"],
                   mean_log_score_minus_zero_nats=score["delta"])
    return dict(status="ONE_DAY_RESEARCH_ONLY", observations=len(targets),
                metrics=summary, labels=score["labels"])


def _bindings(inputs, pins):
    seal = _file(inputs.seal, pins["seal"])
    witness = _file(inputs.witness, seal["witness_sha256"])
    lock = _file(inputs.lock, seal["precommit_sha256"])
    qa = _file(inputs.qa, lock["qa_pin"])
    report = _file(inputs.training, lock["daily_fit_pin"])
    _guard_lock(lock, witness, seal, report, qa)
    return seal, witness, lock, qa, report


def _review(inputs, pins, at, previous=()):
    from .holdout_prices import audit_pair

    anchor = _file(inputs.anchor, pins["anchor"])
    seal, witness, lock, qa, report = _bindings(inputs, pins)
    days = _guard_time(lock, witness, seal, report, qa, at)
    rows = live_book.read(inputs.book, anchor=anchor)
    source = _prefix(rows, lock, report["protocol"])
    replay = closed_training.fit(book=inputs.book, anchor=anchor, pre_path=inputs.protocol,
                                 pre_pin=lock["protocol_sha256"], plan_path=inputs.plan,
                                 history_root=inputs.history)
    check(canonical(replay) == canonical(report), "HOLDOUT_REPLAY")
    pre = report["protocol"]
    plan = desk_inputs.load_plan(inputs.plan, pre["plan_pin"], pre["locked_at"])
    params = source["params"]
    pair = audit_pair(plan["prices"], params=params, expected=source["results"],
                      boundary=lock["boundary"], target=lock["due"], as_of=at)
    check(set(pair["rows"]) == set(params["history_ids"])
          and set(params["sectors"]) == set(lock["model"]["estimates"])
          and pair["panel_sha256"] == report["panel_sha256"]
          and pair["close_at"] == {r["session_date"]: r["close_at"] for r in days},
          "HOLDOUT_PANEL")
    holdout_custody.known_receipts(pair, rows, previous)
    result = _evaluate(lock, pair, days, at)
    check(instant(at) <= instant(timestamp()), "HOLDOUT_CLOCK")
    return dict(result, version=_VERSION, seal_sha256=pins["seal"], checked_as_of=at,
                witness_verified_at=seal["witness_verified_at"], at_lock=lock["at_lock"],
                boundary=lock["boundary"], target=lock["due"], model_sha256=lock["latest_fit_sha256"],
                reviewed_training=qa["reviewed_sha"], audit=pair, raw_only=True,
                point_in_time=False, released=False, eligible=False, day_credit=0)


def main():
    import sys

    parser = SafeParser(description=__doc__)
    for key in ("book", "anchor", "protocol", "plan", "history", "training", "qa",
                "lock", "witness", "seal"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--verify", type=Path, help="Existing private result to replay")
    args = parser.parse_args()
    try:
        def pin():
            value = sys.stdin.readline(67).strip()
            check(re.fullmatch(r"[a-f0-9]{64}", value), "HOLDOUT_PIN")
            return value
        pins = dict(anchor=pin(), seal=pin())
        folder, witness = args.seal.parent, args.witness.parent
        if args.verify is not None:
            old = _file(args.verify, pin())
            at = old["checked_as_of"]
            check(instant(at) <= instant(timestamp()), "HOLDOUT_FUTURE")
            previous = []
            if "custody_pin" in old:
                _, previous = holdout_custody._load(
                    folder, witness, pins["seal"], old["custody_pin"], current=False)
            else:
                # Only the original, unscored gap predates custody registration.
                check(old["status"] == "GAP" and old["metrics"] is None
                      and instant(at) < instant(old["audit"]["close_at"][old["target"]]),
                      "HOLDOUT_LEGACY")
            result = _review(args, pins, at, previous)
            if "custody_pin" in old:
                result["custody_pin"] = old["custody_pin"]
            check(canonical(result) == canonical(old), "HOLDOUT_VERIFY")
            print("VERIFIED", result["status"], "NO_CREDIT")
        else:
            check(folder == args.lock.parent, "HOLDOUT_DIRECTORY")
            custody_pin = pin()
            with holdout_custody.locked(folder, witness, pins["seal"], custody_pin) as state:
                index, previous = state
                result = _review(args, pins, timestamp(), previous)
                result["custody_pin"] = custody_pin
                output, head = holdout_custody.archive(folder, witness, custody_pin, index, result)
            print(result["status"], output, head)
        return 0
    except (ValueError, TypeError, ArithmeticError, KeyError, AttributeError, IndexError, OSError):
        print("HOLDOUT_BLOCKED", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
