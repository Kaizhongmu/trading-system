"""HIST-10. Lagged risk recalibration for already archived price-only research forecasts."""
from __future__ import annotations

from collections import Counter
from math import exp, fsum, isfinite, log, sqrt
from statistics import fmean

from . import depth_pair, depth_replay, history_fit, intraday, midquote_fit, replay_session, seasonality
from .core import canonical, check, instant
from .slots import HORIZON

BANDS = ("absolute", "scaled_at_issue")
SIDES = ("model", "old", "zero", "matched_zero")
_SIZES = [15]*11+[12]


def profile(days, rule):
    """Caller supplies up to 20 regular sessions ending at T-2 with missing days in place."""
    check(len(days) <= rule["sessions"] == 20 and rule["half_life_sessions"] == 10
          and rule["bucket_minutes"] == 30 and rule["harmonics"] == 1, "SCALE_RULE")
    dates = [d["day"] for d in days]
    check(dates == sorted(set(dates)), "SCALE_ORDER")
    missing = [d["day"] for d in days if d["mse"] is None]
    info = dict(window=dates, missing=missing, log_mse=None)
    if len(days) != 20 or missing:
        return dict(info, reason="SHORT_OR_INCOMPLETE")
    check(all(len(d["mse"]) == 12 for d in days), "SCALE_PHASE")
    weights = seasonality._weights(rule)
    levels = {}
    for i in range(1, 13):
        values = [row["mse"][i-1] for row in days]
        if not all(isfinite(v) and v >= 0 for v in values):
            return dict(info, reason="INVALID_MOMENT")
        v = seasonality._average(values, weights)
        if not isfinite(v) or v <= 0:
            return dict(info, reason="INVALID_MOMENT")
        levels[i] = log(v)
    # Keep 13 phases. The omitted opening phase has no predictions, not a zero MSE.
    smoothed = [seasonality._fourier(levels, 13, i) for i in range(1, 13)]
    if not all(isfinite(v) for v in smoothed):
        return dict(info, reason="INVALID_PHASE")
    return dict(info, reason=None, log_mse=smoothed)


def scale_fit(past, rule, old_sigma):
    fitted = profile(past, rule)
    if old_sigma is None:
        return dict(fitted, reason="NO_PRICE_FIT", scales=None, active=False)
    check(isfinite(old_sigma) and old_sigma > 0, "SCALE_PRIOR")
    fallback = [old_sigma]*12
    if fitted["reason"]:
        return dict(fitted, scales=fallback, active=False)
    try:
        scales = [exp((level+2*log(old_sigma))/4) for level in fitted["log_mse"]]
    except OverflowError:
        scales = []
    if not scales or not all(isfinite(s) and s > 0 for s in scales):
        return dict(fitted, reason="INVALID_SIGMA", scales=fallback, active=False)
    return dict(fitted, scales=scales, active=True)


def _bands(step, mu, sigma, streams, settings):
    """Use the original ACI quantile, nesting and IV-off multiplier once per stream."""
    absolute = depth_pair._band(streams, BANDS[0], step, mu, settings)
    units = depth_pair._band(streams, BANDS[1], step, 0., settings)
    check((absolute is None) == (units is None), "SCALE_BAND_CLOCK")
    scaled = {q: [mu+sigma*z for z in pair] for q, pair in units.items()} if units else None
    return dict(absolute=absolute, scaled_at_issue=scaled)


def freeze(session, records, models, fitted, streams, settings):
    if session["session_type"] != "regular":
        check(canonical(records) == canonical(depth_replay.short_records(session)), "SCALE_SHORT_SESSION")
        return []
    grid = midquote_fit._grid(session)
    check(len(records) == len(grid), "SCALE_GRID")
    rows = []
    opening, close = instant(session["open_at"]), instant(session["close_at"])
    for item, (step, t) in zip(records, grid):
        check(item["step"] == step and item["slot_end"] == t
              and instant(item["horizon_end"]) == instant(t)+HORIZON, "SCALE_HORIZON")
        issued = item["status"] in ("PAIRED", "WITHOUT_ONLY")
        check(issued == ("predictions" in item), "SCALE_ISSUE")
        if not issued:
            continue
        check(models is not None and len(item["prices"]) == 4 and step > 360, "SCALE_MODEL")
        bucket, _ = intraday._slot_position(opening, instant(t), close, 2)
        check(1 <= bucket <= 12, "SCALE_BUCKET")
        mu, old_sigma = item["predictions"]["without"]
        zero, zero_sigma = item["predictions"]["zero"]
        old = models["without"]
        check(mu == history_fit._predict(old, item["prices"]) and old_sigma == old["sigma_bps"]
              and old_sigma > 0 and zero == 0 and zero_sigma == old["zero_sigma_bps"] > 0,
              "SCALE_SOURCE_FORECAST")
        sigma = fitted["scales"][bucket-1]
        rows.append(dict(step=step, slot_end=t, horizon_end=item["horizon_end"], bucket=bucket,
                         route=item["status"], model=[mu, sigma], old=[mu, old_sigma],
                         zero=[0, zero_sigma], matched_zero=[0, sigma],
                         bands=_bands(step, mu, sigma, streams, settings)))
    return rows


