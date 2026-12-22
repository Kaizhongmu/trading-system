"""HIST-01. Offline, retrospective rolling-origin training on closed sessions only."""
from __future__ import annotations

from datetime import date
from math import sqrt
from pathlib import Path
from statistics import fmean

from . import daily_history, desk_inputs, history_panel, live_book
from .calibration import log_score
from .core import SafeParser, canonical, check, decode, digest, instant
from .hierarchical import fit_daily
from .observations import log_bps
from .segment_baseline import _pool
from .shadow_exchange import private_read, store_new, timestamp
from .trading_clock import calendar_rows

_PROTOCOL = dict(version="HIST-01", daily_model="R04-raw-close-pooled-mean-and-scale",
                 target="close_to_close", lookback=21, local_window=7, purge=True,
                 embargo=1, validation=60, report_every=10, prior_score_multiplier=1,
                 baseline="zero_same_scale",
                 metrics=["daily_mean_log_score_delta", "daily_mae_bps", "daily_rmse_bps"],
                 membership="retrospective_only", refit="walk_forward_t_minus_2",
                 selection="NO_TUNING", day_credit=0, release=False)


def _model(closes, groups, market, sectors, window, close_times, as_of):
    """Use only this window, no target-day market, sector or realized covariates."""
    check(len(window) == 22, "TRAIN_WINDOW")
    changes = {s: tuple(log_bps(closes[s][a], closes[s][b])
                        for a, b in zip(window, window[1:])) for s in groups}
    models = {}
    for s in sorted(groups):
        peers = tuple(sorted(p for p in groups if p != s and groups[p] == groups[s]))
        result = fit_daily(closes, instrument_id=s, peers=peers, market=market,
                           sector=sectors[s], dates=window, as_of=as_of,
                           close_times=close_times, adjusted=False)
        check(result["mean_bps"] is not None, "NO_CLOSED_FIT")
        scale = _pool(tuple(changes[p] for p in peers), changes[s][-7:], 1, scale=True)
        check(scale is not None and scale[0]["estimate"] > 0, "NO_CLOSED_SCALE")
        models[s] = dict(mean_bps=result["mean_bps"], sigma_bps=scale[0]["estimate"],
                         mean_weight=result["weight"], scale_weight=scale[1]["weight"],
                         peer_beta_market=result["beta_market"],
                         peer_beta_sector=result["beta_sector"],
                         peer_count=len(peers), warnings=result["warnings"])
    return dict(start=window[0], through=window[-1], estimates=models)


def _score(model, closes, previous, day):
    labels = {}
    for s, m in model["estimates"].items():
        actual = log_bps(closes[s][previous], closes[s][day])
        sigma = m["sigma_bps"]
        candidate = log_score(actual, m["mean_bps"], sigma)
        baseline = log_score(actual, 0., sigma)
        labels[s] = dict(actual_bps=actual, error_bps=actual - m["mean_bps"],
                         candidate=candidate, baseline=baseline, delta=candidate - baseline)
    values = tuple(labels.values())

    def loss(key):
        errors = [v[key] for v in values]
        return dict(mae_bps=fmean(map(abs, errors)), rmse_bps=sqrt(fmean(e * e for e in errors)))

    return dict(day=day, embargo=previous, model=model, labels=labels,
                candidate=loss("error_bps"), baseline=loss("actual_bps"),
                delta=fmean(v["delta"] for v in values))


def _summary(rows):
    def side(key):
        return dict(daily_mae_bps=fmean(r[key]["mae_bps"] for r in rows),
                    daily_rmse_bps=fmean(r[key]["rmse_bps"] for r in rows))

    return dict(start=rows[0]["day"], end=rows[-1]["day"], days=len(rows),
                observations=sum(len(r["labels"]) for r in rows),
                daily_mean_log_score_delta=fmean(r["delta"] for r in rows),
                positive_days=sum(r["delta"] > 0 for r in rows),
                candidate=side("candidate"), baseline=side("baseline"))


def _train(closes, groups, market, sectors, sessions, as_of):
    dates = [r["session_date"] for r in sessions]
    times = {r["session_date"]: r["close_at"] for r in sessions}
    check(dates == sorted(set(dates)) and len(dates) >= 85, "TRAIN_SESSIONS")
    check(all(instant(t) <= instant(as_of) for t in times.values()), "UNFINISHED_SESSION")
    check(groups and set(groups) == set(sectors) and
          all(sorted(x) == dates for x in closes.values()), "TRAIN_PANEL")

    def fit(window):
        return _model(closes, groups, market, sectors, window, times, as_of)

    def evaluate(first, stop):
        rows = []
        for i in range(first, stop):
            # The last return used ends at i-2. Prices at the label boundary i-1
            # only enter scoring. Earlier evaluation dates mature for later refits.
            model = fit(dates[i-23:i-1])
            rows.append(_score(model, closes, dates[i-1], dates[i]))
        return rows

    split = len(dates) - 60
    development = evaluate(23, split - 1)
    validation = evaluate(split, len(dates))
    return dict(sessions=len(dates), warmup=dates[:23], gap=dates[split-1],
                development=_summary(development), validation=_summary(validation),
                folds=[_summary(validation[i:i+10]) for i in range(0, 60, 10)],
                development_rows=development, validation_rows=validation,
                latest_fit=fit(dates[-22:]), adjusted=False, point_in_time=False,
                eligible=False, production_changed=False, released=False, day_credit=0,
                limits=["RAW_CLOSE", "RETROSPECTIVE_MEMBERSHIP", "NO_VINTAGES",
                        "NO_SEGMENT_SPLIT", "NO_COSTS", "NO_PROMOTION_TEST"])


