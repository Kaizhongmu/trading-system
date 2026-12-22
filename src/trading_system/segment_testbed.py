"""HIST-02, descriptive raw-price research on the already inspected HIST-01 dates."""
from __future__ import annotations

from datetime import date
from math import isclose, sqrt
from pathlib import Path
from statistics import fmean

from . import closed_training, daily_history
from .calibration import log_score
from .core import SafeParser, canonical, check, decode, digest, instant
from .live_book import read
from .observations import log_bps
from .segment_research import fit_window
from .shadow_exchange import private_read, store_new, timestamp
from .trading_clock import calendar_rows

_SPEC = dict(version="HIST-02", reference_experiment="HIST-01", purpose="RAW_R04_SEGMENTS_ONLY",
             basis="raw_unadjusted", fit_ends="t_minus_2", training_returns=21, recent=7,
             individual_score_multiplier=1, peer_beta="overnight_centered_joint",
             exclude_self=True, estimate_phi=False, overnight_target="ex_post_residual_only",
             intraday_target="open_to_close", factor_at_prediction="none",
             sigma="overnight_residual_only",
             controls=["zero_with_same_residual_scale", "zero_intraday_mean"],
             metrics=["daily_mae_bps", "daily_rmse_bps", "residual_only_log_gain_nats"],
             period="same_last_60_reused_exploratory", tuning="NONE",
             eligibility=False, day_credit=0, delivery=False, change_holdout=False)
_KEYS = ("residual_on", "intraday")


def _one(bars, groups, market, sectors, dates, i, calendar_available_at):
    check(23 <= i < len(dates), "SEGMENT_WINDOW")
    window = dates[i-23:i-1]
    # Fit first. Realized ETF moves are only part of the ex-post label below.
    models = fit_window(bars, groups, market, sectors, window,
                        calendar_available_at=calendar_available_at)
    previous, day = dates[i-1:i+1]
    labels = _labels(bars, market, sectors, previous, day, models)
    return dict(first=window[0], through=window[-1], embargo=previous, day=day,
                parameters=models, labels=labels)


def _labels(bars, market, sectors, previous, day, models):
    """Do not call until both the forecast and the target close are fixed."""
    def gap(symbol):
        return log_bps(bars[symbol][previous]["close"], bars[symbol][day]["open"])

    labels = {}
    for s, m in models.items():
        o, c = bars[s][day]["open"], bars[s][day]["close"]
        on = gap(s)
        intra = log_bps(o, c)
        check(isclose(on + intra, log_bps(bars[s][previous]["close"], c),
                      rel_tol=0, abs_tol=1e-8), "SEGMENT_IDENTITY")
        market_on, sector_on = gap(market), gap(sectors[s])
        residual = on - m["beta_market"] * market_on - m["beta_sector"] * sector_on
        sigma = m["sigma_on_bps"]
        delta = log_score(residual, m["alpha_on_bps"], sigma) - log_score(residual, 0., sigma)
        labels[s] = dict(raw_on=on, market_on=market_on, sector_on=sector_on,
                         residual_on=residual, intraday=intra,
                         residual_on_error=residual - m["alpha_on_bps"],
                         intraday_error=intra - m["alpha_id_bps"], residual_log_gain=delta)
    return labels


def _loss(labels, key):
    v = [x[key] for x in labels.values()]
    return fmean(map(abs, v)), sqrt(fmean(e * e for e in v))


def _summary(rows):
    def loss(key):
        daily = [_loss(r["labels"], key) for r in rows]
        return dict(daily_mae_bps=fmean(v[0] for v in daily),
                    daily_rmse_bps=fmean(v[1] for v in daily))

    result = {k: dict(shrunk=loss(k+"_error"), zero=loss(k)) for k in _KEYS}
    deltas = [fmean(l["residual_log_gain"] for l in r["labels"].values()) for r in rows]
    result["residual_on"].update(daily_mean_log_gain_nats=fmean(deltas),
                                 days_log_gain_positive=sum(d > 0 for d in deltas))
    return dict(result, first=rows[0]["day"], last=rows[-1]["day"], days=len(rows),
                observations=sum(len(r["labels"]) for r in rows))


def _read(path, pin):
    check(type(pin) is str and len(pin) == 64, "SEGMENT_PIN")
    return decode(private_read(path, pin))