def _grade(row, labels):
    y = labels["without"]["actual_bps"]
    sides = {k: midquote_fit._side(y, row[k]) for k in SIDES}
    for k, key in (("old","without"), ("zero","zero")):
        check(labels[key]["actual_bps"] == y and
              all(labels[key][m] == v for m,v in sides[k].items()), "SCALE_SOURCE_SCORE")
    check(sides["old"]["error_bps"] == sides["model"]["error_bps"]
          and sides["model"]["hit"] == sides["old"]["hit"], "SCALE_MEAN")
    hit, widths = {}, {}
    for k in BANDS:
        band = row["bands"][k]
        hit[k] = {q: lo <= y <= hi for q,(lo,hi) in band.items()} if band else None
        widths[k] = {q: hi-lo for q,(lo,hi) in band.items()} if band else None
    return dict(step=row["step"], actual=y, sides=sides, hit=hit, widths=widths)


def close(rows, result):
    """A broken day retains earlier forecasts and mature labels but contributes no updates."""
    groups = {"PAIRED": result["scores"], "WITHOUT_ONLY": result["base"]}
    missing = {str(s) for s in result["missing"]}
    a, b = map(set, groups.values())
    check(len(rows) == len(a)+len(b)+len(result["missing"]) and not a & b
          and not missing & (a|b) and {str(r["step"]) for r in rows} == a|b|missing, "SCALE_COUNTS")
    scored, pending, buckets = [], {}, [[] for _ in range(12)]
    for r in rows:
        key = str(r["step"])
        if key in missing:
            continue
        check(key in groups[r["route"]], "SCALE_ROUTE")
        score = _grade(r, groups[r["route"]][key])
        scored.append(score)
        if result["clean"]:
            err = score["sides"]["model"]["error_bps"]
            buckets[r["bucket"]-1].append(err**2)
            pending[key] = dict(error=err, sigma=r["model"][1], hits=score["hit"])
    if pending:
        check(not missing and list(map(len,buckets)) == _SIZES, "SCALE_PARTIAL_FEEDBACK")
    return scored, dict(day=result["day"], mse=[fmean(x) for x in buckets] if pending else None,
                        feedback=pending)


def advance(state, source, settings):
    """Apply only the error and final issued interval from this one mature T-2 day."""
    for step, label in source["feedback"].items():
        for k in BANDS:
            hits = label["hits"][k]
            error = label["error"] if k == BANDS[0] else label["error"]/label["sigma"]
            values = depth_pair._stream(state, k, step)
            replay_session._feedback(values, hits, dict(error_bps=error, hits=hits), settings)


def daily(scores):
    if not scores:
        return None
    sides = {}
    for name in SIDES:
        values = [r["sides"][name] for r in scores]
        errors = [r["error_bps"] for r in values]
        votes = [r["hit"] for r in values if r["hit"] is not None and name in ("model","old")]
        sides[name] = dict(log_score=fmean(v["log_score"] for v in values), abs_sum=fsum(map(abs, errors)),
                           squared_sum=fsum(e*e for e in errors), votes=len(votes), hits=sum(votes),
                           **{"gaussian_"+q: sum(v["covered_"+q] for v in values) for q in ("80","90")})
    delta = {k: fmean(r["sides"]["model"]["log_score"]-r["sides"][k]["log_score"]
                      for r in scores) for k in SIDES[1:]}
    ready = [r for r in scores if all(r["hit"].values())]
    check(len(ready) == sum(bool(any(r["hit"].values())) for r in scores), "SCALE_BAND_DENOMINATOR")
    return dict(n=len(scores), sides=sides, delta=delta, calibrated=len(ready),
                intervals={k:{t:dict(hits=sum(r["hit"][k][t] for r in ready),
                                    width_sum=fsum(r["widths"][k][t] for r in ready))
                              for t in ("80","90")} for k in BANDS})


def metrics(days):
    rows = [row["daily"] for row in days if row["daily"]]
    n, count = (sum(x[k] for x in rows) for k in ("n","calibrated"))
    if not n:
        return None
    sides, intervals = {}, {}
    for name in SIDES:
        values = [d["sides"][name] for d in rows]
        votes = sum(v["votes"] for v in values)
        sides[name] = dict(log_score=fmean(v["log_score"] for v in values),
                           mae_bps=fsum(v["abs_sum"] for v in values)/n,
                           rmse_bps=sqrt(fsum(v["squared_sum"] for v in values)/n), votes=votes,
                           hit_rate=sum(v["hits"] for v in values)/votes if votes else None,
                           **{"gaussian_"+q: sum(v["gaussian_"+q] for v in values)/n for q in ("80","90")})
    for k in BANDS:
        intervals[k] = {}
        for q in ("80","90"):
            values = [x["intervals"][k][q] for x in rows]
            intervals[k][q] = dict(coverage=sum(x["hits"] for x in values)/count if count else None,
                                   width_bps=fsum(x["width_sum"] for x in values)/count if count else None)
    return dict(n=n, scored_days=len(rows), sides=sides, calibrated=count, intervals=intervals,
                delta={k:fmean(r["delta"][k] for r in rows) for k in SIDES[1:]})


def summary(rows):
    active = [r for r in rows if r["active"]]
    inactive = [r for r in rows if not r["active"]]
    return dict(days=len(rows), fitted=len(active), versions=len({r["scale_version"] for r in active}),
                issued=sum(r["issued"] for r in rows), missing=sum(r["missing"] for r in rows),
                active_issued=sum(r["issued"] for r in active), active_missing=sum(r["missing"] for r in active),
                reasons=dict(Counter(r["reason"] for r in rows if r["reason"])), all=metrics(rows),
                active=metrics(active), fallback=metrics(inactive), clean_active=metrics([r for r in active if r["clean"]]),
                calibrated_days=sum(bool(r["daily"] and r["daily"]["calibrated"]) for r in rows),
                value_days=sum(bool(r["daily"]) for r in rows), day_credit=0)