def _source(rows, pre):
    static = {k: v for k, v in pre.items() if k not in
              ("anchor", "locked_at", "plan_pin", "history_reference", "classes")}
    check(canonical(static) == canonical(_PROTOCOL), "TRAIN_PROTOCOL")
    bound = pre["anchor"]
    n = bound["count"]
    check(type(n) is int and 1 <= n <= len(rows) and
          bound["head"] == digest(canonical(rows[n-1])), "TRAIN_ANCHOR")
    locked = instant(pre["locked_at"])
    check(instant(rows[n-1]["recorded_at"]) <= locked <= instant(timestamp()), "TRAIN_CLOCK")
    source = next((r for r in reversed(rows[:n]) if r["kind"] == "source_run"), None)
    check(source and digest(canonical(source)) == pre["history_reference"], "TRAIN_REFERENCE")
    return source["data"]


def _panel(*, book, anchor, pre_path: Path, pre_pin, plan_path: Path, history_root: Path):
    """Verify the full book, then reproduce the prefix frozen before the experiment."""
    check(type(pre_pin) is str and len(pre_pin) == 64, "TRAIN_PIN")
    pre = decode(private_read(pre_path, pre_pin))
    data = _source(live_book.read(book, anchor=anchor), pre)
    params = data["params"]
    info = desk_inputs.load_plan(plan_path, pre["plan_pin"], pre["locked_at"])
    plan, groups = info["plan"], info["groups"]
    check(pre["classes"] == groups and params["market"] == plan["market"]
          and params["comparators"] == plan["comparators"]
          and params["sectors"] == {s: plan["sector"][c] for s, c in groups.items()},
          "TRAIN_MEMBERS")
    cutoff = instant(params["as_of"])
    check(cutoff <= instant(pre["locked_at"]), "TRAIN_AFTER_LOCK")
    panel = history_panel.audit_history_panel(history_root, info["prices"], **params)
    check(canonical(panel) == canonical(data["results"]) and not panel["eligible"]
          and not panel["adjusted"] and not panel["point_in_time"], "TRAIN_SOURCE")
    common = panel["common"]
    calendar = calendar_rows(date.fromisoformat(common["start"]), date.fromisoformat(common["end"]),
                             available_at=params["calendar_available_at"])
    sessions = [r for r in calendar if r["open_at"]]
    dates = [r["session_date"] for r in sessions]
    check(len(dates) == common["sessions"] == common["history_count"]
          and set(common["mask"]) <= {"1", "2"} and common["matched_count"] > 0
          and calendar[0]["calendar_version"] == common["calendar_version"], "TRAIN_CALENDAR")
    bars = {}
    for s, rid in sorted(params["history_ids"].items()):
        report = panel["symbols"][s]
        check(not report["issues"] and report["matched"] == report["overlap"] > 0,
              "TRAIN_MISMATCH")
        item = daily_history.load_history(history_root, rid, as_of=params["as_of"])
        check(item["sha256"] == report["history"]["sha256"] and item["symbol"] == s
              and [b["date"] for b in item["bars"]] == dates, "TRAIN_RECEIPT")
        bars[s] = {b["date"]: b for b in item["bars"]}
    return pre, params, panel, groups, sessions, bars


def fit(*, book, anchor, pre_path: Path, pre_pin, plan_path: Path, history_root: Path):
    """Run the original experiment with its original window and evaluation rules."""
    pre, params, panel, groups, sessions, bars = _panel(
        book=book, anchor=anchor, pre_path=pre_path, pre_pin=pre_pin,
        plan_path=plan_path, history_root=history_root)
    common = panel["common"]
    closes = {s: {d: b["close"] for d, b in rows.items()} for s, rows in bars.items()}
    result = _train(closes, groups, params["market"], params["sectors"], sessions, params["as_of"])
    return dict(result, protocol=pre, protocol_sha256=pre_pin, as_of=params["as_of"],
                calendar_version=common["calendar_version"], panel_sha256=digest(canonical(panel)))


def main():
    import sys

    parser = SafeParser(description=__doc__)
    for name in ("book", "anchor", "protocol", "plan", "history", "report"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    try:
        def pin():
            value = sys.stdin.readline(67).strip()
            check(len(value) == 64 and all(c in "0123456789abcdef" for c in value),
                  "TRAIN_PIN")
            return value

        anchor = decode(private_read(args.anchor, pin()))
        protocol_pin = pin()
        expected = private_read(args.report, pin()) if args.verify else None
        raw = canonical(fit(book=args.book, anchor=anchor, pre_path=args.protocol,
                            pre_pin=protocol_pin, plan_path=args.plan, history_root=args.history))
        if args.verify:
            check(expected == raw, "TRAIN_REPLAY")
            print("VERIFIED RETROSPECTIVE NO_CREDIT")
        else:
            print(store_new(args.report, raw))
        return 0
    except (KeyError, TypeError, ValueError, IndexError, AttributeError, ArithmeticError, OSError):
        print("CLOSED_FIT_BLOCKED", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
