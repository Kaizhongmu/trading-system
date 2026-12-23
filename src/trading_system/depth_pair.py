"""HIST-07 model and calibration. No live route, retrospective inputs only."""
from __future__ import annotations

from math import fsum

from . import history_fit, midquote_fit, minute_replay, replay_candidate, replay_controls
from . import replay_session, seasonality, training
from .core import ET, canonical, check, digest, instant
from .slots import HORIZON
from .depth_archive import NAME, POLICY
from .observations import log_bps

SIDES = ("model", "without", "zero")


def training_days(dates, batches, index):
    """Exactly T-253 through T-2, not 252 complete dates padded across gaps."""
    stop = max(0, index-1)
    return tuple(d for d in dates[max(0, stop-POLICY["train_sessions"]):stop] if batches.get(d))


def fit_pair(sessions, index, selected, batches, extra, previous):
    """Use the existing Training partition and estimator for the common four columns."""
    dates = [s["session_date"] for s in sessions]
    check(selected == training_days(dates, batches, index)
          and len(selected) >= history_fit._MIN_DAYS, "QUEUE_TRAINING")
    rows = [r for d in selected for r in batches[d]]
    check(all(r[0] == d for d in selected for r in batches[d]), "QUEUE_TRAIN_DAY")
    base, terms = minute_replay._fit_window(rows, sessions, index-2)
    base["features"] = list(midquote_fit._NAMES)
    values = [extra[d][end] for d, end, _, _, _ in rows]
    check(all(-1 <= x <= 1 for x in values), "QUEUE_FLAG")
    _, model = replay_candidate._extend(rows, base, values, NAME, binary=True, terms=terms)
    payload = dict(model=model, without=base, zero=[0., base["zero_sigma_bps"]])
    return dict(models=payload, version=digest(canonical(payload)), fit_rows=len(rows),
                fit_days=len(selected), selection=digest(canonical(selected)),
                window_start=dates[max(0, index-253)], through=selected[-1],
                embargo=dates[index-1], first_use=dates[index], parent=previous)


def new_errors():
    return {name: {} for name in SIDES}


def _stream(errors, name, step):
    return errors[name].setdefault(str(step), dict(errors=[], rates=replay_session._rates(),
                                                  clipped={80: 0, 90: 0}))


def _band(errors, name, step, mean, settings):
    return replay_session._intervals(_stream(errors, name, step), mean, settings)


def settle(errors, scores, settings):
    for step, result in scores.items():
        check(set(result) == set(SIDES), "QUEUE_ALIGNMENT")
        for name, label in result.items():
            replay_session._feedback(_stream(errors, name, step), label["hits"], label, settings)


def serial(errors):
    return {k: {step: dict(errors=s["errors"], rates={str(t): str(q) for t,q in s["rates"].items()},
                           clipped={str(t): n for t,n in s["clipped"].items()})
                for step,s in values.items()} for k,values in errors.items()}


def centered(t, flag, prior, rule):
    sample = [flags.get(t) for flags in prior[-rule["sessions"]:]]
    return seasonality.centered_flag(flag, sample, rule)


def _predict(models, x, flag):
    base = models["without"]
    sides = dict(without=[history_fit._predict(base, x), base["sigma_bps"]], zero=models["zero"])
    if flag is not None:
        model = models["model"]
        sides["model"] = [history_fit._predict(model, x+(flag,)), model["sigma_bps"]]
    return sides


def freeze(grid, prefix, flags, prior, rule, fitted, errors, settings):
    """No future price, prefix length in the feature vector or close-time quality indicator."""
    rows = []
    for t,end in grid:
        row = dict(step=t, slot_end=end, horizon_end=(instant(end)+HORIZON).astimezone(ET).isoformat())
        if t <= 360:
            row["status"] = "OPENING_WINDOW"
        elif t > len(prefix):
            row["status"] = "NO_QUOTE"
        else:
            check(t in flags, "QUEUE_MISSING_SIDE")
            flag = centered(t, flags[t], prior, rule)
            x = midquote_fit._features(prefix, t)
            row.update(prices=x, bid_larger=flags[t], centered=flag, status="WARMUP")
            if fitted:
                sides = _predict(fitted["models"], x, flag)
                row["predictions"] = sides
                if flag is None:
                    row["status"] = "WITHOUT_ONLY"
                else:
                    row["status"] = "PAIRED"
                    row["bands"] = {name: _band(errors, name, t, mu, settings)
                                    for name,(mu, _) in sides.items()}
        rows.append(row)
    return rows


def _grade(row, actual):
    predictions = row["predictions"]
    controls = dict(zero_prediction=predictions["zero"], without_factor=predictions["without"],
                    market_beta=None, ofi_only=None, g_equal_one=None)
    deltas = training.score_deltas(actual, predictions["model"], controls, ofi_mode="MISSING")
    scores = {}
    for name in SIDES:
        value = midquote_fit._side(actual, predictions[name])
        band = row["bands"][name]
        value["hits"] = {q: lo <= actual <= hi for q,(lo, hi) in band.items()} if band else None
        value["actual_bps"] = actual
        scores[name] = value
    for name, key in (("without", "without_factor"), ("zero", "zero_prediction")):
        check(deltas[key] == scores["model"]["log_score"]-scores[name]["log_score"], "QUEUE_SCORE")
    return scores


def close(day, prefix, records, *, clean):
    """Only called after the day's predictions are sealed. Never hide unmatched forecasts."""
    scores, extra, batch, base, missing = {}, {}, [], {}, []
    for row in records:
        if "prices" not in row:
            continue
        t, end = row["step"], row["slot_end"]
        if t+72 > len(prefix):
            check(not clean, "QUEUE_CLEAN_GAP")
            if "predictions" in row:
                missing.append(t)
            continue
        check(instant(end)+HORIZON == instant(row["horizon_end"])
              and end[:10] == day, "QUEUE_HORIZON")
        y = log_bps(prefix[t-1], prefix[t+71])
        if clean and row["centered"] is not None:
            batch.append((day, end, 0, row["prices"], y))
            extra[end] = row["centered"]
        if row["status"] == "PAIRED":
            check(str(t) not in scores, "QUEUE_DUPLICATE")
            scores[str(t)] = _grade(row, y)
        elif row["status"] == "WITHOUT_ONLY":
            base[str(t)] = {k: dict(midquote_fit._side(y, v), actual_bps=y) for k,v in row["predictions"].items()}
    return batch, extra, scores, base, missing


def metrics(history):
    if not history:
        return None
    result = replay_controls.aggregate(history, names=SIDES)
    for name in SIDES:
        for q in (80, 90):
            key = "covered_"+str(q)
            result["sides"][name]["gaussian_"+str(q)] = sum(
                v[name][key] for day in history for v in day.values())
    return result


def comparison(daily):
    sides = daily["sides"]
    n = sides["model"]["total"]
    return dict(n=n, gain=daily["differences"]["without"]["log_score"],
                zero=daily["differences"]["zero"]["log_score"],
                with_sum=n*sides["model"]["mae_bps"], without_sum=n*sides["without"]["mae_bps"])


def base_only(base):
    return dict(n=len(base), **{k: dict(absolute=fsum(abs(r[k]["error_bps"]) for r in base.values()),
                                       log=fsum(r[k]["log_score"] for r in base.values()))
                                for k in ("without","zero")})