def _protocol(args, experiment_pin, now):
    spec = _read(args.experiment, experiment_pin)
    keys = ("at", "report_pin", "reference_qa_pin", "reference_merge", "protocol_sha256",
            "holdout_seal", "reference_dates", "source_panel")
    check(canonical({k: v for k, v in spec.items() if k not in keys}) == canonical(_SPEC),
          "SEGMENT_PROTOCOL")
    report = _read(args.training, spec["report_pin"])
    check(report["protocol_sha256"] == spec["protocol_sha256"]
          and report["panel_sha256"] == spec["source_panel"]
          and [r["day"] for r in report["validation_rows"]] == spec["reference_dates"],
          "SEGMENT_PREVIOUS")
    qa = _read(args.qa, spec["reference_qa_pin"])
    check(qa["merged"] == spec["reference_merge"]
          and qa["technical_go"] == "INTERNAL_RESEARCH_ONLY"
          and qa["approved_for_signals"] is False, "SEGMENT_TECHNICAL")
    seal = _read(args.seal, spec["holdout_seal"])
    locked = _read(args.lock, seal["precommit_sha256"])
    check(locked["daily_fit_pin"] == spec["report_pin"]
          and canonical(locked["model"]) == canonical(report["latest_fit"])
          and locked["qa_pin"] == spec["reference_qa_pin"]
          and locked["protocol_sha256"] == spec["protocol_sha256"]
          and report["latest_fit"]["through"] == seal["frozen_fit"] == spec["reference_dates"][-1]
          and instant(report["protocol"]["locked_at"]) <= instant(qa["checked_at"])
          <= instant(locked["frozen_at"]) <= instant(seal["witness_verified_at"])
          < instant(seal["calendar_start"]) <= instant(spec["at"]) <= instant(now),
          "SEGMENT_LOCK")
    return spec, report


def evaluate(args, *, anchor_pin, experiment_pin):
    at = timestamp()
    spec, report = _protocol(args, experiment_pin, at)
    anchor = _read(args.anchor, anchor_pin)
    replay = closed_training.fit(book=args.book, anchor=anchor, pre_path=args.protocol,
                                 pre_pin=spec["protocol_sha256"], plan_path=args.plan,
                                 history_root=args.history)
    check(canonical(report) == canonical(replay), "SEGMENT_REPLAY")
    source = closed_training._source(read(args.book, anchor=anchor), report["protocol"])
    panel, params = source["results"], source["params"]
    available = params["calendar_available_at"]
    common = panel["common"]
    calendar = calendar_rows(date.fromisoformat(common["start"]), date.fromisoformat(common["end"]),
                             available_at=available)
    sessions = [r for r in calendar if r["open_at"]]
    dates = [r["session_date"] for r in sessions]
    check(dates[-60:] == spec["reference_dates"] and len(dates) == report["sessions"]
          and all(instant(r["close_at"]) <= instant(params["as_of"]) <= instant(spec["at"])
                  for r in sessions), "SEGMENT_CUTOFF")
    bars = {}
    for s, rid in sorted(params["history_ids"].items()):
        item = daily_history.load_history(args.history, rid, as_of=params["as_of"])
        check(item["symbol"] == s and item["sha256"] == panel["symbols"][s]["history"]["sha256"]
              and item["adjusted"] is False and item["adjustment"] == "raw"
              and [b["date"] for b in item["bars"]] == dates, "SEGMENT_SOURCE")
        bars[s] = {b["date"]: b for b in item["bars"]}
    groups = report["protocol"]["classes"]
    market, sectors = params["market"], params["sectors"]
    rows = [_one(bars, groups, market, sectors, dates, i, available)
            for i in range(len(dates)-60, len(dates))]
    latest = fit_window(bars, groups, market, sectors, dates[-22:], calendar_available_at=available)
    for r, old in zip(rows, report["validation_rows"]):
        check(r["through"] == old["model"]["through"] and r["embargo"] == old["embargo"]
              and r["day"] == old["day"] and set(r["labels"]) == set(old["labels"])
              and all(isclose(l["raw_on"] + l["intraday"], old["labels"][s]["actual_bps"],
                              rel_tol=0, abs_tol=1e-8) for s, l in r["labels"].items()),
              "SEGMENT_OLD_LABEL")
    return dict(version=_SPEC["version"], protocol_sha256=experiment_pin, protocol=spec,
                history_cutoff=params["as_of"], latest_through=dates[-1], latest=latest,
                rows=rows, overview=_summary(rows),
                folds=[_summary(rows[i:i+10]) for i in range(0, len(rows), 10)],
                adjusted=False, point_in_time=False, eligible=False, released=False,
                day_credit=0, independent_holdout=False, production_changed=False,
                limits=["RAW_ONLY", "RETROSPECTIVE_SCOPE", "REUSED_DATES", "ETF_PROXIES",
                        "EX_POST_RESIDUAL_NOT_TOTAL", "NO_INTRADAY_SIGMA", "NO_HAR",
                        "NO_COSTS", "NO_SIGNIFICANCE_OR_SELECTION"])


def main():
    import sys

    parser = SafeParser(description=__doc__)
    for k in ("book", "anchor", "protocol", "plan", "history", "training",
              "qa", "seal", "lock", "experiment", "output"):
        parser.add_argument(k, type=Path)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    try:
        anchor_pin, experiment_pin = [sys.stdin.readline(67).strip() for _ in range(2)]
        expected = _read(args.output, sys.stdin.readline(67).strip()) if args.verify else None
        raw = canonical(evaluate(args, anchor_pin=anchor_pin, experiment_pin=experiment_pin))
        if args.verify:
            check(canonical(expected) == raw, "SEGMENT_VERIFICATION")
            print("VERIFIED DESCRIPTIVE NO_CREDIT")
        else:
            print(store_new(args.output, raw))
        return 0
    except (KeyError, AttributeError, IndexError, OSError, ValueError, TypeError, ArithmeticError):
        print("SEGMENT_RESEARCH_BLOCKED", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
